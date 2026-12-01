"""Gemini chooses the next safe step on any open public form.

The planner model may close a popup, click Next, choose a saved option,
or name a profile key. Code types the saved value. OTP, CAPTCHA,
password, payment, and a live camera stay with the user.
"""

import json
import os
from urllib.error import URLError

from app.model_client import complete
from app.profile import PROFILE_FIELDS
from app.runtime_config import gemini_api_key
from app.safety_controller import classify_action


PLANNER_MODEL = "gemini-flash-lite-latest"
_BLOCKED = (
    "otp",
    "captcha",
    "password",
    "payment",
    "pay now",
    "pay fee",
    "upi",
    "cvv",
    "net banking",
    "debit card",
    "credit card",
    "webcam",
    "live photo",
    "live photograph",
)
_VEHICLES = {
    "lmv": "Light Motor Vehicle / car",
    "mcwg": "Motor Cycle with Gear",
    "mcwog": "Motor Cycle without Gear",
}
_AUTH = {
    "sarathi": "Sarathi Mobile Authentication",
    "aadhaar": "Aadhaar Authentication",
}


def _clean(value):
    return " ".join(str(value or "").split())


def _blocked(value):
    text = _clean(value).lower()
    return any(part in text for part in _BLOCKED)


def _saved_keys(profile):
    saved = profile if isinstance(profile, dict) else {}
    return [
        key for key in PROFILE_FIELDS
        if _clean(saved.get(key))
    ]


def _known(choice):
    item = choice if isinstance(choice, dict) else {}
    lines = []
    for key, raw in item.items():
        value = _clean(raw)
        if not value:
            continue
        name = _clean(key).casefold()
        if name == "vehicle":
            value = _VEHICLES.get(str(raw or ""), value)
        elif name == "auth":
            value = _AUTH.get(str(raw or "").casefold(), value)
        elif name == "district":
            value = value + " (pick the closest listed option)"
        lines.append(f"{_clean(key)}: {value}")
    return "\n".join(lines)


def _has_saved_answers(choice):
    item = choice if isinstance(choice, dict) else {}
    return any(str(value or "").strip() for value in item.values())


def _public_control(item):
    from app.model_client import redact_outbound

    if not isinstance(item, dict):
        return redact_outbound(item)
    hidden = {"value", "password", "otp", "captcha", "text"}
    cleaned = {}
    for key, value in item.items():
        if str(key).lower() in hidden:
            continue
        cleaned[key] = redact_outbound(value) if isinstance(value, str) else value
    return cleaned


def _prompt(brief, keys, choice):
    page = {
        "controls": [_public_control(item) for item in (brief.get("controls") or [])[:40]],
    }
    has_choice = _has_saved_answers(choice)
    saved = _known(choice) if has_choice else "none"
    learner = ""
    if has_choice:
        # Keep the learner walk distinct from a generic public form prompt.
        learner = (
            "Saved learner-licence walk: when the page shows Apply for Learner Licence, "
            "click that exact link. Prefer the saved auth choice such as "
            "Sarathi Mobile Authentication when that control is visible. "
        )
    return (
        "You are filling one open public form page. "
        "Reply with one JSON object and no other text. "
        'Use {"action":"click","target":"visible label"} or '
        '{"action":"select","target":"field label","value":"an option on the page"} or '
        '{"action":"type","target":"field label","profile_key":"one allowed key"} or '
        '{"action":"check","target":"visible choice label"} or '
        '{"action":"stop","reason":"done"}. '
        "Never invent a person's data. Never use OTP, CAPTCHA, password, "
        "payment, fee, UPI, or a live camera. "
        "Do not click Login. "
        + learner
        + "Use a saved service or entry link label when the page shows that exact link. "
        "Do not click promotional or unrelated service buttons. "
        "Click Continue or Next when that only opens the next page. "
        "Read each control's row before its label. "
        "A name box on the applicant's own row uses profile_key name. "
        "A clearly labeled father row uses father_name; a clearly labeled mother row uses mother_name. "
        "A clearly labeled guardian row uses guardian_name. Never type the applicant into a relative's box. "
        "An ambiguous relation, spouse, or husband row must stop for the user; never guess the relative. "
        "Code cuts the saved name. A date box uses dob. "
        "A house, street, locality, or location box uses address. A pincode box uses pincode. "
        "Do not type values that are not in the saved answers or allowed keys. "
        "If the needed value is not in the saved answers or allowed keys, stop.\n"
        "Saved answers:\n" + saved + "\n"
        "Allowed profile keys:\n" + json.dumps(keys) + "\n"
        "Page:\n" + json.dumps(page, ensure_ascii=False)
    )


