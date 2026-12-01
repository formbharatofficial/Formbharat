"""Semantic gates for autofill: reject cross-type values before and after write.

A pincode box must not accept a surname. A first-name box must not accept a
full multi-word name when the control asks for a single piece. Father fields
must never be filled from the applicant name key.
"""

from __future__ import annotations

import re

from app.profile_parts import _date_numbers, mobile_digits, name_piece


def _blob(field):
    if isinstance(field, str):
        return " ".join(str(field).split()).casefold()
    if not isinstance(field, dict):
        return ""
    return " ".join(
        str(field.get(key) or "")
        for key in ("id", "name", "label", "placeholder", "aria_label", "type", "kind")
    ).casefold()


def _compact(field):
    return re.sub(r"[^a-z0-9]", "", _blob(field))


def expected_semantic_type(profile_key, field=None):
    """Return the semantic type this profile key / box must hold."""
    key = str(profile_key or "").strip().casefold()
    compact = _compact(field)
    if key == "pincode" or "pincode" in compact or compact.endswith("pin") or "zip" in compact:
        return "pincode"
    if key == "mobile_country_code" or "countrycode" in compact or (
        "country" in _blob(field) and "code" in _blob(field) and "pin" not in compact
    ):
        return "country_code"
    if key == "mobile":
        return "mobile"
    if key == "dob":
        field_id = ""
        if isinstance(field, dict):
            field_id = str(field.get("id") or "").casefold()
        if field_id == "age" or compact == "age" or _blob(field).strip() in {"age", "years"}:
            return "age"
        return "dob"
    if key == "email":
        return "email"
    if key == "gender":
        return "gender"
    if key in {"state", "district"}:
        return "place"
    if key == "address":
        return "address"
    if key in {
        "name", "father_name", "mother_name", "guardian_name",
        "representative_name", "aadhaar_name",
    }:
        piece = name_piece(field) if field is not None else ""
        if piece == "first":
            return "name_first"
        if piece == "middle":
            return "name_middle"
        if piece == "last":
            return "name_last"
        return "name_full"
    return "text"


def value_fits_semantic(semantic, value):
    """Whether a candidate value is the right shape for this semantic type."""
    text = str(value or "").strip()
    if not text:
        return False, "empty"
    if semantic == "pincode":
        digits = re.sub(r"\D", "", text)
        if re.search(r"[A-Za-z]", text):
            return False, "pincode_has_letters"
        if not digits.isdigit() or not (4 <= len(digits) <= 10):
            return False, "pincode_not_digits"
        return True, ""
    if semantic == "country_code":
        digits = re.sub(r"\D", "", text)
        if not digits.isdigit() or not (1 <= len(digits) <= 4):
            return False, "country_code_bad"
        if re.search(r"[A-Za-z]", text):
            return False, "country_code_has_letters"
        return True, ""
    if semantic == "mobile":
        digits = mobile_digits(text)
        if len(digits) < 10 or not digits.isdigit():
            return False, "mobile_not_digits"
        if re.search(r"[A-Za-z]", text) and "@" not in text:
            # Allow +91 prefix punctuation only.
            if re.sub(r"[\d+\-\s]", "", text):
                return False, "mobile_has_letters"
        return True, ""
    if semantic == "dob":
        if _date_numbers(text) is None and not re.fullmatch(r"\d{1,2}[-/.]\d{1,2}[-/.]\d{4}", text):
            return False, "dob_not_date"
        if re.search(r"[A-Za-z]", text):
            return False, "dob_has_letters"
        return True, ""
    if semantic == "age":
        if not text.isdigit() or not (1 <= int(text) <= 120):
            return False, "age_not_years"
        return True, ""
    if semantic == "email":
        if "@" not in text or "." not in text.split("@")[-1]:
            return False, "email_invalid"
        return True, ""
    if semantic == "gender":
        fold = text.casefold()
        if fold not in {"male", "female", "transgender", "other", "m", "f", "t"} and not fold.startswith(
            ("male", "female", "trans")
        ):
            return False, "gender_unknown"
        return True, ""
    if semantic in {"name_first", "name_middle", "name_last"}:
        if any(ch.isdigit() for ch in text):
            return False, "name_piece_has_digits"
        # Single piece boxes must not hold a full multi-word name.
        if len(text.split()) > 1:
            return False, "name_piece_is_multiword"
        if re.fullmatch(r"\d{4,}", text) or re.fullmatch(r"\d{6}", text):
            return False, "name_piece_looks_numeric"
        return True, ""
    if semantic == "name_full":
        if any(ch.isdigit() for ch in text) and not re.search(r"[A-Za-z]", text):
            return False, "name_full_digits_only"
        if re.fullmatch(r"\d{6}", text):
            return False, "name_full_looks_pincode"
        return True, ""
    if semantic == "place":
        if re.fullmatch(r"\d{6}", text) or re.fullmatch(r"\d{10}", text):
            return False, "place_looks_numeric_id"
        return True, ""
    if semantic == "address":
        if re.fullmatch(r"\d{6}", text):
            return False, "address_looks_pincode"
        return True, ""
    return True, ""


