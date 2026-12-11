"""Local matrix: every known Sarathi control id → profile key / skip reason.

Does not open a browser or run autofill. Values are checked only by length /
shape so PII is never asserted as plaintext in failures beyond fixtures.
"""

from app.field_understanding import name_piece_of, understand_field
from app.fill_semantics import accept_fill_value
from app.profile_parts import written_value
from app.profile_parts import address_written

PROFILE = {
    "name": "SHIV SINGH",
    "father_name": "RAMESH KUMAR",
    "dob": "1994-04-13",
    "gender": "male",
    "mobile": "9015085550",
    "email": "user@example.com",
    "state": "Uttar Pradesh",
    "district": "Fatehpur",
    "pincode": "226410",
    "address": "VILLAGE-SAIDPUR, POST-DAMPUR",
}

# id, type, expected_key or None, expected_piece or None
# Phase C logical set: fname, lname, swdfName, swdlName, gender, DOB,
# placeOfBirth, state, district, subdistrict, pin, mobile, email, RTO, eduQual, COV
SARATHI_CONTROLS = [
    ("fname", "text", "name", "first"),
    ("mname", "text", "name", "middle"),
    ("lname", "text", "name", "last"),
    ("newFullName", "text", "name", "full"),
    ("swdfName", "text", "father_name", "first"),
    ("swdlName", "text", "father_name", "last"),
    ("swdmName", "text", "father_name", "full"),
    ("relationType", "select", "father_name", None),
    ("gender1", "radio", "gender", None),
    ("dateOfBirth", "text", "dob", None),
    ("age", "text", "dob", None),
    ("placeOfBirth", "text", "district", None),
    ("presState", "select", "state", None),
    ("presDistrict", "select", "district", None),
    ("presSubDistrict", "select", "district", None),
    ("presPinCode", "text", "pincode", None),
    ("permPinCode", "text", "pincode", None),
    ("pincode", "text", "pincode", None),
    ("presHouseNo", "text", "address", None),
    ("presStreet", "text", "address", None),
    ("mobileNumber", "text", "mobile", None),
    ("email", "email", "email", None),
    ("licenceFromState", "select", "state", None),
    ("licenceFromRTO", "select", None, None),
    ("eduQual", "select", None, None),
    ("cov", "checkbox", None, None),
]


def test_sarathi_control_matrix_keys_and_semantics():
    report = {"verified": [], "skipped": [], "failed": []}
    for control_id, control_type, expected_key, expected_piece in SARATHI_CONTROLS:
        box = {
            "id": control_id,
            "name": control_id,
            "type": control_type,
            "label": "First Name" if control_id.endswith("Name") or control_id in {"fname", "swdfName"} else "",
        }
        reading = understand_field(box, profile=PROFILE)
        key = reading.get("profile_key") or ""
        piece = name_piece_of(box) or reading.get("name_piece") or ""
        if expected_key is None:
            if key:
                report["failed"].append({"id": control_id, "why": f"expected_skip_got_{key}"})
            else:
                report["skipped"].append({"id": control_id, "why": reading.get("reason") or "no_verified_key"})
            continue
        if key != expected_key:
            report["failed"].append({"id": control_id, "why": f"key_{key}_expected_{expected_key}"})
            continue
        if expected_piece and piece != expected_piece:
            report["failed"].append({"id": control_id, "why": f"piece_{piece}_expected_{expected_piece}"})
            continue
        value = written_value(key, PROFILE.get(key), box)
        if expected_key == "address" and not value:
            report["skipped"].append({"id": control_id, "why": "freeform_address_has_no_verified_component"})
            continue
        if expected_key == "name" and expected_piece == "first":
            assert value == "SHIV"
            assert " " not in value
        if expected_key == "father_name" and expected_piece == "first":
            assert value == "RAMESH"
            assert accept_fill_value("name", "SHIV", box)[0] is False
        if expected_key == "pincode":
            assert value == "226410"
            assert accept_fill_value("pincode", "SINGH", box)[0] is False
        if expected_piece == "middle" and not value:
            report["skipped"].append({"id": control_id, "why": "middle_name_not_in_profile"})
            continue
        ok, reason = accept_fill_value(key, value, box)
        if not value or not ok:
            report["failed"].append({"id": control_id, "why": reason or "empty_value"})
            continue
        report["verified"].append({"id": control_id, "key": key, "piece": piece or ""})
    assert not report["failed"], report
    assert {row["id"] for row in report["verified"]} >= {
        "fname",
        "lname",
        "swdfName",
        "swdlName",
        "presPinCode",
        "dateOfBirth",
        "presDistrict",
        "mobileNumber",
        "email",
    }
    assert {row["id"] for row in report["skipped"]} >= {"licenceFromRTO", "eduQual", "cov"}


def test_address_components_are_not_guessed_from_one_freeform_line():
    value = "VILLAGE-SAIDPUR, POST-DAMPUR"
    assert address_written(value, {"id": "presHouseNo"}) == "VILLAGE-SAIDPUR"
    assert address_written(value, {"id": "presStreet"}) == "POST-DAMPUR"
    assert address_written("12 Lake Road", {"id": "presHouseNo"}) == ""
    assert address_written("12 Lake Road", {"id": "presStreet"}) == ""
