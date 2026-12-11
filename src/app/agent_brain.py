"""AI-first reasoning brain over ModelProvider.

Returns structured proposals only. Never executes browser actions.
Never invents profile values — only profile_key / ask / handoff / skip.
Python validation is mandatory before any act.
"""

from __future__ import annotations

import json
import re

from app.agent_context import build_observation_pack
from app.agent_planner import PHASES
from app.profile import PROFILE_FIELDS
from app.safety_controller import classify_action


ALLOWED_ACTIONS = frozenset({
    "type", "select", "check", "click", "ask", "stop", "handoff", "reobserve",
})
_CONFIDENCE = frozenset({"high", "medium", "low"})
_PERSONS = frozenset({"applicant", "father", "mother", "guardian", "other", ""})


def _object_from_text(text):
    raw = str(text or "").strip()
    if raw.startswith("```"):
        raw = raw.strip("`")
        raw = raw.split("\n", 1)[-1]
    start = raw.find("{")
    end = raw.rfind("}")
    if start < 0 or end < start:
        return {}
    try:
        parsed = json.loads(raw[start:end + 1])
    except json.JSONDecodeError:
        return {}
    return parsed if isinstance(parsed, dict) else {}


def _ask_provider(provider, prompt, usage=None):
    if provider is None or not getattr(provider, "available", lambda: False)():
        return None, "no_model"
    try:
        text = provider.complete(prompt, timeout=25)
        if isinstance(usage, dict):
            usage["model_calls"] = int(usage.get("model_calls") or 0) + 1
        return text, ""
    except Exception as error:
        if isinstance(usage, dict):
            usage["model_errors"] = int(usage.get("model_errors") or 0) + 1
            usage["last_model_error"] = str(error) or type(error).__name__
        return None, str(error) or type(error).__name__


def _understand_prompt(pack):
    return (
        "You are FormBharat's universal website-form reasoning brain. "
        "Think the way a person does while filling a form. First read clerk_view: "
        "which boxes are empty, which still say Select, and what the page is "
        "complaining about in red. Write that judgment in clerk_thought, one "
        "sentence, before you map fields. "
        "Map only an empty or Select box to a saved profile key. Leave a filled "
        "box alone. A human_only box (OTP, CAPTCHA, password) stays with the person. "
        "Pages may be any public application or registration portal, not one "
        "specific government site. Reply with ONE JSON object only. "
        "A details form is still an application even if the URL or a complaint "
        "mentions OTP. Set page_purpose to auth only when the visible task is "
        "the OTP or CAPTCHA itself, not when name, address, or date fields are on screen. "
        "Understand the current page from visible labels and controls. "
        "Use application_goal and session memory in the Context when present. "
        "Treat verified_profile_keys / last_agent_cycle.verified_profile_keys as "
        "fields already confirmed on the page — do not remap them to different keys. "
        "If last_agent_cycle shows failed_targets, reobserve, or readback failure, "
        "re-check those field labels before proposing fills. "
        "Map Father/Mother/Guardian name fields to father_name/mother_name/"
        "guardian_name — NEVER swap applicant name (name) with relative names and "
        "never map a relative label to name. "
        "Do not invent personal data. Do not request OTP, CAPTCHA, password, "
        "payment, or final submit. Use only allowed_profile_keys. "
        "If outstanding_human_action is set, treat that step as user-owned. "
        "Schema: {"
        '"clerk_thought":"one sentence about what this page is and what to do next",'
        '"page_purpose":"application|login|auth|payment|registration|upload|unknown",'
        '"stage":"short label",'
        '"field_semantics":[{"ref":"id or name or label","profile_key":"",'
        '"person":"applicant|father|mother|guardian|other","confidence":"high|medium|low",'
        '"ask_user":false,"reason":""}],'
        '"required_info":["profile_key..."],'
        '"handoff":false,"handoff_reason":"",'
        '"notes":"brief non-PII explanation"'
        "}\n"
        "Context:\n" + json.dumps(pack, ensure_ascii=False)
    )


