from app.profile_matcher import match_profile_to_fields


def test_profile_matches_basic_fields():
    profile = {
        "name": "Test User",
        "email": "test@example.com",
        "mobile": "9999999999",
        "dob": "1990-01-01",
        "address": "Prayagraj",
        "country": "in"
    }

    fields = [
        {"id": "name", "label": "Full Name", "name": "name"},
        {"id": "email", "label": "Email", "name": "email"},
        {"id": "mobile", "label": "Mobile Number", "name": "mobile"},
        {"id": "dob", "label": "Date of Birth", "name": "dob"},
        {"id": "address", "label": "Address", "name": "address"},
        {"id": "country", "label": "Country", "name": "country"},
    ]

    result = match_profile_to_fields(fields, profile)

    assert result[0]["profile_value"] == "Test User"
    assert result[1]["profile_value"] == "test@example.com"
    assert result[2]["profile_value"] == "9999999999"
    assert result[3]["profile_value"] == "1990-01-01"
    assert result[4]["profile_value"] == "Prayagraj"
    assert result[5]["profile_value"] == "in"


def test_unknown_field_is_not_filled():
    profile = {"name": "Test User"}

    fields = [
        {"id": "unknown_field", "label": "Father Name", "name": "father_name"}
    ]

    result = match_profile_to_fields(fields, profile)

    assert result[0]["matched"] is False
    assert result[0]["profile_value"] is None


def test_father_and_mother_names_use_their_dedicated_profile_values():
    profile = {
        "name": "Test User",
        "father_name": "Test Father",
        "mother_name": "Test Mother",
    }
    fields = [
        {"id": "father_name", "label": "Father Name", "name": "father_name"},
        {"id": "mother_name", "label": "Mother Name", "name": "mother_name"},
    ]

    result = match_profile_to_fields(fields, profile)

    assert result[0]["matched"] is True
    assert result[0]["profile_key"] == "father_name"
    assert result[0]["profile_value"] == "Test Father"
    assert result[1]["matched"] is True
    assert result[1]["profile_key"] == "mother_name"
    assert result[1]["profile_value"] == "Test Mother"


def test_father_and_mother_names_are_not_invented_without_dedicated_values():
    profile = {"name": "Test User"}
    fields = [
        {"id": "father_name", "label": "Father Name", "name": "father_name"},
        {"id": "mother_name", "label": "Mother Name", "name": "mother_name"},
    ]

    result = match_profile_to_fields(fields, profile)

    assert result[0]["matched"] is False
    assert result[0]["profile_value"] is None
    assert result[1]["matched"] is False
    assert result[1]["profile_value"] is None


def test_guardian_fills_only_its_verified_value_and_not_the_applicant():
    fields = [
        {"id": "guardian_name", "label": "Guardian Name", "name": "guardian_name"},
    ]
    empty = match_profile_to_fields(fields, {"name": "Test User"})
    same = match_profile_to_fields(
        fields,
        {"name": "Test User", "guardian_name": "Test User"},
    )
    separate = match_profile_to_fields(
        fields,
        {
            "name": "Test User",
            "father_name": "Test Father",
            "guardian_name": "Test Guardian",
        },
    )

    assert empty[0]["matched"] is False
    assert empty[0]["profile_value"] is None
    assert same[0]["matched"] is False
    assert same[0]["match_confidence"] == "blocked"
    assert separate[0]["matched"] is True
    assert separate[0]["profile_value"] == "Test Guardian"


def test_medium_confidence_match_is_not_filled():
    profile = {"name": "Test User"}
    fields = [
        {"id": "notes", "label": "Enter candidate name carefully", "name": "notes"}
    ]

    result = match_profile_to_fields(fields, profile)

    assert result[0]["profile_key"] == "name"
    assert result[0]["match_confidence"] == "medium"
    assert result[0]["matched"] is False
    assert result[0]["profile_value"] is None