def _object(text):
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


def _post(prompt, key):
    model = os.environ.get("FORMBHARAT_GEMINI_PLANNER", PLANNER_MODEL).strip() or PLANNER_MODEL
    return _object(complete(model, prompt, key, timeout=25))


def _matches(target, controls):
    wanted = _clean(target).lower()
    if not wanted:
        return False
    for item in controls:
        label = _clean(item.get("label") if isinstance(item, dict) else item).lower()
        if wanted == label or wanted in label or label in wanted:
            return True
    return False


def _control_field(control):
    """The same box shape the HTML pipeline reads, taken from a live control."""
    if not isinstance(control, dict):
        return {}
    from app.form_workflow import reading_field

    group = control.get("group") or control.get("row") or ""
    return reading_field({
        "label": control.get("label") or control.get("text") or "",
        "placeholder": control.get("placeholder") or "",
        "aria_label": control.get("aria_label") or "",
        "id": control.get("id") or "",
        "name": control.get("name") or "",
        "group": group,
        "row": control.get("row") or "",
        "legend": control.get("legend") or "",
        "section": control.get("section") or "",
        "relation": control.get("relation") or "",
        "type": control.get("type") or "",
    })


def _allow(action, brief, keys, profile=None):
    if not isinstance(action, dict):
        return {"action": "stop", "reason": "bad_action"}
    name = _clean(action.get("action")).lower()
    target = _clean(action.get("target"))
    if name == "stop":
        return {"action": "stop", "reason": _clean(action.get("reason")) or "done"}
    controls = brief.get("controls") if isinstance(brief.get("controls"), list) else []
    matched = next((
        item for item in controls
        if isinstance(item, dict)
        and _clean(item.get("label")).casefold() == target.casefold()
    ), None)
    if matched is None:
        return {"action": "stop", "reason": "user_handoff_ambiguous_control"}
    allowed, reason = classify_action(action, matched)
    progression = name == "click" and reason == "user_handoff_submit_capable_control"
    if not allowed and not progression:
        return {"action": "stop", "reason": reason}
    if name == "click":
        # Promo "ISSUE OF …" tiles are not form progression.
        if target.lower().startswith("issue of"):
            return {"action": "stop", "reason": "wrong_service"}
        return {"action": "click", "target": target}
    if name == "check":
        return {"action": "check", "target": target}
    if name == "select":
        value = _clean(action.get("value"))
        if not value:
            return {"action": "stop", "reason": "user_only"}
        return {"action": "select", "target": target, "value": value}
    if name == "type":
        key = _clean(action.get("profile_key"))
        if key not in keys or action.get("value") is not None:
            return {"action": "stop", "reason": "user_only"}
        from app.field_understanding import understand_field

        understood = understand_field(_control_field(matched), model_hint=key, profile=profile)
        if understood.get("decides"):
            if understood.get("ambiguous") or not understood.get("profile_key"):
                from app.form_workflow import question_for

                asked = question_for(_control_field(matched), profile)
                return {
                    "action": "stop",
                    "reason": understood.get("reason") or "user_only",
                    "question": asked,
                }
            if understood.get("profile_key") not in keys:
                return {"action": "stop", "reason": understood.get("reason") or "user_only"}
            key = understood.get("profile_key")
        return {"action": "type", "target": target, "profile_key": key}
    return {"action": "stop", "reason": "bad_action"}


def next_action(brief, profile=None, choice=None, ask=None):
    """Return one allowed action for the open page.

    An open dialog is always closed. A page that asks for OTP or CAPTCHA stops.
    """
    if not isinstance(brief, dict):
        return {"action": "stop", "reason": "bad_page"}
    if brief.get("otp"):
        return {"action": "stop", "reason": "otp_or_captcha"}
    if brief.get("dialog"):
        return {"action": "close"}
    keys = _saved_keys(profile)
    if ask is None and not gemini_api_key():
        return {"action": "stop", "reason": "no_model"}
    caller = ask or (lambda prompt: _post(prompt, gemini_api_key()))
    try:
        action = caller(_prompt(brief, keys, choice))
    except (OSError, URLError, KeyError, TypeError, ValueError, json.JSONDecodeError):
        return {"action": "stop", "reason": "model_failed"}
    return _allow(action, brief, keys, profile)
