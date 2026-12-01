"""Privacy-safe context packs for the AI-first agent brain.

Never includes OTP/CAPTCHA/password/payment secrets, raw document bytes,
API keys, or unnecessary PII values. Profile is represented as available
key names only. Field values are redacted or omitted.
"""

from __future__ import annotations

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


def build_observation_pack(observation, session=None, profile=None, documents=None, user_intent=""):
    """Structured, redacted pack for Gemini reasoning."""
    page = observation if isinstance(observation, dict) else {}
    fields = [item for item in (page.get("fields") or []) if isinstance(item, dict)]
    controls = [item for item in (page.get("controls") or []) if isinstance(item, dict)]
    evidence = page.get("evidence") if isinstance(page.get("evidence"), dict) else {}
    url = str(page.get("url") or "")
    public_fields = [_field_public(item) for item in fields[:_MAX_FIELDS]]
    public_controls = [_field_public(item) for item in controls[:_MAX_FIELDS]]
    pack = {
        "user_intent": _clean(user_intent, 160),
        "url_host": site_key_from_url(url),
        "title": _clean(page.get("title"), 80),
        "evidence_flags": {
            "read": bool(evidence.get("read")),
            "protected": bool(evidence.get("protected")),
            "sensitive_inputs": bool(evidence.get("sensitive_inputs")),
            "final": bool(evidence.get("final")),
        },
        "page_text_cues": _clean(evidence.get("page_text"), 400),
        "fields": public_fields,
        "controls": public_controls,
        "profile": profile_key_availability(profile),
        "documents": document_meta(documents),
        "prior_pages": prior_pages_summary(session) if session is not None else [],
        "pending_questions": pending_questions(session) if session is not None else [],
        "action_memory": action_memory(session) if session is not None else [],
        "verified_site_mappings": verified_mappings_for_page(url, fields),
        "allowed_profile_keys": list(PROFILE_FIELDS),
        "protected_actions": [
            "otp", "captcha", "password", "payment", "consent", "final_submit",
        ],
    }
    return pack
