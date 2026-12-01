"""Form 93 decisions for an Indian-citizen PAN application.

This layer does not drive the browser. It names which saved fact belongs
in a Form 93 box, and which boxes must stay empty. A missing fact is
information required. Nothing is invented from a neighbouring box.
"""

import re

from app.profile_parts import name_parts


READY = "ready"
REQUIRED = "information_required"
BLANK = "blank"
BLOCKED = "blocked"

_WORDS = re.compile(r"[^a-z0-9]+")
_BLOCKED = re.compile(
    r"\b(otp|one time|captcha|password|passcode|payment|pay now|pay fee|"
    r"final submit|final submission|submit application)\b",
    re.IGNORECASE,
)
_RESIDENCE_STATUS = {
    "resident": "resident",
    "non-resident": "non_resident",
    "non resident": "non_resident",
    "non_resident": "non_resident",
    "not ordinarily resident": "not_ordinarily_resident",
    "resident but not ordinarily resident": "not_ordinarily_resident",
    "not_ordinarily_resident": "not_ordinarily_resident",
}
_COMMUNICATION = {"residence", "office", "representative"}
_PARENT = {"father", "mother"}
_PROOFS = {
    "identity": {"aadhaar", "identity"},
    "address": {"aadhaar", "domicile"},
    "dob": {"10th"},
    "photo": {"photo"},
    "signature": {"signature"},
}


def _words(value):
    return [part for part in _WORDS.split(str(value or "").lower()) if part]


def _blob(field):
    if not isinstance(field, dict):
        return ""
    return " ".join(
        str(field.get(key) or "")
        for key in ("label", "name", "id", "placeholder", "aria_label", "group")
    )


def _has(words, *needles):
    return all(needle in words for needle in needles)