def test_gender_category_place_and_nationality_use_their_own_fields():
    profile = {
        "gender": "Female",
        "category": "OBC",
        "pincode": "211001",
        "district": "Prayagraj",
        "state": "Uttar Pradesh",
        "nationality": "Indian",
        "country": "in",
    }
    fields = [
        {"id": "gender", "label": "Gender", "name": "gender"},
        {"id": "sex", "label": "Sex", "name": "sex"},
        {"id": "category", "label": "Category", "name": "category"},
        {"id": "caste", "label": "Caste", "name": "caste"},
        {"id": "pincode", "label": "Pincode", "name": "pincode"},
        {"id": "pin_code", "label": "Pin Code", "name": "pin_code"},
        {"id": "district", "label": "District", "name": "district"},
        {"id": "state", "label": "State", "name": "state"},
        {"id": "nationality", "label": "Nationality", "name": "nationality"},
        {"id": "country", "label": "Country", "name": "country"},
    ]

    result = match_profile_to_fields(fields, profile)

    assert [(item["profile_key"], item["profile_value"]) for item in result] == [
        ("gender", "Female"),
        ("gender", "Female"),
        ("category", "OBC"),
        ("category", "OBC"),
        ("pincode", "211001"),
        ("pincode", "211001"),
        ("district", "Prayagraj"),
        ("state", "Uttar Pradesh"),
        ("nationality", "Indian"),
        ("country", "in"),
    ]
    assert all(item["matched"] is True for item in result)
    assert all(item["match_confidence"] == "high" for item in result)


def test_dob_stays_separate_from_age():
    profile = {
        "dob": "1990-01-01",
        "age": "36",
    }
    fields = [
        {"id": "dob", "label": "Date of Birth", "name": "dob"},
        {"id": "age", "label": "Age", "name": "age"},
    ]

    result = match_profile_to_fields(fields, profile)

    assert result[0]["matched"] is True
    assert result[0]["profile_key"] == "dob"
    assert result[0]["profile_value"] == "1990-01-01"
    assert result[1]["matched"] is False
    assert result[1]["profile_key"] is None
    assert result[1]["profile_value"] is None


def test_generic_education_is_not_mapped_to_one_qualification():
    profile = {
        "graduation_degree": "B.A.",
        "other_qualification": "Diploma",
        "tenth_percentage": "80",
    }
    fields = [
        {"id": "education", "label": "Education", "name": "education"},
        {"id": "qualification", "label": "Qualification", "name": "qualification"},
    ]

    result = match_profile_to_fields(fields, profile)

    assert result[0]["matched"] is False
    assert result[0]["profile_key"] is None
    assert result[0]["profile_value"] is None
    assert result[1]["matched"] is False
    assert result[1]["profile_key"] is None
    assert result[1]["profile_value"] is None


def test_saved_fields_fill_on_any_form_when_the_label_is_that_field():
    profile = {
        "tenth_roll_number": "1001",
        "twelfth_passing_year": "2012",
        "graduation_degree": "B.A.",
        "pan_number": "ABCDE1234F",
        "aadhaar_number": "123412341234",
        "name": "Asha",
    }
    fields = [
        {"id": "tenth_roll_number", "label": "10th Roll Number", "name": "tenth_roll_number"},
        {"id": "12th_passing_year", "label": "12th Passing Year", "name": "12th_passing_year"},
        {"id": "graduation_degree", "label": "Graduation Degree", "name": "graduation_degree"},
        {"id": "pan", "label": "PAN", "name": "pan"},
        {"id": "aadhaar_number", "label": "आधार नंबर", "name": "aadhaar_number"},
        {"id": "pwd", "label": "Password", "name": "password", "type": "password"},
        {"id": "go", "label": "Submit", "name": "go", "type": "submit"},
    ]

    result = match_profile_to_fields(fields, profile)

    assert result[0]["matched"] is True
    assert result[0]["profile_value"] == "1001"
    assert result[1]["matched"] is True
    assert result[1]["profile_value"] == "2012"
    assert result[2]["matched"] is True
    assert result[2]["profile_value"] == "B.A."
    assert result[3]["matched"] is True
    assert result[3]["profile_key"] == "pan_number"
    assert result[4]["matched"] is True
    assert result[4]["profile_key"] == "aadhaar_number"
    assert result[5]["matched"] is False
    assert result[5]["match_confidence"] == "blocked"
    assert result[6]["matched"] is False
    assert result[6]["match_confidence"] == "blocked"


