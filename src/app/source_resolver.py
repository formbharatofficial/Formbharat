"""Profile/document source selection for one form field, with confidence.

Uses the shared field reading and fill gates. Never maps the applicant name
onto father, mother, or guardian boxes. The returned dict never embeds raw
saved values — only whether a usable source exists.
"""

from __future__ import annotations

import re

from app.field_understanding import understand_field
from app.fill_semantics import accept_fill_value
from app.profile_parts import written_value


_RELATION_PERSONS = frozenset({"father", "mother", "guardian"})
_RELATION_KEYS = frozenset({"father_name", "mother_name", "guardian_name"})
_APPLICANT_NAME_KEY = "name"
_BLOCKED_PORTALS = frozenset({
    "licencefromrto",
    "rto",
    "rtooffice",
    "eduqual",
    "qualification",
})
_CONFIDENCE = frozenset({"high", "medium", "low"})


def _portal_id(field):
    if not isinstance(field, dict):
        return ""
    return re.sub(r"[^a-z0-9]", "", str(field.get("id") or field.get("name") or "").casefold())


def _safe_reason(reason):
    """Keep reasons short and free of saved profile text."""
    text = " ".join(str(reason or "").split())
    if len(text) > 120:
        text = text[:117] + "..."
    return text


def _normalize_confidence(value, default="low"):
    text = str(value or "").strip().casefold()
    if text in _CONFIDENCE:
        return text
    if text == "blocked":
        return "low"
    return default


def _saved_raw(profile, key):
    if not key or not isinstance(profile, dict):
        return ""
    return str(profile.get(key) or "").strip()


def _value_ready(profile_key, field, profile):
    """Whether the profile holds a non-empty value that fill gates accept.

    Does not return the value itself.
    """
    if not profile_key:
        return False, "no profile key"
    raw = _saved_raw(profile, profile_key)
    if not raw:
        return False, "source value missing"
    written = written_value(profile_key, raw, field)
    if not written:
        ok, gate_reason = accept_fill_value(profile_key, raw, field)
        if not ok:
            return False, gate_reason or "fill gate rejected value"
        return False, "written value empty"
    ok, gate_reason = accept_fill_value(profile_key, written, field)
    if not ok:
        return False, gate_reason or "fill gate rejected value"
    return True, ""


def _cross_person_blocked(person, profile_key, field):
    """Applicant name must never target relation boxes, and vice versa."""
    key = str(profile_key or "").strip()
    if person in _RELATION_PERSONS and key == _APPLICANT_NAME_KEY:
        return True, "applicant name blocked on relation person"
    if key in _RELATION_KEYS and person == "applicant":
        return True, "relation key blocked on applicant person"
    # Portal-id gates (swdfName + name, fname + father_name).
    if key == _APPLICANT_NAME_KEY:
        ok, reason = accept_fill_value(key, "X", field)
        if not ok and reason == "applicant_name_blocked_on_relation_box":
            return True, reason
    if key in _RELATION_KEYS:
        ok, reason = accept_fill_value(key, "X", field)
        if not ok and reason == "relation_name_blocked_on_applicant_box":
            return True, reason
    return False, ""


