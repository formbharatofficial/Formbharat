"""Offline checks for the shared Hindi-English field reading.

No network, no database, and no live portal. The model is a fake function.
"""

from app.field_understanding import understand_field
from app.gemini_operator import next_action
from app.profile_matcher import match_profile_to_fields


_PROFILE = {
    "name": "Asha Singh",
    "father_name": "Ajit Singh",
    "mother_name": "Sunita Devi",
    "guardian_name": "Ramesh Lal",
    "dob": "1990-01-15",
    "address": "House 12, Street 4",
    "category": "OBC",
    "pan_number": "ABCDE1234F",
    "aadhaar_number": "123412341234",
}


def _key(label, **extra):
    field = {"id": "box", "label": label, "name": "box"}
    field.update(extra)
    return match_profile_to_fields([field], _PROFILE)[0]


def test_hindi_english_and_hinglish_father_share_one_key():
    labels = ["Father Name", "पिता का नाम", "pita ji ka naam", "Pitaji"]
    readings = [understand_field({"label": label}, profile=_PROFILE) for label in labels]

    assert {item["profile_key"] for item in readings} == {"father_name"}
    assert all(item["decides"] and not item["ambiguous"] for item in readings)
    filled = [_key(label) for label in labels]
    assert {item["profile_key"] for item in filled} == {"father_name"}
    assert all(item["profile_value"] == "Ajit Singh" for item in filled)


def test_mother_and_guardian_share_one_key_across_spellings():
    mothers = ["Mother Name", "माता का नाम", "mataji ka naam"]
    guardians = ["Guardian Name", "अभिभावक का नाम", "abhibhavak"]

    assert {understand_field({"label": label}, profile=_PROFILE)["profile_key"] for label in mothers} == {"mother_name"}
    assert {_key(label)["profile_value"] for label in mothers} == {"Sunita Devi"}
    assert {understand_field({"label": label}, profile=_PROFILE)["profile_key"] for label in guardians} == {"guardian_name"}
    assert {_key(label)["profile_value"] for label in guardians} == {"Ramesh Lal"}


def test_row_and_section_context_choose_the_person():
    row = _key("", placeholder="FIRST NAME", group="पिता का नाम")
    section = understand_field({
        "label": "Name",
        "legend": "Father Details",
    })

    assert row["profile_value"] == "Ajit"
    assert row["shared_understanding"]["person"] == "father"
    assert section["profile_key"] == "father_name"
    assert section["reason"] == ""


def test_spouse_relation_and_mixed_person_stay_empty_with_a_reason():
    spouse = _key("पति का नाम")
    husband = _key("Spouse Name")
    mixed = _key("Father/Husband Name")
    unchosen = _key("", placeholder="FIRST NAME", group="Relation")

    assert spouse["matched"] is False
    assert "spouse" in spouse["reason"]
    assert husband["matched"] is False
    assert mixed["matched"] is False
    assert unchosen["matched"] is False
    assert "relation" in unchosen["reason"]


def test_date_address_category_and_identity_are_not_guessed():
    lone_date = _key("Date")
    other_birth = _key("Father Date of Birth")
    permanent = _key("स्थायी पता")
    correspondence = _key("Correspondence Address")
    plain = _key("पता")
    current = _key("Current Address")
    category = _key("Category")
    vague_class = _key("General")
    generic_id = _key("पहचान संख्या")

    assert lone_date["matched"] is False
    assert "date of birth" in lone_date["reason"]
    assert other_birth["matched"] is False
    assert "another person" in other_birth["reason"]
    assert permanent["matched"] is False
    assert permanent["shared_understanding"]["address_kind"] == "permanent"
    assert correspondence["matched"] is False
    assert correspondence["shared_understanding"]["address_kind"] == "correspondence"
    assert plain["profile_key"] == "address"
    assert current["profile_key"] == "address"
    assert current["profile_value"] == "House 12, Street 4"
    assert category["profile_value"] == "OBC"
    assert vague_class["matched"] is False
    assert generic_id["matched"] is False
    assert "identity" in generic_id["reason"]


def test_email_placeholder_and_id_map_to_saved_email():
    by_placeholder = understand_field(
        {"label": "name@example.com", "placeholder": "name@example.com", "type": "text"},
        profile=_PROFILE | {"email": "asha.kumari@example.com"},
    )
    by_id = understand_field(
        {"label": "name@example.com", "id": "userEmail", "type": "text"},
        profile=_PROFILE | {"email": "asha.kumari@example.com"},
    )
    assert by_placeholder["profile_key"] == "email"
    assert by_id["profile_key"] == "email"


