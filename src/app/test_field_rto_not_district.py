"""RTO/alternate-licence portal ids must not take district or DOB from profile."""

from app.field_understanding import understand_field
from app.profile_parts import suggest

PROFILE = {
    "name": "Shiv Singh",
    "father_name": "Gulab Singh",
    "dob": "1994-04-13",
    "district": "Fatehpur",
    "state": "Uttar Pradesh",
}


def test_rto_flag_does_not_map_district():
    decision = understand_field(
        {"id": "rtoFlag", "name": "rtoFlag", "label": "RTO Flag", "type": "text"},
        profile=PROFILE,
    )
    assert not decision.get("profile_key"), decision
    assert decision.get("ambiguous") or not decision.get("profile_key")


def test_ekyc_rto_flag_does_not_map_district():
    decision = understand_field(
        {"id": "ekycRtoFlag", "name": "ekycRtoFlag", "type": "text"},
        profile=PROFILE,
    )
    assert not decision.get("profile_key"), decision


def test_profile_suggestion_never_maps_district_into_rto():
    assert suggest({"id": "licenceFromRTO", "label": "RTO Office", "type": "select"}, PROFILE) is None


def test_dl_date_of_birth_not_auto_from_profile_on_alt_path():
    decision = understand_field(
        {"id": "dlDateOfBirth", "name": "dlDateOfBirth", "label": "Date of Birth", "type": "text"},
        profile=PROFILE,
    )
    assert not decision.get("profile_key"), decision