def classify_field(field):
    """Name the Form 93 slot a public box is asking for, or why it is blocked."""
    if not isinstance(field, dict):
        return {"slot": "", "status": REQUIRED, "reason": "the box could not be read"}
    kind = str(field.get("type") or "").lower()
    text = _blob(field)
    words = set(_words(text))
    if "otp" in words or _BLOCKED.search(text) and "otp" in words:
        return {"slot": "otp", "status": BLOCKED, "reason": "automation cannot enter an OTP"}
    if "captcha" in words:
        return {"slot": "captcha", "status": BLOCKED, "reason": "automation cannot enter a CAPTCHA"}
    if words & {"pay", "payment"} or "pay now" in text.lower():
        return {"slot": "payment", "status": BLOCKED, "reason": "payment stays with the user"}
    if kind in {"submit", "button"} and (kind == "submit" or "submit" in words or _BLOCKED.search(text)):
        return {"slot": "final_submit", "status": BLOCKED, "reason": "final submission stays with the user"}
    if "password" in words or "passcode" in words:
        return {"slot": "password", "status": BLOCKED, "reason": "a password stays with the user"}
    if kind == "file" and words & {"photo", "photograph"}:
        return {"slot": "photo", "status": READY, "reason": ""}
    if kind == "file" and words & {"signature", "sign"}:
        return {"slot": "signature", "status": READY, "reason": ""}
    if kind == "file" and "identity" in words:
        return {"slot": "proof_identity", "status": READY, "reason": ""}
    if kind == "file" and "address" in words:
        return {"slot": "proof_address", "status": READY, "reason": ""}
    if kind == "file" and ("birth" in words or "dob" in words):
        return {"slot": "proof_dob", "status": READY, "reason": ""}

    if _has(words, "aadhaar", "name") or _has(words, "aadhar", "name"):
        return {"slot": "aadhaar_name", "status": READY, "reason": ""}
    if ("aadhaar" in words or "aadhar" in words or "uid" in words) and "name" not in words:
        return {"slot": "aadhaar_number", "status": READY, "reason": ""}

    person = ""
    if "father" in words:
        person = "father"
    elif "mother" in words:
        person = "mother"
    elif words & {"applicant", "first", "middle", "last", "surname"} or "full name" in text.lower():
        person = "applicant"
    piece = ""
    if "first" in words:
        piece = "first"
    elif "middle" in words:
        piece = "middle"
    elif "last" in words or "surname" in words:
        piece = "last"
    if "parent" in words and words & {"printed", "print", "card"}:
        return {"slot": "parent_selection", "status": READY, "reason": ""}
    if person in {"father", "mother"}:
        slot = f"{person}_{piece or 'full'}"
        return {"slot": slot, "status": READY, "reason": ""}
    if person == "applicant" and (piece or "full name" in text.lower() or "applicant" in words):
        return {"slot": f"applicant_{piece or 'full'}", "status": READY, "reason": ""}
    if "name" in words and not person:
        return {"slot": "", "status": REQUIRED, "reason": "the box does not say which name"}

    if "office" in words and "address" in words:
        return {"slot": "office_address", "status": READY, "reason": ""}
    if words & {"residence", "residential"} and "address" in words:
        return {"slot": "residence_address", "status": READY, "reason": ""}
    if "communication" in words and "address" in words:
        return {"slot": "communication_address", "status": READY, "reason": ""}
    if "address" in words:
        return {"slot": "", "status": REQUIRED, "reason": "the box does not say which address"}

    if "gender" in words or words == {"sex"} or "sex" in words:
        return {"slot": "gender", "status": READY, "reason": ""}
    if "birth" in words or "dob" in words:
        return {"slot": "dob", "status": READY, "reason": ""}
    if "landline" in words or ("std" in words and "phone" in words):
        return {"slot": "landline", "status": READY, "reason": ""}
    if "country" in words and "code" in words:
        return {"slot": "mobile_country_code", "status": READY, "reason": ""}
    if "mobile" in words or "email" in words:
        slot = "email" if "email" in words else "mobile"
        return {"slot": slot, "status": READY, "reason": ""}
    if "residence" in words and "status" in words:
        return {"slot": "residence_status", "status": READY, "reason": ""}
    if "income" in words:
        return {"slot": "income_source", "status": READY, "reason": ""}
    if words & {"ao", "assessing"} or "area code" in text.lower():
        return {"slot": "ao_code", "status": READY, "reason": ""}
    if "pin" in words or "pincode" in words:
        if "office" in words:
            return {"slot": "office_pin", "status": READY, "reason": ""}
        if words & {"residence", "residential"}:
            return {"slot": "residence_pin", "status": READY, "reason": ""}
        return {"slot": "", "status": REQUIRED, "reason": "the box does not say which PIN"}
    return {"slot": "", "status": REQUIRED, "reason": "this box is not a confirmed Form 93 fact"}


def _saved(profile, key):
    if not isinstance(profile, dict):
        return ""
    return " ".join(str(profile.get(key) or "").split())


def _confirmation(confirmations, key):
    if not isinstance(confirmations, dict):
        return ""
    return str(confirmations.get(key) or "").strip().lower()


def _name_value(profile, person, piece):
    saved = _saved(profile, person)
    if not saved:
        return "", REQUIRED, "the saved profile has no name for this person"
    parts = name_parts(saved)
    if piece == "full":
        return parts["full"], READY, ""
    value = parts.get(piece) or ""
    if value:
        return value, READY, ""
    if piece == "middle":
        return "", BLANK, "the saved name has no middle name"
    return "", REQUIRED, f"the saved name has no {piece} name"


def _address_value(profile, confirmations, kind):
    own = _saved(profile, f"{kind}_address")
    if own:
        return own, READY, ""
    saved = _saved(profile, "address")
    use_as = _confirmation(confirmations, "use_saved_address_as")
    if kind == "residence" and use_as == "residence" and saved:
        return saved, READY, ""
    if kind == "office" and use_as == "office" and saved:
        return saved, READY, ""
    if (
        kind == "office"
        and _confirmation(confirmations, "office_same_as_residence") in {"1", "true", "yes"}
    ):
        residence, status, _reason = _address_value(profile, confirmations, "residence")
        if status == READY and residence:
            return residence, READY, ""
    if kind == "office":
        return "", BLANK, "no office address was saved"
    return "", REQUIRED, "the saved address was not confirmed as the residence address"