def _plan_prompt(pack, understanding=None):
    return (
        "You are FormBharat's planner for one safe next step on any website form. "
        "Use clerk_view the way a person uses their eyes. Fill empty boxes whose "
        "profile key is saved. If the red complaint names a box, do that box first. "
        "If the complaint is CAPTCHA or OTP, leave that box for the person and "
        "keep filling the rest. A list that is still only Select waits until its "
        "parent (state, then district) is chosen. "
        "Do not stop the whole page because one field is unknown or because the "
        "URL still says OTP. Reply with ONE JSON object only. "
        "Propose actions by profile_key reference — "
        "never include personal values. Prefer ask when a field is ambiguous. "
        "Use handoff only for OTP, CAPTCHA, password, payment, or final submit. "
        "On a dropdown, pick the saved value when exactly one option names it. "
        "If several options match, ask. If the list is still only Select, fill the "
        "parent place (state before district) and look again — do not stop the form. "
        "Prefer fields not already listed in verified_profile_keys unless readback failed "
        "(last_agent_cycle.failed_targets or reobserve). "
        "After failed readback, prefer reobserve or ask — do not repeat blind fills. "
        "If click_failed or page_unchanged is true, avoid repeating the same navigation click; "
        "try a different safe control or handoff. "
        "Honor outstanding_human_action with handoff — never automate that step. "
        "Prefer ordinary Apply/Start/Next/Continue navigation when the page is clear. "
        "Never automate OTP, CAPTCHA, password, payment, consent override, or final submit. "
        "Never map applicant versus father/mother/guardian name keys incorrectly. "
        "Schema: {"
        '"next_phase":"understand_form|prepare_application|fill_application|verify_application|user_handoff|done",'
        '"next_actions":[{"action":"type|select|check|click|ask|stop|handoff|reobserve",'
        '"target":"visible label or id","profile_key":"","reason":""}],'
        '"skip":[{"ref":"","reason":""}],'
        '"questions":[{"ref":"","reason":""}],'
        '"handoff":false,"handoff_reason":"",'
        '"replan_reason":""'
        "}\n"
        "Prior understanding (may be empty):\n"
        + json.dumps(understanding if isinstance(understanding, dict) else {}, ensure_ascii=False)
        + "\nContext:\n" + json.dumps(pack, ensure_ascii=False)
    )


