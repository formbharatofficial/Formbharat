"""Gemini chooses the next safe step on an open government page.

The planner model may close a popup, click Next, choose a saved option,
or name a profile key. Code types the saved value. OTP, CAPTCHA,
password, payment, and a live camera stay with the user.
"""

import json
import os
from urllib.error import URLError
from urllib.request import Request, urlopen

from app.profile import PROFILE_FIELDS
from app.runtime_config import gemini_api_key


PLANNER_MODEL = "gemini-3.8-flash"
_ENDPOINT = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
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
    if _clean(item.get("state")):
        lines.append("state: " + _clean(item.get("state")))
    if _clean(item.get("district")):
        lines.append("district: " + _clean(item.get("district")) + " (pick the closest listed option)")
    vehicle = _VEHICLES.get(str(item.get("vehicle") or ""))
    if vehicle:
        lines.append("vehicle: " + vehicle)
    auth = _AUTH.get(str(item.get("auth") or ""))
    if auth:
        lines.append("auth: " + auth)
    if item:
        lines.append("category: General")
        lines.append("licence: applicant does not hold any driving or learner licence")
    return "\n".join(lines)


def _prompt(brief, keys, choice):
    page = {
        "url": brief.get("url") or "",
        "text": _clean(brief.get("text"))[:1800],
        "controls": (brief.get("controls") or [])[:40],
    }
    return (
        "You are a CSC operator on one open government page. "
        "Reply with one JSON object and no other text. "
        'Use {"action":"click","target":"visible label"} or '
        '{"action":"select","target":"field label","value":"an option on the page"} or '
        '{"action":"type","target":"field label","profile_key":"one allowed key"} or '
        '{"action":"stop","reason":"done"}. '
        "Never invent a person's data. Never use OTP, CAPTCHA, password, "
        "payment, fee, UPI, or a live camera. "
        "Do not click Login. Do not click a contactless service button such as "
        "ISSUE OF LEARNERS LICENCE. Use Apply for Learner Licence for a new learner. "
        "Click Continue, Next, or Submit when that only opens the next page. "
        "Read each control's row before its label. "
        "A first, middle, or last name box on the applicant's own row uses profile_key name. "
        "The same box on a relation, father, husband, spouse, or guardian row uses father_name. "
        "A mother row uses mother_name. Never type the applicant into a relative's box. "
        "Code cuts the saved name. A date box uses dob. An RTO list uses the saved district. "
        "A house, street, locality, or location box uses address. A pincode box uses pincode. "
        "Do not type tehsil, village, place of birth, qualification, blood group, or identification marks "
        "unless that fact is an allowed key. "
        "If the needed value is not in the saved answers or allowed keys, stop.\n"
        "Saved answers:\n" + (_known(choice) or "none") + "\n"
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
    body = json.dumps({
        "contents": [{"parts": [{"text": prompt}]}],
        "generationConfig": {"temperature": 0, "responseMimeType": "application/json"},
    }).encode("utf-8")
    request = Request(
        _ENDPOINT.format(model=model),
        data=body,
        headers={
            "Content-Type": "application/json",
            "x-goog-api-key": key,
        },
        method="POST",
    )
    with urlopen(request, timeout=25) as response:
        payload = json.loads(response.read().decode("utf-8"))
    parts = payload["candidates"][0]["content"]["parts"]
    return _object(parts[0].get("text") or "")


def _matches(target, controls):
    wanted = _clean(target).lower()
    if not wanted:
        return False
    for item in controls:
        label = _clean(item.get("label") if isinstance(item, dict) else item).lower()
        if wanted == label or wanted in label or label in wanted:
            return True
    return False


def _allow(action, brief, keys):
    if not isinstance(action, dict):
        return {"action": "stop", "reason": "bad_action"}
    name = _clean(action.get("action")).lower()
    target = _clean(action.get("target"))
    if name == "stop":
        return {"action": "stop", "reason": _clean(action.get("reason")) or "done"}
    if _blocked(target) or _blocked(action.get("value")) or target.lower() == "login":
        return {"action": "stop", "reason": "user_only"}
    controls = brief.get("controls") if isinstance(brief.get("controls"), list) else []
    if name == "click":
        if "issue of" in target.lower() or "contactless" in target.lower():
            return {"action": "stop", "reason": "wrong_service"}
        if not _matches(target, controls):
            return {"action": "stop", "reason": "missing_target"}
        return {"action": "click", "target": target}
    if name == "select":
        value = _clean(action.get("value"))
        if not value or _blocked(value):
            return {"action": "stop", "reason": "user_only"}
        return {"action": "select", "target": target, "value": value}
    if name == "type":
        key = _clean(action.get("profile_key"))
        if key not in keys or _blocked(target):
            return {"action": "stop", "reason": "user_only"}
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
    return _allow(action, brief, keys)