def _choice(profile, key, allowed, label):
    raw = " ".join(_saved(profile, key).lower().replace("-", " ").split())
    compact = raw.replace(" ", "_")
    if not raw:
        return "", REQUIRED, f"{label} was not saved"
    if isinstance(allowed, set):
        if compact in allowed:
            return compact, READY, ""
        return "", REQUIRED, f"the saved {label} is not a confirmed choice"
    canonical = allowed.get(raw) or allowed.get(compact)
    if not canonical:
        return "", REQUIRED, f"the saved {label} is not a confirmed choice"
    return canonical, READY, ""


def _consented(document, kind, profile_id, consents):
    document_id = document.get("id")
    for consent in consents or []:
        if not isinstance(consent, dict) or consent.get("consent") is not True:
            continue
        if consent.get("document_id") != document_id or consent.get("profile_id") != profile_id:
            continue
        if str(consent.get("proof") or "") == kind:
            return True
    return False


def _document(kind, documents, profile_id, consents):
    allowed = _PROOFS[kind]
    typed = [
        document for document in documents or []
        if isinstance(document, dict)
        and str(document.get("doc_type") or "").strip().lower() in allowed
    ]
    if not typed:
        return "", REQUIRED, "no applicable document was saved"
    owned = [document for document in typed if document.get("profile_id") == profile_id]
    if not owned:
        return "", REQUIRED, "the document belongs to another profile"
    verified = [document for document in owned if document.get("verified") is True]
    if not verified:
        return "", REQUIRED, "the document is not verified"
    matches = [
        document.get("id")
        for document in verified
        if _consented(document, kind, profile_id, consents)
    ]
    if len(matches) == 1:
        return str(matches[0]), READY, ""
    if len(matches) > 1:
        return "", REQUIRED, "more than one consented document matches this proof"
    return "", REQUIRED, "the document was not consented for this proof"