def resolve_field_source(field, profile=None, documents=None, page_url=""):
    """Choose the profile source for one box without returning saved PII.

    Returns:
        dict with profile_key, person, address_kind, name_piece, confidence
        (high|medium|low), status (ready|missing|ambiguous|blocked), reason,
        and value_available (bool only).

    Optional ``page_url`` enables site-scoped verified knowledge lookup only
    for that host — never cross-site.
    """
    empty = {
        "profile_key": "",
        "person": "",
        "address_kind": "",
        "name_piece": "",
        "confidence": "low",
        "status": "missing",
        "reason": "the field could not be read",
        "value_available": False,
    }
    if not isinstance(field, dict):
        return empty

    understood = understand_field(field, profile=profile, documents=documents)
    if not isinstance(understood, dict):
        return empty

    profile_key = str(understood.get("profile_key") or "").strip()
    person = str(understood.get("person") or "").strip()
    address_kind = str(understood.get("address_kind") or "").strip()
    name_piece = str(understood.get("name_piece") or "").strip()
    confidence = _normalize_confidence(understood.get("confidence"), "low")
    reason = _safe_reason(understood.get("reason") or "")
    ambiguous = bool(understood.get("ambiguous"))
    match_confidence = str(understood.get("match_confidence") or "").strip().casefold()
    portal = _portal_id(field)

    # Site-scoped verified knowledge may resolve an otherwise empty key for
    # THIS host only. Never invent; never copy across sites.
    if not profile_key and not ambiguous and page_url:
        try:
            from app.site_knowledge import field_fingerprint, lookup, site_key_from_url

            known = lookup(site_key_from_url(page_url), field_fingerprint(field))
            if isinstance(known, dict) and known.get("profile_key"):
                profile_key = str(known["profile_key"])
                confidence = _normalize_confidence(known.get("confidence"), "medium")
                reason = reason or "site_verified_mapping"
        except Exception:
            pass

    # RTO / qualification without a verified profile key stay blocked.
    if portal in _BLOCKED_PORTALS and not profile_key:
        return {
            "profile_key": "",
            "person": person,
            "address_kind": address_kind,
            "name_piece": name_piece,
            "confidence": "low",
            "status": "blocked",
            "reason": reason or "no verified profile key for this portal control",
            "value_available": False,
        }

    blocked, block_reason = _cross_person_blocked(person, profile_key, field)
    if blocked or match_confidence == "blocked":
        return {
            "profile_key": "",
            "person": person,
            "address_kind": address_kind,
            "name_piece": name_piece,
            "confidence": "low",
            "status": "blocked",
            "reason": _safe_reason(block_reason or reason or "source blocked"),
            "value_available": False,
        }

    if ambiguous or (understood.get("decides") and not profile_key):
        status = "ambiguous" if ambiguous else "missing"
        if not profile_key and reason and "not guessed" in reason.casefold():
            status = "ambiguous"
        return {
            "profile_key": "",
            "person": person,
            "address_kind": address_kind,
            "name_piece": name_piece,
            "confidence": "low",
            "status": status,
            "reason": reason or ("ambiguous field" if status == "ambiguous" else "no profile key"),
            "value_available": False,
        }

    if not profile_key:
        return {
            "profile_key": "",
            "person": person,
            "address_kind": address_kind,
            "name_piece": name_piece,
            "confidence": "low",
            "status": "missing",
            "reason": reason or "no profile key",
            "value_available": False,
        }

    # Never invent a second address kind beyond what field_understanding decided.
    # Permanent/correspondence/office already come back ambiguous when only one
    # address is saved; we only resolve when a concrete profile_key remains.

    ready, gate_reason = _value_ready(profile_key, field, profile)
    if ready:
        return {
            "profile_key": profile_key,
            "person": person,
            "address_kind": address_kind,
            "name_piece": name_piece,
            "confidence": confidence if confidence in {"high", "medium"} else "high",
            "status": "ready",
            "reason": reason or "profile source ready",
            "value_available": True,
        }

    # Key known but value absent or rejected by fill semantics (e.g. 5-digit pin).
    missing_reason = gate_reason or reason or "source value missing"
    if "pincode" in str(gate_reason or "").casefold() or (
        profile_key == "pincode" and "six" in str(gate_reason or "").casefold()
    ):
        status = "missing"
        confidence_out = "medium"
    elif gate_reason in {
        "rto_requires_verified_rto_key",
        "qualification_requires_verified_key",
        "applicant_name_blocked_on_relation_box",
        "relation_name_blocked_on_applicant_box",
    }:
        status = "blocked"
        confidence_out = "low"
        profile_key = ""
    else:
        status = "missing"
        confidence_out = "medium"

    return {
        "profile_key": profile_key,
        "person": person,
        "address_kind": address_kind,
        "name_piece": name_piece,
        "confidence": confidence_out,
        "status": status,
        "reason": _safe_reason(missing_reason),
        "value_available": False,
    }
