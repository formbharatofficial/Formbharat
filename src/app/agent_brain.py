"""AI-first reasoning brain over ModelProvider.

Returns structured proposals only. Never executes browser actions.
Never invents profile values — only profile_key / ask / handoff / skip.
Python validation is mandatory before any act.
"""

from __future__ import annotations

import json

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
        "You are FormBharat's universal government-form reasoning brain. "
        "Reply with ONE JSON object only. Understand the current page. "
        "Do not invent personal data. Do not request OTP, CAPTCHA, password, "
        "payment, or final submit. Use only allowed_profile_keys. "
        "Schema: {"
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
        "You are FormBharat's planner for one safe next step on a government form. "
        "Reply with ONE JSON object only. Propose actions by profile_key reference — "
        "never include personal values. Prefer ask/handoff when ambiguous or protected. "
        "Never automate OTP, CAPTCHA, password, payment, consent override, or final submit. "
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
        # Never allow applicant key on relative person without explicit relative key.
        if person in {"father", "mother", "guardian"} and key == "name":
            key = ""
            item = dict(item)
            item["ask_user"] = True
            item["reason"] = item.get("reason") or "relative_name_requires_relative_key"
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
    if purpose in {"payment", "login", "auth"}:
        handoff = True
        handoff_reason = handoff_reason or f"protected_or_user_stage:{purpose}"
    return {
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
    handoff = bool(data.get("handoff")) or any(a["action"] == "handoff" for a in actions)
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


def understand(provider, observation, session=None, profile=None, documents=None, user_intent="", usage=None):
    """AI page understanding. Returns validated dict or error handoff."""
    pack = build_observation_pack(
        observation, session=session, profile=profile, documents=documents, user_intent=user_intent,
    )
    text, error = _ask_provider(provider, _understand_prompt(pack), usage=usage)
    if text is None:
        return {
            "ok": False,
            "source": "ai_brain",
            "error": error or "no_model",
            "handoff": True,
            "handoff_reason": f"model_unavailable:{error or 'no_model'}",
            "understanding": None,
        }
    parsed = _object_from_text(text)
    if not parsed:
        return {
            "ok": False,
            "source": "ai_brain",
            "error": "invalid_model_response",
            "handoff": True,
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
            "handoff": True,
            "handoff_reason": f"model_unavailable:{error or 'no_model'}",
            "plan": None,
        }
    parsed = _object_from_text(text)
    if not parsed:
        return {
            "ok": False,
            "source": "ai_brain",
            "error": "invalid_model_response",
            "handoff": True,
            "handoff_reason": "invalid_model_response",
            "plan": None,
        }
    controls = observation.get("controls") if isinstance(observation, dict) else []
    planned = validate_plan(parsed, controls=controls)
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