def test_explicit_identity_needs_a_verified_owned_document():
    pan = {"id": "pan", "label": "PAN", "name": "pan"}
    without_document = match_profile_to_fields([pan], _PROFILE, documents=[])
    other_person = match_profile_to_fields(
        [dict(pan, profile_id=1)],
        _PROFILE,
        documents=[{"doc_type": "pan", "verified": 1, "profile_id": 2}],
    )
    owned = match_profile_to_fields(
        [dict(pan, profile_id=1)],
        _PROFILE,
        documents=[{"doc_type": "pan", "verified": 1, "profile_id": 1}],
    )
    aadhaar = match_profile_to_fields(
        [{"id": "uid", "label": "आधार नंबर", "name": "uid"}],
        _PROFILE,
        documents=[{"doc_type": "aadhaar", "verified": 0, "profile_id": 1}],
    )

    assert without_document[0]["matched"] is False
    assert "PAN" in without_document[0]["reason"]
    assert other_person[0]["matched"] is False
    assert owned[0]["profile_value"] == "ABCDE1234F"
    assert aadhaar[0]["matched"] is False


def test_a_fake_model_cannot_override_the_shared_reading():
    field = {"label": "आवेदक का नाम", "kind": "input", "type": "text"}

    def ask(prompt):
        return {"action": "type", "target": "आवेदक का नाम", "profile_key": "father_name"}

    live = next_action({"controls": [field]}, _PROFILE, ask=ask)
    html = _key("आवेदक का नाम")
    shared = understand_field({"label": "आवेदक का नाम"}, model_hint="father_name", profile=_PROFILE)

    assert live["action"] == "type"
    assert live["profile_key"] == "name"
    assert html["profile_key"] == shared["profile_key"] == "name"
    assert html["profile_value"] == "Asha Singh"


def test_explicit_birth_date_is_used_and_a_sentence_is_not_a_sure_match():
    birth = _key("जन्म तिथि", placeholder="DD-MM-YYYY")
    sentence = match_profile_to_fields(
        [{"id": "notes", "label": "Enter candidate name carefully", "name": "notes"}],
        {"name": "Asha Singh"},
    )[0]

    assert birth["profile_key"] == "dob"
    assert birth["matched"] is True
    assert sentence["profile_key"] == "name"
    assert sentence["matched"] is False
    assert sentence["match_confidence"] == "medium"


def test_student_name_is_the_applicant_and_both_parents_are_not_guessed():
    student = understand_field({"label": "Student Name"}, profile={"name": "Asha Singh"})
    both = understand_field({"label": "Father's/Mother's Name"}, profile={
        "father_name": "Ajit Singh",
        "mother_name": "Meera Singh",
    })

    assert student["profile_key"] == "name"
    assert student["ambiguous"] is False
    assert both["profile_key"] == ""
    assert both["ambiguous"] is True


def test_clear_spellings_map_and_unclear_place_words_do_not():
    profile = {
        "name": "Asha Singh",
        "guardian_name": "Ramesh Lal",
        "address": "12 Lake Road",
        "state": "Uttar Pradesh",
        "district": "Lucknow",
    }
    clear = {
        "अभ्यर्थी का नाम": "name",
        "उम्मीदवार का नाम": "name",
        "संरक्षक का नाम": "guardian_name",
        "निवास स्थान": "address",
        "State": "state",
        "District": "district",
        "Gender": "gender",
        "लिंग": "gender",
    }
    for label, key in clear.items():
        assert understand_field({"label": label}, profile=profile)["profile_key"] == key

    assert understand_field({"label": "Block"}, profile=profile)["profile_key"] == ""
    assert understand_field({"label": "Janm"}, profile=profile)["profile_key"] == ""
    assert understand_field({"label": "स्थायी पता"}, profile=profile)["ambiguous"] is True


def test_a_numbered_certificate_caption_still_names_one_person():
    profile = {"name": "Asha Kumari", "father_name": "Ramesh Kumar", "mother_name": "Sita Kumari"}
    candidate = understand_field({
        "label": "2. Candidate Name (As per Matriculation Certificate) *",
    }, profile=profile)
    verify = understand_field({
        "label": "a. Verify Candidate Name (As per Matriculation Certificate) *",
    }, profile=profile)
    father = understand_field({"label": "6. Father's Name *"}, profile=profile)
    changed = understand_field({"label": "a. New Name / Changed Name"}, profile=profile)

    assert candidate["profile_key"] == "name"
    assert verify["profile_key"] == "name"
    assert father["profile_key"] == "father_name"
    assert changed["profile_key"] == ""


def test_a_zip_uses_the_saved_pincode_and_not_the_street():
    profile = {"address": "123 Test Street", "pincode": "90210", "state": "California"}
    postal = understand_field({"label": "ZIP code", "type": "text"}, profile=profile)
    street = understand_field({"label": "Street address", "type": "text"}, profile=profile)
    missing = understand_field({"label": "Postal code", "type": "text"}, profile={"address": "123 Test Street"})

    assert postal["profile_key"] == "pincode"
    assert postal["decides"] is True
    assert postal["ambiguous"] is False
    assert street["profile_key"] == "address"
    assert missing["profile_key"] == "pincode"
    assert missing["reason"] == "the postal code was not saved"