def _slot_value(slot, profile, confirmations, documents, consents, profile_id):
    person_slots = {
        "applicant_first": ("name", "first"),
        "applicant_middle": ("name", "middle"),
        "applicant_last": ("name", "last"),
        "applicant_full": ("name", "full"),
        "father_first": ("father_name", "first"),
        "father_middle": ("father_name", "middle"),
        "father_last": ("father_name", "last"),
        "father_full": ("father_name", "full"),
        "mother_first": ("mother_name", "first"),
        "mother_middle": ("mother_name", "middle"),
        "mother_last": ("mother_name", "last"),
        "mother_full": ("mother_name", "full"),
    }
    if slot in person_slots:
        person, piece = person_slots[slot]
        return _name_value(profile, person, piece)
    if slot == "aadhaar_name":
        saved = _saved(profile, "aadhaar_name")
        if not saved:
            return "", REQUIRED, "the name printed on Aadhaar was not saved"
        return saved, READY, ""
    if slot == "aadhaar_number":
        digits = re.sub(r"\D", "", _saved(profile, "aadhaar_number"))
        if len(digits) != 12:
            return "", REQUIRED, "a 12-digit Aadhaar number was not saved"
        return digits, READY, ""
    if slot in {"residence_address", "residence_pin"}:
        value, status, reason = _address_value(profile, confirmations, "residence")
        if slot == "residence_pin":
            pin = _saved(profile, "residence_pin") or (
                _saved(profile, "pincode") if status == READY else ""
            )
            if not pin:
                return "", REQUIRED, "the residence PIN was not saved"
            return pin, READY, ""
        return value, status, reason
    if slot in {"office_address", "office_pin"}:
        value, status, reason = _address_value(profile, confirmations, "office")
        if slot == "office_pin":
            if status != READY:
                return "", status, reason
            pin = _saved(profile, "office_pin")
            if not pin:
                return "", REQUIRED, "the office PIN was not saved"
            return pin, READY, ""
        return value, status, reason
    if slot == "communication_address":
        choice = _saved(profile, "communication_address").lower()
        if choice not in _COMMUNICATION:
            return "", REQUIRED, "the address for communication was not selected"
        return choice, READY, ""
    if slot == "mobile_country_code":
        code = re.sub(r"\D", "", _saved(profile, "mobile_country_code"))
        if not code:
            return "", REQUIRED, "the mobile country code was not saved"
        return code, READY, ""
    if slot == "mobile":
        code, code_status, code_reason = _slot_value(
            "mobile_country_code", profile, confirmations, documents, consents, profile_id
        )
        digits = re.sub(r"\D", "", _saved(profile, "mobile"))
        if code_status != READY:
            return "", REQUIRED, code_reason
        if len(digits) != 10:
            return "", REQUIRED, "a 10-digit mobile number was not saved"
        return code + digits, READY, ""
    if slot == "email":
        saved = _saved(profile, "email")
        if "@" not in saved:
            return "", REQUIRED, "an email address was not saved"
        return saved, READY, ""
    if slot == "landline":
        saved = re.sub(r"\D", "", _saved(profile, "landline"))
        if not saved:
            return "", BLANK, "no landline was saved"
        return saved, READY, ""
    if slot == "gender":
        saved = _saved(profile, "gender").lower()
        if saved not in {"male", "female", "transgender", "other"}:
            return "", REQUIRED, "gender was not saved"
        return saved, READY, ""
    if slot == "dob":
        saved = _saved(profile, "dob")
        match = re.fullmatch(r"(\d{4})-(\d{2})-(\d{2})", saved)
        if match is None:
            return "", REQUIRED, "a complete date of birth was not saved"
        year, month, day = match.groups()
        return f"{day}{month}{year}", READY, ""
    if slot == "residence_status":
        return _choice(profile, "residence_status", _RESIDENCE_STATUS, "residence status")
    if slot == "income_source":
        raw = profile.get("income_sources") if isinstance(profile, dict) else None
        if not isinstance(raw, (list, tuple)) or not [item for item in raw if str(item).strip()]:
            return "", REQUIRED, "the source of income was not saved"
        return ", ".join(str(item).strip() for item in raw if str(item).strip()), READY, ""
    if slot == "parent_selection":
        return _choice(profile, "parent_printed", _PARENT, "parent selection")
    if slot == "ao_code":
        saved = _saved(profile, "ao_code")
        if not saved:
            return "", REQUIRED, "the Assessing Officer code was not saved"
        return saved, READY, ""
    if slot in {"proof_identity", "proof_address", "proof_dob", "photo", "signature"}:
        kind = slot.replace("proof_", "")
        return _document(kind, documents, profile_id, consents)
    return "", REQUIRED, "this box is not a confirmed Form 93 fact"


def map_form93(fields, profile, *, documents=None, consents=None, confirmations=None, profile_id=None):
    """Decide each discovered box. Ready items are the only values that may be written."""
    if not isinstance(fields, list):
        raise ValueError("fields must be a list")
    items = []
    seen = {}
    for field in fields:
        found = classify_field(field)
        slot = found.get("slot") or ""
        if found.get("status") == BLOCKED or not slot:
            items.append({
                "slot": slot,
                "label": _blob(field)[:120],
                "status": found.get("status") or REQUIRED,
                "value": "",
                "reason": found.get("reason") or "",
            })
            continue
        seen[slot] = seen.get(slot, 0) + 1
        value, status, reason = _slot_value(
            slot, profile, confirmations, documents, consents, profile_id
        )
        items.append({
            "slot": slot,
            "label": _blob(field)[:120],
            "status": status,
            "value": value if status == READY else "",
            "reason": reason,
        })
    for item in items:
        if item["slot"] and seen.get(item["slot"], 0) > 1 and item["status"] != BLOCKED:
            item["status"] = REQUIRED
            item["value"] = ""
            item["reason"] = "this fact appears in more than one box, so none was filled"
    return {"form": "93", "items": items}