def validate_understanding(raw):
    """Python gate for AI understand proposals."""
    data = raw if isinstance(raw, dict) else {}
    purpose = str(data.get("page_purpose") or "unknown").strip().casefold()
    if purpose not in {
        "application", "login", "auth", "payment", "registration", "upload", "unknown",
    }:
        purpose = "unknown"
    semantics = []
    for item in data.get("field_semantics") or []:
        if not isinstance(item, dict):
            continue
        key = str(item.get("profile_key") or "").strip()
        if key and key not in PROFILE_FIELDS:
            key = ""
        conf = str(item.get("confidence") or "low").casefold()
        if conf not in _CONFIDENCE:
            conf = "low"
        person = str(item.get("person") or "").strip().casefold()
        if person not in _PERSONS:
            person = ""
        ref_folded = str(item.get("ref") or "").casefold()
        relative_keys = {"father_name", "mother_name", "guardian_name"}
        # Never allow applicant key on relative person without explicit relative key.
        if person in {"father", "mother", "guardian"} and key == "name":
            key = ""
            item = dict(item)
            item["ask_user"] = True
            item["reason"] = item.get("reason") or "relative_name_requires_relative_key"
        elif person == "applicant" and key in relative_keys:
            key = ""
            item = dict(item)
            item["ask_user"] = True
            item["reason"] = item.get("reason") or "relative_key_on_applicant_person"
        elif key == "name" and any(
            token in ref_folded for token in ("father", "mother", "guardian", "parent")
        ):
            key = ""
            item = dict(item)
            item["ask_user"] = True
            item["reason"] = item.get("reason") or "relative_label_requires_relative_key"
        semantics.append({
            "ref": str(item.get("ref") or "")[:80],
            "profile_key": key,
            "person": person,
            "confidence": conf,
            "ask_user": bool(item.get("ask_user")) or conf == "low" and not key,
            "reason": str(item.get("reason") or "")[:160],
        })
    required = [
        str(item).strip()
        for item in (data.get("required_info") or [])
        if str(item).strip() in PROFILE_FIELDS
    ]
    handoff = bool(data.get("handoff"))
    handoff_reason = str(data.get("handoff_reason") or "")[:160]
    mapped = [
        item for item in semantics
        if item.get("profile_key") and item.get("confidence") == "high" and not item.get("ask_user")
    ]
    if purpose in {"payment", "login"}:
        handoff = True
        handoff_reason = handoff_reason or f"protected_or_user_stage:{purpose}"
    elif purpose == "auth" and not mapped:
        handoff = True
        handoff_reason = handoff_reason or "protected_or_user_stage:auth"
    elif purpose == "auth" and mapped:
        # Name and address are on screen. A clerk keeps filling them.
        # OTP and CAPTCHA stay user-owned elsewhere; they do not freeze the form.
        purpose = "application"
        handoff = False
        handoff_reason = ""
    thought = " ".join(str(data.get("clerk_thought") or "").split())
    thought = re.sub(r"\d{4,}", "[code]", thought)[:240]
    return {
        "clerk_thought": thought,
        "page_purpose": purpose,
        "stage": str(data.get("stage") or "")[:80],
        "field_semantics": semantics,
        "required_info": required,
        "handoff": handoff,
        "handoff_reason": handoff_reason,
        "notes": str(data.get("notes") or "")[:240],
        "validated": True,
    }


def validate_plan(raw, controls=None):
    """Python gate for AI plan proposals. SafetyController on click/type targets."""
    data = raw if isinstance(raw, dict) else {}
    phase = str(data.get("next_phase") or "").strip().casefold()
    if phase not in PHASES:
        phase = "fill_application" if not data.get("handoff") else "user_handoff"
    actions = []
    for item in data.get("next_actions") or []:
        if not isinstance(item, dict):
            continue
        action = str(item.get("action") or "").strip().casefold()
        if action not in ALLOWED_ACTIONS:
            continue
        target = str(item.get("target") or "").strip()[:80]
        key = str(item.get("profile_key") or "").strip()
        reason = str(item.get("reason") or "")[:160]
        # Secrets / user-owned keys never become fill actions.
        if key in {"otp", "captcha", "password", "payment", "consent"} or action in {
            "otp", "captcha", "password", "payment", "final_submit",
        }:
            actions.append({
                "action": "handoff",
                "target": target,
                "profile_key": "",
                "reason": "user_controlled_secret",
            })
            continue
        if key and key not in PROFILE_FIELDS:
            key = ""
        if action in {"type", "select", "check"} and not key and action != "check":
            # type/select without key → ask instead of inventing
            actions.append({
                "action": "ask",
                "target": target,
                "profile_key": "",
                "reason": "missing_verified_profile_key",
            })
            continue
        if action == "click" and controls:
            matched = None
            want = target.casefold()
            for control in controls:
                if not isinstance(control, dict):
                    continue
                label = str(control.get("label") or control.get("text") or "").casefold()
                if label and (label == want or want in label or label in want):
                    matched = control
                    break
            if matched is not None:
                allowed, safety_reason = classify_action(
                    {"action": "click", "target": target},
                    matched,
                )
                if not allowed and "submit" in str(safety_reason or "").casefold():
                    actions.append({
                        "action": "handoff",
                        "target": target,
                        "profile_key": "",
                        "reason": safety_reason or "submit_blocked",
                    })
                    continue
                if not allowed:
                    actions.append({
                        "action": "handoff",
                        "target": target,
                        "profile_key": "",
                        "reason": safety_reason or "action_blocked",
                    })
                    continue
        actions.append({
            "action": action,
            "target": target,
            "profile_key": key,
            "reason": reason,
        })
    fills = [a for a in actions if a["action"] in {"type", "select", "check", "attach", "reobserve"}]
    marked_handoff = bool(data.get("handoff")) or any(a["action"] == "handoff" for a in actions)
    if fills:
        # Keep secret actions visible, but do not freeze the rest of the form.
        handoff = False
        if phase == "user_handoff":
            phase = "fill_application"
    else:
        handoff = marked_handoff
        if handoff:
            phase = "user_handoff"
    skips = []
    for item in data.get("skip") or []:
        if isinstance(item, dict):
            skips.append({
                "ref": str(item.get("ref") or "")[:80],
                "reason": str(item.get("reason") or "")[:160],
            })
    questions = []
    for item in data.get("questions") or []:
        if isinstance(item, dict):
            questions.append({
                "ref": str(item.get("ref") or "")[:80],
                "reason": str(item.get("reason") or "")[:160],
            })
    return {
        "next_phase": phase,
        "next_actions": actions,
        "skip": skips,
        "questions": questions,
        "handoff": handoff,
        "handoff_reason": str(data.get("handoff_reason") or "")[:160],
        "replan_reason": str(data.get("replan_reason") or "")[:160],
        "validated": True,
    }


