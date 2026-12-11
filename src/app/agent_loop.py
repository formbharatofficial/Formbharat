"""Agentic cycle: Observe → Understand → Plan → Validate → Act → Readback → Learn → Re-plan.

App Fill passes the live BrowserSession into run_cycle so ACT + DOM readback happen
here. act_mode=\"none\" remains for unit tests / plan-only callers.

Never call BrowserSession.apply_ai_guide from here — that would recurse into App Fill.
"""

from __future__ import annotations

from app import agent_brain
from app.agent_planner import next_step as rule_next_step
from app.fill_semantics import accept_fill_value
from app.form_workflow import plan_page
from app.generic_executor import browser_actions
from app.page_intelligence import analyze_observation
from app.site_knowledge import field_fingerprint, remember, site_key_from_url
from app.source_resolver import resolve_field_source

EXECUTION_PATH = "agent_loop.run_cycle"

_MODEL_EVIDENCE_PUBLIC_KEYS = (
    "configured",
    "available",
    "model_attempted",
    "understand_ok",
    "plan_ok",
    "provider_used",
    "soft_fallback",
    "last_error",
)


def _safe_telemetry_error(raw, *, limit=120):
    """Truncate model error codes for telemetry; never store secrets."""
    text = str(raw or "").strip()
    if not text:
        return ""
    text = text[:limit]
    lower = text.casefold()
    if "api" in lower and "key" in lower:
        return "api_key_error"
    for token in ("password", "otp", "secret", "bearer ", "authorization"):
        if token in lower:
            return "redacted_error"
    return text


def _build_model_evidence_ladder(result, provider, usage=None):
    """Booleans/strings only — safe for logs and API responses."""
    stages = result.get("stages") if isinstance(result.get("stages"), dict) else {}
    understand_stage = stages.get("understand") if isinstance(stages.get("understand"), dict) else {}
    plan_stage = stages.get("plan_ai") if isinstance(stages.get("plan_ai"), dict) else {}
    available = bool(provider is not None and getattr(provider, "available", lambda: False)())
    configured = provider is not None
    model_attempted = bool(result.get("model_attempted"))
    understand_ok = bool(
        understand_stage.get("ok") and understand_stage.get("source") == "ai_brain"
    )
    plan_ok = bool(plan_stage.get("ok"))
    provider_used = bool(result.get("provider_used"))
    soft_fallback = bool(model_attempted and not provider_used)
    last_error = ""
    if isinstance(usage, dict) and usage.get("last_model_error"):
        last_error = _safe_telemetry_error(usage.get("last_model_error"))
    if not last_error:
        for stage in (understand_stage, plan_stage):
            if stage and not stage.get("ok"):
                last_error = _safe_telemetry_error(stage.get("error"))
                if last_error:
                    break
    if not last_error and getattr(provider, "last_error", ""):
        last_error = _safe_telemetry_error(getattr(provider, "last_error", ""))
    ladder = {
        "configured": configured,
        "available": available,
        "model_attempted": model_attempted,
        "understand_ok": understand_ok,
        "plan_ok": plan_ok,
        "provider_used": provider_used,
        "soft_fallback": soft_fallback,
        "last_error": last_error,
    }
    return ladder


def public_model_evidence(cycle):
    """Strip gemini/model evidence from a cycle dict for assist result stamping."""
    if not isinstance(cycle, dict):
        return None
    raw = cycle.get("gemini_evidence")
    if not isinstance(raw, dict):
        raw = cycle.get("model_evidence")
    if not isinstance(raw, dict):
        return None
    return {key: raw[key] for key in _MODEL_EVIDENCE_PUBLIC_KEYS if key in raw}


def _observation_has_safe_fillable_fields(observation):
    """True when the page still has non-OTP/CAPTCHA/password inputs we may fill."""
    if not isinstance(observation, dict):
        return False
    blocked = ("otp", "captcha", "password", "passcode", "cvv", "payment")
    for item in observation.get("fields") or []:
        if not isinstance(item, dict):
            continue
        type_l = str(item.get("type") or "").lower()
        if type_l in {"password", "file", "hidden", "submit", "button", "image", "reset"}:
            continue
        blob = " ".join(
            str(item.get(key) or "")
            for key in ("id", "name", "label", "placeholder", "type", "autocomplete")
        ).casefold()
        if any(token in blob for token in blocked):
            continue
        return True
    return False


