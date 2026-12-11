"""Privacy-safe context packs for the AI-first agent brain.

Never includes OTP/CAPTCHA/password/payment secrets, raw document bytes,
API keys, or unnecessary PII values. Profile is represented as available
key names only. Field values are redacted or omitted.
"""

from __future__ import annotations

import re

from app.model_client import redact_outbound
from app.profile import PROFILE_FIELDS
from app.site_knowledge import field_fingerprint, lookup, site_key_from_url


_PROTECTED_TOKENS = (
    "otp", "captcha", "password", "passcode", "cvv", "upi",
    "payment", "pay now", "pay fee", "aadhaar", "aadhar", "secret", "token",
)
_FIELD_META = ("id", "name", "type", "kind", "label", "placeholder", "aria_label", "legend", "group")
_MAX_FIELDS = 40
_MAX_PRIOR_PAGES = 8
_MAX_ACTIONS = 20


def _clean(value, limit=120):
    text = " ".join(str(value or "").split())
    if not text:
        return ""
    folded = text.casefold()
    if any(token in folded for token in _PROTECTED_TOKENS):
        return "[protected]"
    return redact_outbound(text)[:limit]


def _field_public(field):
    if not isinstance(field, dict):
        return {}
    out = {}
    for key in _FIELD_META:
        text = _clean(field.get(key), 80)
        if text and text != "[protected]":
            out[key] = text
        elif text == "[protected]":
            out["protected_cue"] = True
    # Never send current typed values (may contain PII/secrets).
    if field.get("required") or field.get("aria_required"):
        out["required_guess"] = True
    return out


def profile_key_availability(profile):
    """Which profile keys have non-empty verified values — never the values."""
    saved = profile if isinstance(profile, dict) else {}
    present = []
    missing = []
    for key in PROFILE_FIELDS:
        if " ".join(str(saved.get(key) or "").split()):
            present.append(key)
        else:
            missing.append(key)
    return {"present_keys": present, "missing_keys": missing}


def document_meta(documents):
    """Document vault metadata only — no OCR text or file paths with PII."""
    rows = []
    for item in documents or []:
        if not isinstance(item, dict):
            continue
        rows.append({
            "document_id": item.get("id") or item.get("document_id"),
            "doc_type": _clean(item.get("doc_type") or item.get("type") or item.get("kind"), 40),
            "verified": bool(item.get("verified") or item.get("is_verified")),
        })
        if len(rows) >= 12:
            break
    return rows


def prior_pages_summary(session):
    """WorkflowSession page history without answer values."""
    pages = getattr(session, "pages", None) or []
    out = []
    for item in pages[-_MAX_PRIOR_PAGES:]:
        if not isinstance(item, dict):
            continue
        out.append({
            "url_host": site_key_from_url(item.get("url") or ""),
            "stop": _clean(item.get("stop"), 40),
            "completed_count": len(item.get("completed") or []),
            "pending_count": len(item.get("pending") or []),
        })
    return out


def pending_questions(session):
    """Pending ask keys/kinds only — strip answer text that may be PII."""
    answers = getattr(session, "answers", None) or {}
    pending = []
    for key, item in list(answers.items())[-_MAX_ACTIONS:]:
        if not isinstance(item, dict):
            continue
        status = str(item.get("status") or "")
        if status == "accepted":
            continue
        pending.append({
            "field_key_tail": str(key or "")[-60:],
            "status": status or "pending",
            "label": _clean(item.get("label"), 60),
        })
    return pending


def action_memory(session):
    """Completed/failed action summaries stored on the session."""
    rows = getattr(session, "action_log", None) or []
    out = []
    for item in rows[-_MAX_ACTIONS:]:
        if not isinstance(item, dict):
            continue
        out.append({
            "action": _clean(item.get("action"), 20),
            "target": _clean(item.get("target"), 60),
            "profile_key": _clean(item.get("profile_key"), 40),
            "result": _clean(item.get("result"), 30),
            "reason": _clean(item.get("reason"), 80),
        })
    return out


def verified_mappings_for_page(url, fields):
    """Host-scoped verified mappings only (keys, not values)."""
    site = site_key_from_url(url)
    found = []
    for field in fields or []:
        if not isinstance(field, dict):
            continue
        fp = field_fingerprint(field)
        hit = lookup(site, fp)
        if hit:
            found.append({
                "fingerprint": fp[:80],
                "profile_key": hit.get("profile_key"),
                "confidence": hit.get("confidence"),
            })
    return found


_HUMAN_ACTION_SNIPPETS = (
    ("otp", "otp"),
    ("captcha", "captcha"),
    ("payment", "payment"),
    ("pay now", "payment"),
    ("pay fee", "payment"),
    ("razorpay", "payment"),
    ("submit", "submit"),
    ("final_submit", "submit"),
    ("final submit", "submit"),
)