def _apply_clerk_focus(planned, pack, observation):
    """The page's own complaint picks the next box. Secrets stay with the person."""
    if not isinstance(planned, dict):
        return planned
    view = pack.get("clerk_view") if isinstance(pack, dict) else {}
    if not isinstance(view, dict):
        view = {}
    complaints = [item for item in (view.get("complaints") or []) if isinstance(item, dict)]
    present = set()
    profile = pack.get("profile") if isinstance(pack.get("profile"), dict) else {}
    present.update(profile.get("present_keys") or [])
    states = {}
    for row in view.get("fields") or []:
        if isinstance(row, dict):
            states[str(row.get("ref") or "").casefold()] = str(row.get("state") or "")
    actions = [item for item in (planned.get("next_actions") or []) if isinstance(item, dict)]
    focus = []
    human = []
    for item in complaints:
        about = str(item.get("about") or "")
        if item.get("human_only"):
            human.append(about)
        elif about in PROFILE_FIELDS and about in present:
            focus.append(about)
    for about in focus:
        if any(str(action.get("profile_key") or "") == about for action in actions):
            continue
        target = ""
        kind = "type"
        open_box = False
        for field in (observation or {}).get("fields") or []:
            if not isinstance(field, dict):
                continue
            blob = " ".join(
                str(field.get(key) or "") for key in ("label", "id", "name", "placeholder")
            ).casefold()
            if about not in blob:
                continue
            ref = str(field.get("label") or field.get("id") or about)
            if states.get(ref.casefold()) == "filled":
                continue
            target = ref
            open_box = True
            if str(field.get("type") or field.get("kind") or "").lower() == "select":
                kind = "select"
            break
        if open_box and target:
            actions.insert(0, {
                "action": kind,
                "target": target[:80],
                "profile_key": about,
                "reason": "page_asked_for_this",
            })
    for about in human:
        if any(
            action.get("action") == "handoff" and about in str(action.get("reason") or "").casefold()
            for action in actions
        ):
            continue
        actions.append({
            "action": "handoff",
            "target": about[:80],
            "profile_key": "",
            "reason": f"human_owns_{about}",
        })

    def _rank(action):
        key = str(action.get("profile_key") or "")
        target = str(action.get("target") or "").casefold()
        if key in focus or any(word in target for word in focus):
            return 0
        if action.get("action") == "handoff":
            return 2
        return 1

    actions.sort(key=_rank)
    planned["next_actions"] = actions
    fills = [item for item in actions if item.get("action") in {"type", "select", "check", "attach", "reobserve"}]
    if fills:
        planned["handoff"] = False
        if planned.get("next_phase") == "user_handoff":
            planned["next_phase"] = "fill_application"
    elif human:
        planned["handoff"] = True
        planned["next_phase"] = "user_handoff"
        if not planned.get("handoff_reason"):
            planned["handoff_reason"] = f"human_owns_{human[0]}"
    if focus or human:
        bits = []
        if focus:
            bits.append("page asks for " + ", ".join(focus))
        if human:
            bits.append("human completes " + ", ".join(human))
        planned["replan_reason"] = "; ".join(bits)[:160]
    return planned