def _learn_application_memory(session, result, observation=None, page_plan=None):
    """Non-PII workflow memory after a successful cycle (WorkflowSession only)."""
    if session is None or not result.get("ok"):
        return
    try:
        from app.form_workflow import WorkflowSession
    except Exception:
        return
    if not isinstance(session, WorkflowSession):
        return
    mem = getattr(session, "application_memory", None)
    if not isinstance(mem, dict):
        mem = {}
        try:
            session.application_memory = mem
        except Exception:
            return
    keys = set()
    for item in mem.get("verified_keys") or []:
        name = str(item or "").strip()
        if name:
            keys.add(name)
    for row in result.get("verified") or []:
        if isinstance(row, dict):
            name = str(row.get("profile_key") or "").strip()
            if name:
                keys.add(name)
    mem["verified_keys"] = sorted(keys)
    host = ""
    if isinstance(observation, dict):
        host = site_key_from_url(str(observation.get("url") or ""))
    if not host and isinstance(result.get("stages"), dict):
        host = str((result["stages"].get("observe") or {}).get("url_host") or "").strip()
    if host:
        mem["last_url_host"] = host
    stop = ""
    plan = result.get("plan") if isinstance(result.get("plan"), dict) else page_plan
    if isinstance(plan, dict):
        stop = str(plan.get("stop") or "").strip()
    if not stop and isinstance(result.get("stages"), dict):
        stop = str((result["stages"].get("validate") or {}).get("stop") or "").strip()
    if stop:
        mem["last_stop"] = stop
    mem["cycle_count"] = int(mem.get("cycle_count") or 0) + 1
    reason = str(result.get("handoff_reason") or "").strip()
    if reason:
        mem["last_handoff_reason"] = reason[:160]


def _attach_model_evidence(result, provider, usage=None):
    if not isinstance(result, dict):
        return
    ladder = _build_model_evidence_ladder(result, provider, usage=usage)
    result["gemini_evidence"] = ladder
    result["model_evidence"] = dict(ladder)
    result["provider_used"] = bool(ladder["provider_used"])
    result["model_attempted"] = bool(ladder["model_attempted"])


def _log_action(session, action, result, reason=""):
    if session is None:
        return
    if not hasattr(session, "action_log") or session.action_log is None:
        session.action_log = []
    session.action_log.append({
        "action": (action or {}).get("action") if isinstance(action, dict) else "",
        "target": (action or {}).get("target") if isinstance(action, dict) else "",
        "profile_key": (action or {}).get("profile_key") if isinstance(action, dict) else "",
        "result": result,
        "reason": reason,
    })


def _merge_understanding(python_analysis, ai_understanding):
    base = dict(python_analysis) if isinstance(python_analysis, dict) else {}
    if not isinstance(ai_understanding, dict):
        base["ai"] = None
        return base
    base["ai"] = ai_understanding
    python_purpose = str(base.get("page_purpose") or "")
    if ai_understanding.get("page_purpose"):
        base["page_purpose_ai"] = ai_understanding["page_purpose"]
        # Prefer AI purpose when not unknown; keep python as evidence.
        if ai_understanding["page_purpose"] != "unknown":
            base["page_purpose"] = ai_understanding["page_purpose"]
    if ai_understanding.get("field_semantics"):
        base["ai_field_semantics"] = ai_understanding["field_semantics"]
    # Visible application fields outrank a model that only saw "otp" in the URL.
    if python_purpose == "application" and str(base.get("page_purpose") or "") == "auth":
        base["page_purpose"] = "application"
        base["handoff"] = False
        base["handoff_reason"] = ""
    elif ai_understanding.get("handoff"):
        base["handoff"] = True
        base["handoff_reason"] = ai_understanding.get("handoff_reason") or ""
    return base


def _remember_cycle_on_session(
    session,
    result,
    *,
    provider=None,
    usage=None,
    observation=None,
    page_plan=None,
    understanding=None,
    ai_plan=None,
    understood_pack=None,
    planned_pack=None,
):
    """Keep WorkflowSession markers so App Fill / tests can prove run_cycle ran."""
    if session is None:
        return
    if provider is not None:
        _attach_model_evidence(result, provider, usage=usage)
    if result.get("ok"):
        _learn_application_memory(session, result, observation=observation, page_plan=page_plan)
    try:
        session.last_agent_cycle = result
    except Exception:
        pass
    if understood_pack is not None:
        try:
            session.last_ai_understanding = understood_pack
        except Exception:
            pass
    elif understanding is not None:
        try:
            session.last_ai_understanding = {
                "ok": True,
                "understanding": understanding,
                "handoff": bool((understanding or {}).get("handoff")),
                "handoff_reason": (understanding or {}).get("handoff_reason") or "",
            }
        except Exception:
            pass
    if planned_pack is not None:
        try:
            session.last_ai_plan = planned_pack
        except Exception:
            pass
    elif isinstance(ai_plan, dict):
        try:
            session.last_ai_plan = {
                "ok": True,
                "plan": ai_plan,
                "handoff": bool(ai_plan.get("handoff")),
                "handoff_reason": ai_plan.get("handoff_reason") or "",
            }
        except Exception:
            pass