def _human_action_reason_code(*snippets):
    """Map handoff/stop text to a coarse reason code — never raw user secrets."""
    for snippet in snippets:
        folded = str(snippet or "").casefold()
        if not folded:
            continue
        for token, code in _HUMAN_ACTION_SNIPPETS:
            if token in folded:
                return code
    return ""


def verified_profile_keys_from_cycle(session):
    """Profile keys confirmed in the last agent cycle (names only)."""
    cycle = getattr(session, "last_agent_cycle", None) if session is not None else None
    if not isinstance(cycle, dict):
        return []
    keys = []
    for row in cycle.get("verified") or []:
        if not isinstance(row, dict):
            continue
        key = str(row.get("profile_key") or "").strip()
        if key in PROFILE_FIELDS and key not in keys:
            keys.append(key)
    return keys


def outstanding_human_action(session, browser=None):
    """Outstanding user-owned step inferred from handoff tokens — code only."""
    snippets = []
    cycle = getattr(session, "last_agent_cycle", None) if session is not None else None
    if isinstance(cycle, dict):
        if cycle.get("handoff"):
            snippets.append(cycle.get("handoff_reason") or "")
        plan = cycle.get("plan") if isinstance(cycle.get("plan"), dict) else {}
        replan = cycle.get("replan") if isinstance(cycle.get("replan"), dict) else {}
        snippets.append(plan.get("stop") or "")
        snippets.append(replan.get("reason") or "")
    if browser is not None and getattr(browser, "_handoff_required", False):
        log = getattr(browser, "_handoff_log", None) or []
        for entry in log[-3:]:
            if isinstance(entry, dict):
                snippets.append(entry.get("reason") or "")
    return _human_action_reason_code(*snippets)


def last_agent_cycle_summary(session):
    """Privacy-safe snapshot of session.last_agent_cycle for model context."""
    cycle = getattr(session, "last_agent_cycle", None) if session is not None else None
    if not isinstance(cycle, dict) or not cycle:
        return {}
    stages = cycle.get("stages") if isinstance(cycle.get("stages"), dict) else {}
    act = stages.get("act") if isinstance(stages.get("act"), dict) else {}
    validate = stages.get("validate") if isinstance(stages.get("validate"), dict) else {}
    plan = cycle.get("plan") if isinstance(cycle.get("plan"), dict) else {}
    verified_keys = verified_profile_keys_from_cycle(session)
    failed_targets = []
    for row in cycle.get("failed") or []:
        if not isinstance(row, dict):
            continue
        label = _clean(row.get("target") or row.get("ref") or row.get("id") or "", 60)
        if label and label != "[protected]":
            failed_targets.append(label)
        else:
            reason = _clean(row.get("reason") or "", 40)
            if reason:
                failed_targets.append(reason)
    stop = _clean(plan.get("stop") or validate.get("stop") or "", 40)
    return {
        "execution_path": _clean(cycle.get("execution_path"), 80),
        "handoff": bool(cycle.get("handoff")),
        "handoff_reason": _clean(cycle.get("handoff_reason"), 120),
        "provider_used": bool(cycle.get("provider_used")),
        "model_attempted": bool(cycle.get("model_attempted")),
        "act_engine": _clean(act.get("engine"), 40),
        "verified_profile_keys": list(verified_keys),
        "failed_targets": failed_targets[:12],
        "reobserve": bool(cycle.get("reobserve")),
        "click_failed": bool(cycle.get("click_failed")),
        "page_unchanged": bool(cycle.get("page_unchanged")),
        "plan_stop": stop,
    }


_BOX_PLACEHOLDERS = {
    "", "select", "--", "---", "----", "choose", "please select",
    "-- select --", "--select--", "select one", "-select-",
}
_STANDALONE_CODE = re.compile(r"(?<!\d)\d{4,8}(?!\d)")
_COMPLAINT_RULES = (
    ("captcha", ("enter valid captcha", "invalid captcha", "captcha is required", "enter captcha")),
    ("otp", ("enter otp", "valid otp", "submit otp", "otp has been sent", "resend otp")),
    ("district", ("select district", "choose district", "district is required", "enter district")),
    ("state", ("select state", "choose state", "state is required")),
    ("dob", ("invalid date", "enter valid date", "date of birth is required", "dob is required")),
    ("name", ("name is required", "enter your name", "applicant name is required")),
)


def _visible_line(text, limit=140):
    """A line a clerk can read. Codes and identity numbers are already removed."""
    cleaned = redact_outbound(str(text or ""))
    cleaned = _STANDALONE_CODE.sub("[code]", cleaned)
    cleaned = " ".join(cleaned.split())
    if not cleaned:
        return ""
    return cleaned[:limit]