def accept_fill_value(profile_key, value, field):
    """Gate one autofill candidate. Returns (ok, reason)."""
    key = str(profile_key or "").strip().casefold()
    compact = _compact(field)
    # Father/mother boxes must never be filled from the applicant name key.
    if key == "name" and (
        compact.startswith("swd")
        or compact.startswith("rel")
        or "father" in _blob(field)
        or "mother" in _blob(field)
        or "guardian" in _blob(field)
    ):
        return False, "applicant_name_blocked_on_relation_box"
    if key in {"father_name", "mother_name", "guardian_name"} and compact in {
        "fname", "mname", "lname", "newfullname", "fullname",
    }:
        return False, "relation_name_blocked_on_applicant_box"
    # RTO / qualification require an explicit verified key — never district/name bleed.
    if "licencefromrto" in compact or compact in {"rto", "rtooffice"}:
        if key != "rto":
            return False, "rto_requires_verified_rto_key"
    if "eduqual" in compact or "qualification" in _blob(field):
        if key not in {"qualification", "edu_qual", "education"}:
            return False, "qualification_requires_verified_key"
    semantic = expected_semantic_type(key, field)
    if semantic == "pincode":
        digits = re.sub(r"\D", "", str(value or ""))
        if re.search(r"[A-Za-z]", str(value or "")):
            return False, "pincode_has_letters"
        # Use id and name separately — concatenating them turns "pincode"+"pincode"
        # into a token that would miss the exact-id allowlist.
        id_only = ""
        name_only = ""
        label_blob = ""
        if isinstance(field, dict):
            id_only = re.sub(r"[^a-z0-9]", "", str(field.get("id") or "").casefold())
            name_only = re.sub(r"[^a-z0-9]", "", str(field.get("name") or "").casefold())
            label_blob = " ".join(
                str(field.get(k) or "")
                for k in ("label", "placeholder", "aria_label")
            ).casefold()
        indian_ids = {
            "pincode", "pincode1", "pin", "prespincode", "permpincode", "applpincode",
            "postalcode", "postcode",
        }
        # Indian PIN / postal labels require six digits. Generic ZIP (e.g. US 90210)
        # stays on the 4–10 digit gate below — do not treat "zip" as Indian PIN.
        indian_label = any(
            cue in label_blob
            for cue in ("pin code", "pincode", "postal code", "post code", "postalcode")
        ) and "zip" not in label_blob
        indian = id_only in indian_ids or name_only in indian_ids or indian_label
        # Indian PIN / labeled pin boxes require exactly six digits — never invent.
        if indian and len(digits) != 6:
            return False, "pincode_not_six_digits"
        if not digits.isdigit() or not (4 <= len(digits) <= 10):
            return False, "pincode_not_digits"
        return True, ""
    return value_fits_semantic(semantic, value)


def readback_matches(profile_key, expected, observed, field):
    """After writing, confirm the DOM value is still semantically correct."""
    ok, reason = accept_fill_value(profile_key, observed, field)
    if not ok:
        return False, reason or "readback_semantic_fail"
    want = " ".join(str(expected or "").split()).casefold()
    got = " ".join(str(observed or "").split()).casefold()
    if not got:
        return False, "readback_empty"
    if want and got != want and want not in got and got not in want:
        # Radios/selects may store codes; semantic gate already passed.
        semantic = expected_semantic_type(profile_key, field)
        if semantic in {"gender", "place"}:
            return True, ""
        return False, "readback_mismatch"
    return True, ""


_BLOCKED_AUTOFILL_TOKENS = ("otp", "captcha", "password", "passcode", "payment")


def is_blocked_autofill_control(field):
    """True for OTP/CAPTCHA/password/payment controls — never treat as verified fills."""
    return any(token in _blob(field) for token in _BLOCKED_AUTOFILL_TOKENS)


def verify_mismatch_entry(field_id, reason):
    """Build a mismatched verify row with reason codes only (never echo values)."""
    code = str(reason or "readback_mismatch").strip() or "readback_mismatch"
    return {"id": str(field_id or "").strip(), "reason": code}


def verify_skip_entry(field_id, reason):
    """Build a skipped verify row with reason codes only."""
    code = str(reason or "skipped").strip() or "skipped"
    return {"id": str(field_id or "").strip(), "reason": code}