def _control_for_action(action, observation):
    """Best-effort control metadata for safety classify_action."""
    target = str((action or {}).get("target") or "").strip()
    if not target:
        return {"label": "", "kind": "input", "type": "text"}
    for field in (observation or {}).get("fields") or []:
        if not isinstance(field, dict):
            continue
        label = str(field.get("label") or field.get("id") or "").strip()
        if label.casefold() == target.casefold():
            return {
                "label": label or target,
                "kind": field.get("kind") or "input",
                "type": field.get("type") or "text",
                "id": field.get("id") or "",
                "name": field.get("name") or "",
                "placeholder": field.get("placeholder") or "",
            }
    for control in (observation or {}).get("controls") or []:
        if not isinstance(control, dict):
            continue
        label = str(control.get("label") or "").strip()
        if label.casefold() == target.casefold():
            return dict(control)
    # Unknown control — fail closed for clicks; allow type only with minimal meta
    # so classify_action can still reject OTP/password by label text.
    name = str((action or {}).get("action") or "").casefold()
    if name == "click":
        return {"label": target, "kind": "button", "type": "button"}
    return {"label": target, "kind": "input", "type": "text", "name": target, "id": ""}


def _filter_actions_safety(actions, observation, result, session=None):
    """Central safety gate: OTP/CAPTCHA/password/payment/final never auto-run."""
    from app.safety_controller import classify_action

    kept = []
    for item in actions or []:
        if not isinstance(item, dict):
            continue
        control = _control_for_action(item, observation)
        allowed, reason = classify_action(item, control)
        if not allowed:
            result.setdefault("skipped", []).append({
                "ref": item.get("target"),
                "reason": reason or "safety_blocked",
            })
            _log_action(session, item, "skipped", reason or "safety_blocked")
            # Sensitive / final / payment → force user handoff marker.
            blob = f"{reason} {item.get('target') or ''}".casefold()
            if any(
                token in blob
                for token in (
                    "otp", "captcha", "password", "payment", "pay ", "sensitive",
                    "submit", "final", "consent", "declaration",
                )
            ):
                result["handoff"] = True
                if not result.get("handoff_reason"):
                    result["handoff_reason"] = reason or "user_handoff_sensitive_action"
            continue
        kept.append(item)
    return kept


def _skip_satisfied_fill_actions(browser, page, actions, profile):
    """Drop type/select/check actions already matching live DOM (no duplicate fill)."""
    if page is None or not actions:
        return list(actions or [])
    try:
        from app.browser import _same_value
    except Exception:
        _same_value = lambda a, b, fold=False: str(a or "").strip().casefold() == str(b or "").strip().casefold()
    brief = {}
    if callable(getattr(browser, "_page_brief", None)):
        try:
            brief = browser._page_brief(page) or {}
        except Exception:
            brief = {}
    controls = list(brief.get("controls") or [])
    kept = []
    for action in actions:
        if not isinstance(action, dict):
            continue
        name = str(action.get("action") or "")
        if name not in {"type", "select", "check"}:
            kept.append(action)
            continue
        target = str(action.get("target") or "").strip()
        expected = str(action.get("value") or "")
        key = str(action.get("profile_key") or "").strip()
        if key and isinstance(profile, dict):
            try:
                from app.profile_parts import written_value

                field = {"label": target}
                for control in controls:
                    if str(control.get("label") or "").strip() == target:
                        field = control
                        break
                written = written_value(key, profile.get(key), field)
                if written:
                    expected = written
            except Exception:
                expected = str(profile.get(key) or expected)
        shown = None
        for control in controls:
            if str(control.get("label") or "").strip() == target:
                shown = control.get("value")
                break
        if shown is not None and expected and _same_value(shown, expected, fold=(name == "select")):
            continue
        kept.append(action)
    return kept