def _box_state(field):
    shown = " ".join(str((field or {}).get("value") or "").split()).casefold()
    if not shown:
        return "empty"
    if shown in _BOX_PLACEHOLDERS or shown.startswith(("select ", "choose ", "please ")):
        return "placeholder"
    return "filled"


def _human_only_box(field):
    blob = " ".join(
        str((field or {}).get(key) or "")
        for key in ("id", "name", "label", "placeholder", "aria_label", "type")
    ).casefold()
    return any(token in blob for token in ("otp", "captcha", "password", "passcode", "cvv"))


def _option_labels(field, limit=6):
    labels = []
    count = 0
    for option in (field or {}).get("options") or []:
        if isinstance(option, dict):
            raw = option.get("label") or option.get("value") or ""
        else:
            raw = option
        text = _visible_line(raw, 40)
        folded = text.casefold()
        if not text or folded in _BOX_PLACEHOLDERS or folded.startswith(("select ", "choose ", "please ")):
            continue
        count += 1
        if len(labels) < limit:
            labels.append(text)
    return count, labels


def clerk_view(observation):
    """What a person sees: empty boxes, Select lists, and the red complaint.

    Typed secrets and profile values stay off this view. The model reasons
    from the shape of the page, then Python fills only saved profile keys.
    """
    page = observation if isinstance(observation, dict) else {}
    evidence = page.get("evidence") if isinstance(page.get("evidence"), dict) else {}
    lines = []
    for part in re.split(r"[\n\r]+", str(evidence.get("page_text") or "")):
        line = _visible_line(part)
        folded = line.casefold()
        if not line or "formbharat" in folded or "जारी रखो" in line:
            continue
        lines.append(line)
        if len(lines) >= 8:
            break
    blob = " ".join(lines).casefold()
    complaints = []
    for about, phrases in _COMPLAINT_RULES:
        if any(phrase in blob for phrase in phrases):
            complaints.append({
                "about": about,
                "human_only": about in {"captcha", "otp"},
            })
    boxes = []
    for field in (page.get("fields") or [])[:_MAX_FIELDS]:
        if not isinstance(field, dict):
            continue
        ref = _visible_line(field.get("label") or field.get("id") or field.get("name") or "", 60)
        if not ref:
            continue
        row = {
            "ref": ref,
            "kind": str(field.get("kind") or field.get("type") or "")[:20],
            "state": _box_state(field),
            "human_only": _human_only_box(field),
        }
        if field.get("options"):
            count, sample = _option_labels(field)
            row["option_count"] = count
            if sample:
                row["sample_options"] = sample
        boxes.append(row)
    return {"lines": lines, "complaints": complaints, "fields": boxes}


def build_observation_pack(
    observation,
    session=None,
    profile=None,
    documents=None,
    user_intent="",
    browser=None,
):
    """Structured, redacted pack for Gemini reasoning."""
    page = observation if isinstance(observation, dict) else {}
    fields = [item for item in (page.get("fields") or []) if isinstance(item, dict)]
    controls = [item for item in (page.get("controls") or []) if isinstance(item, dict)]
    evidence = page.get("evidence") if isinstance(page.get("evidence"), dict) else {}
    url = str(page.get("url") or "")
    goal = _clean(
        user_intent or getattr(session, "application_goal", "") or "",
        160,
    )
    public_fields = [_field_public(item) for item in fields[:_MAX_FIELDS]]
    public_controls = [_field_public(item) for item in controls[:_MAX_FIELDS]]
    cycle_keys = verified_profile_keys_from_cycle(session) if session is not None else []
    view = clerk_view(page)
    pack = {
        "user_intent": goal,
        "application_goal": goal,
        "url_host": site_key_from_url(url),
        "title": _clean(page.get("title"), 80),
        "evidence_flags": {
            "read": bool(evidence.get("read")),
            "protected": bool(evidence.get("protected")),
            "sensitive_inputs": bool(evidence.get("sensitive_inputs")),
            "final": bool(evidence.get("final")),
        },
        "page_text_cues": " ".join(view.get("lines") or [])[:400],
        "clerk_view": view,
        "fields": public_fields,
        "controls": public_controls,
        "profile": profile_key_availability(profile),
        "documents": document_meta(documents),
        "prior_pages": prior_pages_summary(session) if session is not None else [],
        "pending_questions": pending_questions(session) if session is not None else [],
        "action_memory": action_memory(session) if session is not None else [],
        "verified_site_mappings": verified_mappings_for_page(url, fields),
        "verified_profile_keys": cycle_keys,
        "last_agent_cycle": last_agent_cycle_summary(session) if session is not None else {},
        "outstanding_human_action": outstanding_human_action(session, browser=browser) if session is not None else "",
        "allowed_profile_keys": list(PROFILE_FIELDS),
        "protected_actions": [
            "otp", "captcha", "password", "payment", "consent", "final_submit",
        ],
    }
    return pack
