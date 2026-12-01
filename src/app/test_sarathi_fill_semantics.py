"""Regression: Sarathi field mapping must not cross-contaminate types."""

from app.field_understanding import name_piece_of, understand_field
from app.fill_semantics import accept_fill_value, expected_semantic_type, readback_matches
from app.profile_parts import written_value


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


def test_applicant_name_pieces_never_dump_full_name_into_fname():
    first = {"id": "fname", "name": "fname", "label": "First Name"}
    last = {"id": "lname", "name": "lname", "label": "Last Name"}
    full = {"id": "newFullName", "name": "newFullName", "label": "Full Name"}

    assert name_piece_of(first) == "first"
    assert written_value("name", PROFILE["name"], first) == "SHIV"
    assert written_value("name", PROFILE["name"], last) == "SINGH"
    assert " " not in written_value("name", PROFILE["name"], first)
    assert written_value("name", PROFILE["name"], full) == "SHIV SINGH"
    assert accept_fill_value("name", "SHIV SINGH", first)[0] is False


def test_relation_boxes_use_father_not_applicant_even_with_first_name_label():
    box = {"id": "swdfName", "name": "swdfName", "label": "First Name", "type": "text"}
    reading = understand_field(box, profile=PROFILE)
    assert reading["profile_key"] == "father_name"
    assert reading["person"] == "father"
    assert name_piece_of(box) == "first"
    assert written_value("father_name", PROFILE["father_name"], box) == "RAMESH"
    assert accept_fill_value("name", "SHIV", box)[0] is False
    assert accept_fill_value("father_name", "SHIV SINGH", box)[0] is False


def test_relation_last_name_and_full_swdm_map_to_father():
    last = {"id": "swdlName", "label": "Last Name"}
    full = {"id": "swdmName", "label": ""}
    assert understand_field(last, profile=PROFILE)["profile_key"] == "father_name"
    assert written_value("father_name", PROFILE["father_name"], last) == "KUMAR"
    assert understand_field(full, profile=PROFILE)["profile_key"] == "father_name"
    assert written_value("father_name", PROFILE["father_name"], full) == "RAMESH KUMAR"


def test_pincode_rejects_letters_and_incomplete_indian_pin():
    pin = {"id": "presPinCode", "name": "presPinCode", "type": "text"}
    header = {"id": "pincode", "name": "pincode", "type": "text"}
    assert accept_fill_value("pincode", "SINGH", pin)[0] is False
    assert accept_fill_value("pincode", "22641", pin)[0] is False
    assert written_value("pincode", "22641", pin) == ""
    assert written_value("pincode", "226410", pin) == "226410"
    assert accept_fill_value("pincode", "SINGH", header)[0] is False
    assert expected_semantic_type("pincode", pin) == "pincode"


def test_rto_and_qualification_stay_empty_without_verified_key():
    rto = understand_field({"id": "licenceFromRTO", "type": "select"}, profile=PROFILE)
    qual = understand_field({"id": "eduQual", "type": "select"}, profile=PROFILE)
    assert not rto.get("profile_key")
    assert not qual.get("profile_key")
    assert accept_fill_value("district", "Fatehpur", {"id": "licenceFromRTO"})[0] is False
    assert accept_fill_value("name", "Graduate", {"id": "eduQual"})[0] is False


def test_district_and_state_portal_ids_map_correctly():
    assert understand_field({"id": "presDistrict"}, profile=PROFILE)["profile_key"] == "district"
    assert understand_field({"id": "presState"}, profile=PROFILE)["profile_key"] == "state"
    assert understand_field({"id": "licenceFromState"}, profile=PROFILE)["profile_key"] == "state"


def test_dob_and_mobile_cross_type_rejected():
    dob = {"id": "dateOfBirth", "type": "text"}
    mobile = {"id": "mobileNumber", "type": "text"}
    assert accept_fill_value("dob", "9015085550", dob)[0] is False
    assert accept_fill_value("mobile", "13-04-1994", mobile)[0] is False
    assert accept_fill_value("dob", "13-04-1994", dob)[0] is True
    assert written_value("dob", PROFILE["dob"], dob) == "13-04-1994"


def test_readback_rejects_surname_in_pincode_box():
    pin = {"id": "pincode", "type": "text"}
    ok, reason = readback_matches("pincode", "226410", "SINGH", pin)
    assert ok is False
    assert "pincode" in reason or "letter" in reason


def test_blob_gate_still_blocks_pincode_into_name_mobile():
    from app.browser import BrowserSession

    reject = BrowserSession._blob_rejects_profile_key
    assert reject("fname first name", "pincode") is True
    assert reject("swdfName", "pincode") is True
    assert reject("mobileNumber", "pincode") is True
    assert reject("presPinCode", "pincode") is False