def execute_validated_actions(
    browser,
    actions,
    *,
    profile=None,
    observation=None,
    page_plan=None,
    session=None,
    result=None,
    documents=None,
    prefill_safe=True,
):
    """Act + DOM readback on an existing BrowserSession.

    Uses BrowserSession._perform_action and verify_filled_fields only.
    Optional deterministic prefill (_fill_safe_profile_fields) runs once inside
    this boundary, then duplicate fill actions are dropped.
    Does not open a second browser and does not call apply_ai_guide.
    """
    out = result if isinstance(result, dict) else {
        "verified": [],
        "failed": [],
        "skipped": [],
        "stages": {},
        "reobserve": False,
    }
    out.setdefault("verified", [])
    out.setdefault("failed", [])
    out.setdefault("skipped", [])
    out.setdefault("stages", {})
    observation = observation if isinstance(observation, dict) else {}
    profile = profile if isinstance(profile, dict) else {}
    actions = list(actions or [])

    if browser is None:
        out["stages"]["act"] = {"engine": "none", "ok": False, "reason": "no_browser"}
        return out

    page = None
    if callable(getattr(browser, "_live_page", None)):
        try:
            page = browser._live_page()
        except Exception:
            page = None
    if page is None:
        out["stages"]["act"] = {"engine": "browser_actions", "ok": False, "reason": "no_live_page"}
        return out

    # Deterministic vault/profile fill inside the Agent Loop act boundary.
    if prefill_safe and callable(getattr(browser, "_fill_safe_profile_fields", None)):
        try:
            browser._fill_safe_profile_fields(page, profile, documents=documents)
            out["stages"]["prefill_safe"] = {"ok": True}
        except TypeError:
            try:
                browser._fill_safe_profile_fields(page, profile)
                out["stages"]["prefill_safe"] = {"ok": True}
            except Exception as error:
                out["stages"]["prefill_safe"] = {"ok": False, "error": type(error).__name__}
        except Exception as error:
            out["stages"]["prefill_safe"] = {"ok": False, "error": type(error).__name__}
        if callable(getattr(browser, "_live_page", None)):
            try:
                page = browser._live_page() or page
            except Exception:
                pass
        before = len(actions)
        actions = _skip_satisfied_fill_actions(browser, page, actions, profile)
        out["stages"]["prefill_safe"] = dict(out["stages"].get("prefill_safe") or {})
        out["stages"]["prefill_safe"]["actions_dropped"] = max(0, before - len(actions))

    planned_url = str(observation.get("url") or "") or None
    brief_marker = None
    if planned_url:
        try:
            browser._planned_url = planned_url
        except Exception:
            pass
        if callable(getattr(browser, "_page_brief", None)) and callable(getattr(browser, "_brief_marker", None)):
            try:
                brief = browser._page_brief(page)
                brief_marker = browser._brief_marker(brief)
                browser._planned_marker = brief_marker
            except Exception:
                brief_marker = None

    acted = 0
    click_failed = False
    for action in actions:
        if not isinstance(action, dict):
            continue
        name = str(action.get("action") or "")
        if name == "reobserve":
            out["reobserve"] = True
            _log_action(session, action, "reobserve", "page_changed")
            break
        if getattr(browser, "_handoff_required", False) or getattr(browser, "_submission_blocked", False):
            break
        overlay = dict(profile)
        if action.get("source") == "session" and action.get("profile_key"):
            overlay[str(action["profile_key"])] = action.get("value")
        before_controls = None
        if name == "select" and callable(getattr(browser, "_control_signature", None)):
            try:
                before_controls = browser._control_signature(page)
            except Exception:
                before_controls = None
        done = False
        try:
            done = bool(browser._perform_action(page, action, overlay))
        except Exception as error:
            out["failed"].append({
                "target": action.get("target") or "",
                "reason": type(error).__name__,
            })
            _log_action(session, action, "failed", type(error).__name__)
            continue
        if getattr(browser, "_needs_replan", False):
            browser._needs_replan = False
            out["reobserve"] = True
            _log_action(session, action, "reobserve", "page_changed")
            break
        if done:
            acted += 1
            _log_action(session, action, "acted", "browser_actions")
            if name == "select" and before_controls is not None and callable(
                getattr(browser, "_wait_for_control_change", None)
            ):
                try:
                    browser._wait_for_control_change(page, before_controls)
                except Exception:
                    pass
        else:
            _log_action(session, action, "skipped", "action_not_done")
            if name == "click":
                click_failed = True
        if callable(getattr(browser, "_live_page", None)):
            try:
                page = browser._live_page() or page
            except Exception:
                pass
        # A click that did not change URL/marker is not progress — stop spinning
        # on inert Continue/Next buttons (expect_navigation timeouts).
        # A click that DID navigate must stop this ACT batch so the next
        # observation cycle plans against the new page (avoid stale_page_action).
        if name == "click" and done and planned_url and page is not None:
            try:
                now_url = str(page.url or "")
            except Exception:
                now_url = ""
            if now_url and now_url == planned_url:
                out["page_unchanged"] = True
                _log_action(session, action, "noop", "click_no_navigation")
                break
            if now_url and now_url != planned_url:
                out["page_moved"] = True
                out["reobserve"] = True
                _log_action(session, action, "navigated", "click_navigation")
                break
        if getattr(browser, "_handoff_required", False) or getattr(browser, "_submission_blocked", False):
            break

    try:
        browser._planned_url = None
        browser._planned_marker = None
    except Exception:
        pass

    out["stages"]["act"] = {
        "engine": "browser_actions",
        "ok": True,
        "acted": acted,
        "click_failed": click_failed,
        "execution_path": EXECUTION_PATH,
    }
    out["click_failed"] = click_failed

    # A browser "written" report is not proof. Only explicit DOM readback may
    # promote a mapping into verified/site memory.
    expectations = []
    for fill in (page_plan or {}).get("fills") or []:
        if not isinstance(fill, dict):
            continue
        fid = str(fill.get("id") or "").strip()
        key = str(fill.get("profile_key") or "").strip()
        if fid and key and str(profile.get(key) or "").strip():
            expectations.append({
                "id": fid,
                "profile_key": key,
                "value": profile.get(key),
                "label": fill.get("target") or fill.get("label") or "",
            })
    # Include exact-ID portal fields filled by the shared BrowserSession adapter.
    # The adapter only proposes targets; verify_filled_fields is the authority.
    if callable(getattr(browser, "_expectations_from_safe_fill", None)):
        try:
            page = browser._live_page() or page
            expectations.extend(browser._expectations_from_safe_fill(page, profile, documents=documents))
        except Exception:
            pass
    unique_expectations = {}
    for item in expectations:
        if isinstance(item, dict) and item.get("id") and item.get("profile_key"):
            unique_expectations[str(item["id"])] = item
    expectations = list(unique_expectations.values())
    if expectations and hasattr(browser, "verify_filled_fields"):
        try:
            if callable(getattr(browser, "_live_page", None)):
                page = browser._live_page() or page
            verify = browser.verify_filled_fields(page, expectations)
            out["stages"]["readback"] = {
                "verified": len((verify or {}).get("verified") or []),
                "mismatched": len((verify or {}).get("mismatched") or []),
                "skipped": len((verify or {}).get("skipped") or []),
                "required": True,
            }
            for row in (verify or {}).get("verified") or []:
                field_id = str(row.get("id") or "").strip() if isinstance(row, dict) else str(row or "").strip()
                expectation = unique_expectations.get(field_id) or {}
                key = str((row.get("profile_key") if isinstance(row, dict) else "") or expectation.get("profile_key") or "").strip()
                out["verified"].append({"target": field_id, "profile_key": key})
                field = next((item for item in observation.get("fields") or []
                              if isinstance(item, dict) and field_id
                              and str(item.get("id") or "") == field_id), None)
                if field is not None and key:
                    site = site_key_from_url(observation.get("url") or getattr(browser, "url", "") or "")
                    remember(site, field_fingerprint(field), key, readback_ok=True, confidence="medium")
            for row in (verify or {}).get("mismatched") or []:
                if isinstance(row, dict):
                    out["failed"].append({
                        "target": row.get("id") or "",
                        "reason": row.get("reason") or "readback_mismatch",
                    })
        except Exception as error:
            out["stages"]["readback"] = {"error": type(error).__name__, "required": True}
    elif expectations:
        out["stages"]["readback"] = {"required": True, "error": "verify_helper_missing"}
    else:
        out["stages"]["readback"] = {"required": False, "verified": 0}

    return out


