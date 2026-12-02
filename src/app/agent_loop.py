"""Agentic cycle: Observe → Understand → Plan → Validate → Act → Readback → Learn → Re-plan.

Act uses existing BrowserSession helpers only when a browser is supplied.
Without a browser, the cycle returns a validated plan for the caller.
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
    if ai_understanding.get("page_purpose"):
        base["page_purpose_ai"] = ai_understanding["page_purpose"]
        # Prefer AI purpose when not unknown; keep python as evidence.
        if ai_understanding["page_purpose"] != "unknown":
            base["page_purpose"] = ai_understanding["page_purpose"]
    if ai_understanding.get("field_semantics"):
        base["ai_field_semantics"] = ai_understanding["field_semantics"]
    if ai_understanding.get("handoff"):
        base["handoff"] = True
        base["handoff_reason"] = ai_understanding.get("handoff_reason") or ""
    return base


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
):
    """One full agentic cycle. Returns structured result for FormBharatAgent."""
    result = {
        "ok": False,
        "mode": "ai_first",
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
    }
    if not isinstance(observation, dict):
        result["handoff"] = True
        result["handoff_reason"] = "observation_required"
        return result

    # OBSERVE evidence (deterministic)
    python_analysis = analyze_observation(observation, profile=profile, documents=documents)
    result["stages"]["observe"] = {
        "field_count": len(observation.get("fields") or []),
        "url_host": site_key_from_url(observation.get("url") or ""),
    }

    provider_ok = bool(provider is not None and getattr(provider, "available", lambda: False)())
    understanding = None
    ai_plan = None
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
            return result
    else:
        result["stages"]["understand"] = {"ok": True, "source": "page_intelligence", "error": ""}
        if ai_required:
            result["handoff"] = True
            result["handoff_reason"] = "model_unavailable:no_model"
            result["understanding"] = python_analysis
            return result

    merged = _merge_understanding(python_analysis, understanding)
    result["understanding"] = merged
    if merged.get("handoff") or (understanding and understanding.get("handoff")):
        result["handoff"] = True
        result["handoff_reason"] = merged.get("handoff_reason") or "protected_stage"
        result["ok"] = True
        result["replan"] = {"phase": "user_handoff", "reason": result["handoff_reason"]}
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
            return result

    proposer = agent_brain.field_proposer(provider, usage=usage) if provider_ok else None
    page_plan = plan_page(
        observation,
        profile=profile,
        documents=documents,
        session=session,
        proposer=proposer,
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

    stop = str((page_plan or {}).get("stop") or "")
    if stop in {"protected", "unreadable", "bounded_retry"} or result["handoff"]:
        result["handoff"] = True
        result["handoff_reason"] = result["handoff_reason"] or stop or "protected"
        result["ok"] = True
        result["plan"] = page_plan
        result["actions"] = []
        result["replan"] = {"phase": "user_handoff", "reason": result["handoff_reason"]}
        return result

    result["plan"] = page_plan
    result["actions"] = actions
    result["stages"]["validate"] = {"action_count": len(actions)}

    # ACT + READBACK via existing Universal Engine only (no parallel browser stack).
    if browser is not None and callable(getattr(browser, "apply_ai_guide", None)):
        try:
            browser.apply_ai_guide(
                profile,
                proposer=proposer,
                profile_id=None,
            )
            result["stages"]["act"] = {"engine": "apply_ai_guide", "ok": True}
            _log_action(session, {"action": "apply_ai_guide"}, "acted", "universal_engine")
        except Exception as error:
            result["stages"]["act"] = {"engine": "apply_ai_guide", "ok": False}
            result["failed"].append({"target": "", "reason": type(error).__name__})
            _log_action(session, {"action": "apply_ai_guide"}, "failed", type(error).__name__)
        # LEARN from plan_page fills that carry profile keys (host-scoped, no values).
        site = site_key_from_url(observation.get("url") or getattr(browser, "url", "") or "")
        report = getattr(browser, "_filled", None) or getattr(browser, "filled", None) or []
        if isinstance(report, list):
            for item in report:
                if not isinstance(item, dict):
                    continue
                key = str(item.get("profile_key") or "").strip()
                field_id = str(item.get("id") or "").strip()
                if not key:
                    continue
                result["verified"].append({"target": field_id or item.get("label") or "", "profile_key": key})
                for field in observation.get("fields") or []:
                    if not isinstance(field, dict):
                        continue
                    if field_id and str(field.get("id") or "") == field_id:
                        remember(
                            site,
                            field_fingerprint(field),
                            key,
                            readback_ok=True,
                            confidence="medium",
                        )
                        break
        # Prefer explicit verify helper when expectations have ids.
        expectations = []
        for fill in (page_plan or {}).get("fills") or []:
            if not isinstance(fill, dict):
                continue
            fid = str(fill.get("id") or "").strip()
            key = str(fill.get("profile_key") or "").strip()
            if fid and key and isinstance(profile, dict) and str(profile.get(key) or "").strip():
                expectations.append({
                    "id": fid,
                    "profile_key": key,
                    "value": profile.get(key),
                    "label": fill.get("target") or fill.get("label") or "",
                })
        if expectations and hasattr(browser, "verify_filled_fields"):
            try:
                page = browser._live_page()
                verify = browser.verify_filled_fields(page, expectations)
                result["stages"]["readback"] = {
                    "verified": len((verify or {}).get("verified") or []),
                    "mismatched": len((verify or {}).get("mismatched") or []),
                    "skipped": len((verify or {}).get("skipped") or []),
                }
                for row in (verify or {}).get("verified") or []:
                    if isinstance(row, dict):
                        result["verified"].append({
                            "target": row.get("id") or "",
                            "profile_key": row.get("profile_key") or "",
                        })
                for row in (verify or {}).get("mismatched") or []:
                    if isinstance(row, dict):
                        result["failed"].append({
                            "target": row.get("id") or "",
                            "reason": row.get("reason") or "readback_mismatch",
                        })
            except Exception as error:
                result["stages"]["readback"] = {"error": type(error).__name__}

    # RE-PLAN
    flags = state if isinstance(state, dict) else {}
    flags = dict(flags)
    flags.setdefault("has_observation", True)
    if result["handoff"]:
        flags["handoff_required"] = True
        flags["stop_reason"] = result["handoff_reason"]
    if result["verified"] and not result["failed"]:
        flags["filled"] = True
    if result["verified"] and not result["failed"] and flags.get("filled"):
        # verification stage pending until caller sets verified
        pass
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
    return result