def understand(provider, observation, session=None, profile=None, documents=None, user_intent="", usage=None):
    """AI page understanding. Returns validated dict or error handoff."""
    pack = build_observation_pack(
        observation, session=session, profile=profile, documents=documents, user_intent=user_intent,
    )
    text, error = _ask_provider(provider, _understand_prompt(pack), usage=usage)
    if text is None:
        # Soft failure: callers fall back to Python rules. Never invent values.
        return {
            "ok": False,
            "source": "ai_brain",
            "error": error or "no_model",
            "handoff": False,
            "handoff_reason": f"model_unavailable:{error or 'no_model'}",
            "understanding": None,
        }
    parsed = _object_from_text(text)
    if not parsed:
        return {
            "ok": False,
            "source": "ai_brain",
            "error": "invalid_model_response",
            "handoff": False,
            "handoff_reason": "invalid_model_response",
            "understanding": None,
        }
    understanding = validate_understanding(parsed)
    return {
        "ok": True,
        "source": "ai_brain",
        "error": "",
        "handoff": understanding["handoff"],
        "handoff_reason": understanding["handoff_reason"],
        "understanding": understanding,
        "context_hosts": pack.get("url_host"),
    }


def plan(provider, observation, session=None, profile=None, documents=None, understanding=None, user_intent="", usage=None):
    """AI next-step plan. Returns validated dict or error handoff."""
    pack = build_observation_pack(
        observation, session=session, profile=profile, documents=documents, user_intent=user_intent,
    )
    text, error = _ask_provider(provider, _plan_prompt(pack, understanding), usage=usage)
    if text is None:
        return {
            "ok": False,
            "source": "ai_brain",
            "error": error or "no_model",
            "handoff": False,
            "handoff_reason": f"model_unavailable:{error or 'no_model'}",
            "plan": None,
        }
    parsed = _object_from_text(text)
    if not parsed:
        return {
            "ok": False,
            "source": "ai_brain",
            "error": "invalid_model_response",
            "handoff": False,
            "handoff_reason": "invalid_model_response",
            "plan": None,
        }
    controls = observation.get("controls") if isinstance(observation, dict) else []
    planned = validate_plan(parsed, controls=controls)
    planned = _apply_clerk_focus(planned, pack, observation if isinstance(observation, dict) else {})
    return {
        "ok": True,
        "source": "ai_brain",
        "error": "",
        "handoff": planned["handoff"],
        "handoff_reason": planned["handoff_reason"],
        "plan": planned,
    }


def field_proposer(provider, usage=None):
    """Callable compatible with plan_page / consider_unmapped ask= hook."""

    def _ask(prompt):
        text, error = _ask_provider(provider, prompt, usage=usage)
        if text is None:
            return {"available": False, "reason": error or "unavailable"}
        return text

    return _ask


def mapping_hints_from_understanding(understanding):
    """ref → profile_key for high/medium confidence AI semantics."""
    hints = {}
    if not isinstance(understanding, dict):
        return hints
    for item in understanding.get("field_semantics") or []:
        if not isinstance(item, dict):
            continue
        if item.get("ask_user"):
            continue
        key = str(item.get("profile_key") or "").strip()
        conf = str(item.get("confidence") or "").casefold()
        ref = str(item.get("ref") or "").strip()
        if key and ref and conf in {"high", "medium"}:
            hints[ref.casefold()] = key
    return hints
