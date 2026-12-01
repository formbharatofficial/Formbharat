"""Source selection: correct profile keys, no cross-person name bleed, safe API."""

from app.fill_semantics import accept_fill_value
from app.profile_parts import written_value
from app.source_resolver import resolve_field_source


PROFILE = {
    "name": "SHIV SINGH",
    "father_name": "RAMESH KUMAR",
    "mother_name": "SITA DEVI",
    "gender": "male",
    "dob": "1994-04-13",
    "mobile": "9015085550",
    "email": "user@example.com",
    "state": "Uttar Pradesh",
    "district": "Fatehpur",
    "pincode": "22641",
    "address": "VILLAGE-SAIDPUR, POST-DAMPUR",
}


def _assert_no_pii(result, profile=PROFILE):
    blob = " ".join(str(result.get(k) or "") for k in result)
    for value in profile.values():
        text = str(value or "").strip()
        if len(text) >= 4:
            assert text not in blob
            assert text.casefold() not in blob.casefold()


def test_fname_resolves_to_applicant_name_piece():
    field = {"id": "fname", "name": "fname", "label": "First Name", "type": "text"}
    result = resolve_field_source(field, profile=PROFILE)
    assert result["profile_key"] == "name"
    assert result["person"] in {"", "applicant"}
    assert result["name_piece"] == "first"
    assert result["status"] == "ready"
    assert result["value_available"] is True
    assert result["confidence"] in {"high", "medium"}
    assert "value" not in result
    assert written_value("name", PROFILE["name"], field) == "SHIV"
    _assert_no_pii(result)


def test_swdf_name_resolves_to_father_not_applicant():
    field = {"id": "swdfName", "name": "swdfName", "label": "First Name", "type": "text"}
    result = resolve_field_source(field, profile=PROFILE)
    assert result["profile_key"] == "father_name"
    assert result["person"] == "father"
    assert result["name_piece"] == "first"
    assert result["status"] == "ready"
    assert result["value_available"] is True
    assert written_value("father_name", PROFILE["father_name"], field) == "RAMESH"
    _assert_no_pii(result)


def test_reject_applicant_name_onto_swdf_name():
    field = {"id": "swdfName", "name": "swdfName", "label": "First Name", "type": "text"}
    result = resolve_field_source(field, profile=PROFILE)
    assert result["profile_key"] != "name"
    assert result["profile_key"] == "father_name"
    assert accept_fill_value("name", "SHIV", field)[0] is False

    # Even when father_name is absent, never fall back to applicant name.
    no_father = dict(PROFILE)
    no_father.pop("father_name")
    missing = resolve_field_source(field, profile=no_father)
    assert missing["profile_key"] in {"father_name", ""}
    assert missing["profile_key"] != "name" or missing["status"] == "blocked"
    assert missing["value_available"] is False
    assert missing["status"] in {"missing", "blocked"}
    _assert_no_pii(missing, no_father)


def test_pres_pincode_incomplete_five_digit_not_ready():
    field = {"id": "presPinCode", "name": "presPinCode", "type": "text"}
    result = resolve_field_source(field, profile=PROFILE)
    assert result["profile_key"] == "pincode"
    assert result["status"] in {"missing", "blocked"}
    assert result["value_available"] is False
    assert accept_fill_value("pincode", PROFILE["pincode"], field)[0] is False
    assert written_value("pincode", PROFILE["pincode"], field) == ""
    _assert_no_pii(result)

    complete = dict(PROFILE)
    complete["pincode"] = "226410"
    ready = resolve_field_source(field, profile=complete)
    assert ready["status"] == "ready"
    assert ready["value_available"] is True
    assert written_value("pincode", complete["pincode"], field) == "226410"


def test_licence_from_rto_blocked_without_verified_key():
    field = {"id": "licenceFromRTO", "name": "licenceFromRTO", "type": "select"}
    result = resolve_field_source(field, profile=PROFILE)
    assert result["profile_key"] == ""
    assert result["status"] == "blocked"
    assert result["value_available"] is False
    assert result["confidence"] == "low"
    assert accept_fill_value("district", PROFILE["district"], field)[0] is False
    _assert_no_pii(result)


def test_edu_qual_blocked_without_verified_key():
    field = {"id": "eduQual", "type": "select"}
    result = resolve_field_source(field, profile=PROFILE)
    assert result["status"] == "blocked"
    assert result["value_available"] is False
    assert not result["profile_key"]