def test_otp_and_captcha_are_always_blocked():
    profile = {
        "otp": "123456",
        "captcha": "never-fill",
    }
    fields = [
        {"id": "otp", "label": "OTP", "name": "otp"},
        {"id": "captcha", "label": "Captcha", "name": "captcha"},
    ]

    result = match_profile_to_fields(fields, profile)

    assert all(field["matched"] is False for field in result)
    assert all(field["profile_value"] is None for field in result)
    assert all(field["match_confidence"] == "blocked" for field in result)


def test_a_split_name_and_dated_box_use_the_saved_pieces():
    profile = {
        "name": "Asha Kumari Singh",
        "father_name": "Ajit Kumar",
        "dob": "1990-01-15",
        "district": "fatehppur",
        "gender": "female",
    }
    fields = [
        {"id": "first", "label": "", "placeholder": "FIRST NAME", "group": "Name of the Applicant", "name": "first"},
        {"id": "middle", "label": "", "placeholder": "MIDDLE NAME", "group": "Name of the Applicant", "name": "middle"},
        {"id": "last", "label": "", "placeholder": "LAST NAME", "group": "Name of the Applicant", "name": "last"},
        {"id": "full", "label": "", "placeholder": "FULL NAME", "group": "Full Name as per Records", "name": "full"},
        {"id": "rel_first", "label": "", "placeholder": "FIRST NAME", "group": "Relation", "name": "rel_first"},
        {"id": "dob", "label": "Date of Birth", "placeholder": "DD-MM-YYYY", "name": "dob"},
        {"id": "rto", "label": "RTO Office", "name": "rto", "type": "select"},
        {"id": "sex", "label": "Female", "group": "Gender", "name": "sex", "type": "radio"},
    ]

    result = {field["id"]: field for field in match_profile_to_fields(fields, profile)}

    assert result["first"]["profile_value"] == "Asha"
    assert result["middle"]["profile_value"] == "Kumari"
    assert result["last"]["profile_value"] == "Singh"
    assert result["full"]["profile_value"] == "Asha Kumari Singh"
    assert result["rel_first"]["matched"] is False
    assert result["rel_first"]["profile_value"] is None
    assert result["dob"]["profile_value"] == "15-01-1990"
    assert result["rto"]["profile_key"] == "district"
    assert result["sex"]["profile_value"] == "Female"


def test_a_relation_row_gets_the_father_and_the_address_is_split():
    profile = {
        "name": "shiv singh",
        "father_name": "gulab singh",
        "address": "village-saidpur,post-dampur",
        "pincode": "212641",
        "district": "fatehpur",
    }
    fields = [
        {"id": "app_first", "label": "", "placeholder": "FIRST NAME", "group": "Name of the Applicant", "name": "app_first"},
        {"id": "rel_first", "label": "", "placeholder": "FIRST NAME", "group": "Relation", "name": "rel_first"},
        {"id": "rel_last", "label": "", "placeholder": "LAST NAME", "group": "Relation", "name": "rel_last"},
        {"id": "house", "label": "", "placeholder": "HOUSE/DOOR/FLAT NO", "group": "House/Door/FlatNo", "name": "house"},
        {"id": "street", "label": "", "placeholder": "STREET", "group": "Street/Locality/Police Station", "name": "street"},
        {"id": "pin", "label": "", "placeholder": "PINCODE", "group": "Pincode", "name": "officePin"},
        {"id": "tehsil", "label": "Tehsil", "name": "tehsil", "type": "select"},
        {"id": "birth", "label": "Place of Birth", "name": "birth"},
    ]

    result = {field["id"]: field for field in match_profile_to_fields(fields, profile)}

    assert result["app_first"]["profile_value"] == "shiv"
    assert result["rel_first"]["matched"] is False
    assert result["rel_first"]["profile_value"] is None
    assert result["rel_last"]["matched"] is False
    assert result["rel_last"]["profile_value"] is None
    assert result["house"]["profile_value"] == "village-saidpur"
    assert result["street"]["profile_value"] == "post-dampur"
    assert result["pin"]["profile_value"] == "212641"
    assert result["tehsil"]["matched"] is False
    assert result["birth"]["matched"] is False