def test_contact_radios_follow_an_explicit_preference_only():
    options = [{"label": "Email"}, {"label": "Phone"}]
    group = {"label": "Contact me by", "type": "radio", "kind": "radio", "name": "contact", "options": options}
    email = understand_field(group, profile={"email": "asha.kumari@example.com", "contact_preference": "Email"})
    phone = understand_field(group, profile={"mobile": "9000000001", "contact_preference": "Phone"})
    absent = understand_field(group, profile={"email": "asha.kumari@example.com", "mobile": "9000000001"})

    assert email["profile_key"] == "contact_preference"
    assert email["reason"] == ""
    assert phone["profile_key"] == "contact_preference"
    assert absent["profile_key"] == "contact_preference"
    assert absent["reason"] == "the contact preference was not chosen"


def test_a_lone_email_radio_is_not_the_email_address():
    radio = {"label": "Email", "type": "radio"}
    reading = understand_field(
        radio,
        profile={"email": "asha.kumari@example.com", "mobile": "9000000001"},
    )

    assert reading["profile_key"] == "contact_preference"
    assert reading["reason"] == "the contact preference was not chosen"
    assert reading["decides"] is True


def test_a_consent_checkbox_is_not_accepted_from_the_profile():
    field = {
        "label": "I agree that this is a practice form and nothing is sent.",
        "type": "checkbox",
    }
    reading = understand_field(field, profile={"name": "Asha Kumari", "email": "asha.kumari@example.com"})

    assert reading["decides"] is True
    assert reading["ambiguous"] is True
    assert reading["profile_key"] == ""
    assert reading["reason"] == "consent was not confirmed"


def test_sarathi_style_fname_lname_ids_map_to_name_pieces():
    from app.field_understanding import name_piece_of
    from app.profile_parts import written_value

    first = {"id": "fname", "name": "fname", "label": ""}
    middle = {"id": "mname", "name": "mname", "label": ""}
    last = {"id": "lname", "name": "lname", "label": ""}
    full = {"id": "newFullName", "name": "newFullName", "label": "Full Name"}

    assert name_piece_of(first) == "first"
    assert name_piece_of(middle) == "middle"
    assert name_piece_of(last) == "last"
    assert understand_field(first, profile=_PROFILE)["profile_key"] == "name"
    assert written_value("name", "Asha Devi Singh", first) == "Asha"
    assert written_value("name", "Asha Devi Singh", middle) == "Devi"
    assert written_value("name", "Asha Devi Singh", last) == "Singh"
    assert written_value("name", "Asha Devi Singh", full) in {"Asha Devi Singh", "Asha"}


def test_sarathi_portal_ids_map_gender_dob_father_and_address():
    from app.profile_parts import format_dob, written_value

    assert understand_field({"id": "gender1", "name": "gender", "type": "radio"}, profile=_PROFILE)[
        "profile_key"
    ] == "gender"
    assert understand_field({"id": "dateOfBirth", "name": "dateOfBirth", "type": "text"}, profile=_PROFILE)[
        "profile_key"
    ] == "dob"
    assert format_dob("1994-04-13", {"id": "dateOfBirth", "type": "text"}) == "13-04-1994"
    assert written_value("gender", "male", {"id": "gender1", "type": "radio"}) == "Male"
    father = understand_field({"id": "swdmName", "name": "swdmName", "type": "text"}, profile=_PROFILE)
    assert father["profile_key"] == "father_name"
    house = understand_field({"id": "presHouseNo", "name": "presHouseNo", "type": "text"}, profile=_PROFILE)
    assert house["profile_key"] == "address"
    assert written_value("address", "12 MG Road, Lucknow", {"id": "presHouseNo"}) == "12 MG Road"
    assert written_value("father_name", "Ram Singh", {"id": "relationType", "type": "select"}) == "Father"
    assert written_value("dob", "1994-04-13", {"id": "age", "type": "text"}).isdigit()
    assert understand_field({"id": "presPinCode", "name": "presPinCode", "type": "text"}, profile=_PROFILE)[
        "profile_key"
    ] == "pincode"


def test_pincode_must_not_target_mobile_or_relation_blobs():
    from app.browser import BrowserSession

    reject = BrowserSession._blob_rejects_profile_key
    assert reject("presPinCode pin", "pincode") is False
    assert reject("mobileNumber mobile", "pincode") is True
    assert reject("swdmName relation", "pincode") is True
    assert reject("fname first name", "pincode") is True
    assert reject("mobileNumber", "mobile") is False
    assert reject("presPinCode", "mobile") is True