def run_cycle(
    provider,
    observation,
    *,
    session=None,
    profile=None,
    documents=None,
    user_intent="",
    usage=None,
    browser=None,
    state=None,
    ai_required=False,
    board_context=None,
    registration_identity=None,
    act_mode="actions",
    profile_id=None,
):
    """One full agentic cycle. Returns structured result for FormBharatAgent / App Fill.

    act_mode:
      - \"actions\": execute validated actions on the supplied BrowserSession (App Fill default)
      - \"none\": plan/validate only (tests / callers that must not touch the DOM)
    Never invokes apply_ai_guide (avoids recursive App Fill entry).
    """
    result = {
        "ok": False,
        "mode": "ai_first",
        "execution_path": EXECUTION_PATH,
        "stages": {},
        "provider_used": False,
        "handoff": False,
        "handoff_reason": "",
        "plan": None,
        "actions": [],
        "verified": [],
        "failed": [],
        "skipped": [],
        "replan": None,
        "understanding": None,
        "browser_reused": browser is not None,
        "browser_id": id(browser) if browser is not None else None,
        "act_mode": str(act_mode or "actions"),
        "reobserve": False,
        "click_failed": False,
        "page_unchanged": False,
    }

    page_plan = None

    def _remember(**extra):
        _remember_cycle_on_session(
            session,
            result,
            provider=provider,
            usage=usage,
            observation=observation if isinstance(observation, dict) else None,
            page_plan=page_plan,
            **extra,
        )

    if not isinstance(observation, dict):
        result["handoff"] = True
        result["handoff_reason"] = "observation_required"
        _remember()
        return result

    # OBSERVE evidence (deterministic)
    python_analysis = analyze_observation(observation, profile=profile, documents=documents)
    result["stages"]["observe"] = {
        "field_count": len(observation.get("fields") or []),
        "url_host": site_key_from_url(observation.get("url") or ""),
    }

    provider_ok = bool(provider is not None and getattr(provider, "available", lambda: False)())
    mode = str(act_mode or "actions").casefold()
    act_enabled = browser is not None and mode not in {"none", "plan", "plan_only", "off"}
    # A live model maps the page. Rules stay for offline tests with no model.
    if act_enabled and provider_ok:
        from app.generic_filler import choose_navigation, fill_visible_page

        generic = fill_visible_page(
            browser,
            provider,
            profile if isinstance(profile, dict) else {},
            observation=observation,
            usage=usage,
        )
        nav = choose_navigation(
            browser,
            provider,
            profile if isinstance(profile, dict) else {},
            task=user_intent,
            usage=usage,
        )
        result["model_calls"] = int(generic.get("model_calls") or 0) + int(nav.get("model_calls") or 0)
        result["provider_used"] = result["model_calls"] > 0
        result["model_attempted"] = result["model_calls"] > 0
        result["verified"] = list(generic.get("verified") or [])
        result["stages"]["generic_fill"] = {
            "model_calls": result["model_calls"],
            "cached_fields": int(generic.get("cached_fields") or 0),
            "filled_fields": len(result["verified"]),
            "navigation_cached": bool(nav.get("cached")),
        }
        result["stages"]["understand"] = {"ok": True, "source": "generic_filler", "error": ""}
        result["plan"] = {
            "stop": "",
            "fills": [
                {"id": item.get("id") or "", "profile_key": item.get("profile_key") or ""}
                for item in result["verified"]
                if isinstance(item, dict)
            ],
            "questions": [],
        }
        result["actions"] = [
            {
                "action": "type",
                "target": item.get("id") or "",
                "profile_key": item.get("profile_key") or "",
            }
            for item in result["verified"]
            if isinstance(item, dict)
        ]
        result["understanding"] = python_analysis
        page_plan = result["plan"]
        result["ok"] = True
        if nav.get("advanced"):
            result["advanced"] = True
            result["reobserve"] = True
            result["actions"].append({
                "action": "click",
                "target": str(nav.get("target") or "")[:80],
                "source": "navigation",
            })
            result["replan"] = {
                "phase": "verify_application",
                "reason": "navigation",
                "source": "generic_filler",
            }
        elif generic.get("handoff"):
            result["handoff"] = True
            result["handoff_reason"] = "user_handoff_otp_or_captcha"
            result["replan"] = {"phase": "user_handoff", "reason": result["handoff_reason"]}
        elif nav.get("handoff"):
            result["handoff"] = True
            result["handoff_reason"] = nav.get("reason") or "user_handoff_no_safe_progress"
            result["replan"] = {"phase": "user_handoff", "reason": result["handoff_reason"]}
        else:
            result["replan"] = {
                "phase": "verify_application",
                "reason": "generic_fill",
                "source": "generic_filler",
            }
        _remember()
        return result

    understanding = None
    ai_plan = None
    understood_pack = None
    planned_pack = None
    # provider_used means the model contributed a successful understand/plan — not merely that a key exists.
    result["provider_used"] = False
    result["model_attempted"] = False

    # UNDERSTAND
    if provider_ok:
        result["model_attempted"] = True
        understood = agent_brain.understand(
            provider,
            observation,
            session=session,
            profile=profile,
            documents=documents,
            user_intent=user_intent,
            usage=usage,
        )
        understood_pack = understood
        result["stages"]["understand"] = {
            "ok": understood.get("ok"),
            "source": "ai_brain" if understood.get("ok") else "page_intelligence",
            "error": understood.get("error") or "",
        }
        if understood.get("ok"):
            understanding = understood.get("understanding")
            result["provider_used"] = True
        elif ai_required:
            result["handoff"] = True
            result["handoff_reason"] = understood.get("handoff_reason") or "model_unavailable"
            result["understanding"] = _merge_understanding(python_analysis, None)
            _remember(understood_pack=understood_pack)
            return result
    else:
        result["stages"]["understand"] = {"ok": True, "source": "page_intelligence", "error": ""}
        if ai_required:
            result["handoff"] = True
            result["handoff_reason"] = "model_unavailable:no_model"
            result["understanding"] = python_analysis
            _remember()
            return result

    merged = _merge_understanding(python_analysis, understanding)
    result["understanding"] = merged
    deferred_handoff_reason = ""
    if merged.get("handoff") or (understanding and understanding.get("handoff")):
        # CAPTCHA/OTP may coexist with safe profile fields. Fill safe fields first,
        # then hand off — never invent OTP/CAPTCHA values.
        reason = merged.get("handoff_reason") or "protected_stage"
        act_enabled_now = (
            browser is not None
            and str(act_mode or "actions").casefold() not in {"none", "plan", "plan_only", "off"}
        )
        if act_enabled_now and _observation_has_safe_fillable_fields(observation):
            deferred_handoff_reason = reason
        else:
            result["handoff"] = True
            result["handoff_reason"] = reason
            result["ok"] = True
            result["replan"] = {"phase": "user_handoff", "reason": result["handoff_reason"]}
            _remember(understanding=understanding, understood_pack=understood_pack)
            return result

    # PLAN: high-level AI plan first, then deterministic plan_page (field proposer).
    # Ordering keeps workflow reasoning ahead of per-field semantic calls.
    if provider_ok:
        result["model_attempted"] = True
        planned = agent_brain.plan(
            provider,
            observation,
            session=session,
            profile=profile,
            documents=documents,
            understanding=understanding,
            user_intent=user_intent,
            usage=usage,
        )
        planned_pack = planned
        result["stages"]["plan_ai"] = {
            "ok": planned.get("ok"),
            "error": planned.get("error") or "",
        }
        if planned.get("ok"):
            ai_plan = planned.get("plan")
            result["provider_used"] = True
        elif ai_required:
            result["handoff"] = True
            result["handoff_reason"] = planned.get("handoff_reason") or "model_plan_failed"
            _remember(
                understanding=understanding,
                understood_pack=understood_pack,
                planned_pack=planned_pack,
            )
            return result

    proposer = agent_brain.field_proposer(provider, usage=usage) if provider_ok else None
    page_plan = plan_page(
        observation,
        profile=profile,
        documents=documents,
        session=session,
        proposer=proposer,
        board_context=board_context,
        registration_identity=registration_identity,
    )
    result["stages"]["plan_page"] = {
        "fills": len((page_plan or {}).get("fills") or []),
        "questions": len((page_plan or {}).get("questions") or []),
        "stop": (page_plan or {}).get("stop") or "",
        "model_proposer_wired": bool(proposer),
        "provider_used": bool(result["provider_used"]),
    }

    # VALIDATE — merge AI actions with plan_page actions; safety already in brain
    actions = browser_actions(page_plan, observation.get("fields") or [])
    if isinstance(ai_plan, dict):
        for item in ai_plan.get("next_actions") or []:
            if not isinstance(item, dict):
                continue
            if item.get("action") in {"ask", "handoff", "stop"}:
                if item.get("action") == "handoff":
                    result["handoff"] = True
                    result["handoff_reason"] = item.get("reason") or ai_plan.get("handoff_reason") or ""
                continue
            # Deduplicate by target+action
            marker = (item.get("action"), item.get("target"), item.get("profile_key"))
            if any(
                (a.get("action"), a.get("target"), a.get("profile_key")) == marker
                for a in actions
            ):
                continue
            # Only add type/select/check when profile has the key (no invent)
            key = str(item.get("profile_key") or "")
            if item.get("action") in {"type", "select"} and key:
                if not isinstance(profile, dict) or not str(profile.get(key) or "").strip():
                    result["skipped"].append({"ref": item.get("target"), "reason": "missing_profile_value"})
                    _log_action(session, item, "skipped", "missing_profile_value")
                    continue
                # source_resolver gate when field can be matched
                resolved_ok = True
                for field in observation.get("fields") or []:
                    if not isinstance(field, dict):
                        continue
                    label = str(field.get("label") or field.get("id") or "").strip()
                    if label and label.casefold() == str(item.get("target") or "").casefold():
                        resolved = resolve_field_source(field, profile=profile, documents=documents)
                        status = str((resolved or {}).get("status") or "")
                        if status in {"ambiguous", "missing", "blocked"}:
                            resolved_ok = False
                            reason = (resolved or {}).get("reason") or status
                            result["skipped"].append({"ref": item.get("target"), "reason": reason})
                            _log_action(session, item, "skipped", reason)
                        break
                if not resolved_ok:
                    continue
                # semantic accept gate
                ok_sem, reason = accept_fill_value(key, profile.get(key), {"label": item.get("target")})
                if not ok_sem:
                    result["skipped"].append({"ref": item.get("target"), "reason": reason or "semantic_reject"})
                    _log_action(session, item, "skipped", reason or "semantic_reject")
                    continue
            actions.append({
                "action": item["action"],
                "target": item.get("target") or "",
                "value": profile.get(key) if key and isinstance(profile, dict) else item.get("value"),
                "profile_key": key,
                "source": "ai_brain",
            })
        for skip in ai_plan.get("skip") or []:
            result["skipped"].append(skip)

    # VALIDATE — safety filter (OTP/CAPTCHA/password/payment/final never auto-run).
    actions = _filter_actions_safety(actions, observation, result, session=session)
    stop = str((page_plan or {}).get("stop") or "")
    mode = str(act_mode or "actions").casefold()
    act_enabled = browser is not None and mode not in {"none", "plan", "plan_only", "off"}

    if stop in {"unreadable", "bounded_retry"}:
        result["handoff"] = True
        result["handoff_reason"] = result["handoff_reason"] or stop
        result["ok"] = True
        result["plan"] = page_plan
        result["actions"] = []
        result["stages"]["validate"] = {"action_count": 0, "stop": stop}
        result["replan"] = {"phase": "user_handoff", "reason": result["handoff_reason"]}
        _remember(
            understanding=understanding,
            ai_plan=ai_plan,
            understood_pack=understood_pack,
            planned_pack=planned_pack,
        )
        return result

    if stop == "protected" or result["handoff"]:
        # CAPTCHA/OTP handoff: still fill safe profile fields first when present.
        # Registration-only typing may also run; OTP/CAPTCHA/final stay user-owned.
        safe_actions = [
            item for item in actions
            if isinstance(item, dict)
            and item.get("action") in {"type", "select", "check", "attach"}
            and item.get("source") != "ai_brain_sensitive"
        ]
        reg_actions = [
            item for item in actions
            if isinstance(item, dict) and item.get("source") == "registration"
        ]
        fill_first = list(reg_actions)
        for item in safe_actions:
            if item not in fill_first:
                fill_first.append(item)
        allow_safe_prefill = _observation_has_safe_fillable_fields(observation)
        result["handoff"] = True
        result["handoff_reason"] = result["handoff_reason"] or stop or "protected"
        result["ok"] = True
        result["plan"] = page_plan
        result["actions"] = list(fill_first if allow_safe_prefill else reg_actions)
        result["stages"]["validate"] = {
            "action_count": len(result["actions"]),
            "stop": stop or "handoff",
            "registration_only": not allow_safe_prefill,
            "safe_fill_before_handoff": bool(allow_safe_prefill),
        }
        if act_enabled and (result["actions"] or allow_safe_prefill):
            execute_validated_actions(
                browser,
                result["actions"],
                profile=profile,
                observation=observation,
                page_plan=page_plan,
                session=session,
                result=result,
                documents=documents,
                prefill_safe=bool(allow_safe_prefill),
            )
            _log_action(
                session,
                {"action": "safe_fill_before_handoff" if allow_safe_prefill else "registration_only"},
                "acted",
                EXECUTION_PATH,
            )
        result["replan"] = {"phase": "user_handoff", "reason": result["handoff_reason"]}
        _remember(
            understanding=understanding,
            ai_plan=ai_plan,
            understood_pack=understood_pack,
            planned_pack=planned_pack,
        )
        return result

    result["plan"] = page_plan
    result["actions"] = actions
    result["stages"]["validate"] = {"action_count": len(actions), "stop": stop}

    # ACT + READBACK inside the shared Agent Loop (no apply_ai_guide).
    if act_enabled:
        execute_validated_actions(
            browser,
            actions,
            profile=profile,
            observation=observation,
            page_plan=page_plan,
            session=session,
            result=result,
            documents=documents,
            prefill_safe=True,
        )
        result["page_unchanged"] = bool(result.get("page_unchanged"))
        result["click_failed"] = bool(result.get("click_failed"))
        result["reobserve"] = bool(result.get("reobserve"))
        # Readback mismatch / failed act → ask caller to re-observe (not false success).
        if result.get("failed"):
            result["reobserve"] = True
            result["stages"]["readback_gate"] = {
                "ok": False,
                "failed": len(result.get("failed") or []),
            }
        _log_action(session, {"action": "browser_actions"}, "acted", EXECUTION_PATH)
        if deferred_handoff_reason:
            result["handoff"] = True
            result["handoff_reason"] = deferred_handoff_reason
            result["replan"] = {"phase": "user_handoff", "reason": deferred_handoff_reason}
    elif browser is not None and mode in {"none", "plan", "plan_only", "off"}:
        result["stages"]["act"] = {
            "engine": "deferred",
            "ok": True,
            "reason": "act_mode_none",
            "execution_path": EXECUTION_PATH,
        }
    else:
        result["stages"]["act"] = {
            "engine": "none",
            "ok": True,
            "reason": "plan_only",
            "execution_path": EXECUTION_PATH,
        }

    # RE-PLAN
    flags = state if isinstance(state, dict) else {}
    flags = dict(flags)
    flags.setdefault("has_observation", True)
    if result["handoff"]:
        flags["handoff_required"] = True
        flags["stop_reason"] = result["handoff_reason"]
    if result["verified"] and not result["failed"]:
        flags["filled"] = True
    if result.get("reobserve") or result.get("click_failed"):
        flags["page_changed"] = True
    if isinstance(ai_plan, dict) and ai_plan.get("next_phase"):
        result["replan"] = {
            "phase": ai_plan["next_phase"],
            "reason": ai_plan.get("replan_reason") or "ai_plan",
            "source": "ai_brain",
        }
    else:
        result["replan"] = rule_next_step(flags)
        result["replan"]["source"] = "agent_planner"

    result["ok"] = True
    _remember(
        understanding=understanding,
        ai_plan=ai_plan,
        understood_pack=understood_pack,
        planned_pack=planned_pack,
    )
    # profile_id reserved for callers that attach vault context; unused in act path.
    _ = profile_id
    return result
