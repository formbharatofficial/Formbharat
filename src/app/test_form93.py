from app.form93 import BLOCKED, BLANK, READY, REQUIRED, map_form93
from app.runtime_config import PAN_APPLICATION_URL, pan_application_url


def _item(result, slot):
    found = [item for item in result["items"] if item["slot"] == slot]
    assert len(found) == 1
    return found[0]


def _fields():
    labels = [
        ("applicant_first", "First Name", "text"),
        ("applicant_middle", "Middle Name", "text"),
        ("applicant_last", "Last Name", "text"),
        ("aadhaar_name", "Name as per Aadhaar", "text"),
        ("aadhaar_number", "Aadhaar Number", "text"),
        ("father_first", "Father First Name", "text"),
        ("father_middle", "Father Middle Name", "text"),
        ("father_last", "Father Last Name", "text"),
        ("mother_first", "Mother First Name", "text"),
        ("mother_middle", "Mother Middle Name", "text"),
        ("mother_last", "Mother Last Name", "text"),
        ("gender", "Gender", "text"),
        ("dob", "Date of Birth", "text"),
        ("residence_address", "Residence Address", "text"),
        ("office_address", "Office Address", "text"),
        ("communication_address", "Address for Communication", "text"),
        ("mobile", "Mobile Number", "text"),
        ("mobile_country_code", "Country Code", "text"),
        ("email", "Email ID", "text"),
        ("landline", "Landline Number", "text"),
        ("residence_status", "Residence Status", "text"),
        ("income_source", "Source of Income", "text"),
        ("parent_selection", "Parent Name to be printed on the PAN card", "text"),
        ("ao_code", "Assessing Officer code", "text"),
        ("proof_identity", "Proof of Identity", "file"),
        ("proof_address", "Proof of Address", "file"),
        ("proof_dob", "Proof of Date of Birth", "file"),
        ("photo", "Photograph", "file"),
        ("signature", "Signature", "file"),
        ("otp", "Enter the OTP", "text"),
        ("captcha", "Captcha", "text"),
        ("submit", "Submit application", "submit"),
    ]
    return [{"id": slot, "label": label, "name": slot, "type": kind} for slot, label, kind in labels]


def _profile():
    return {
        "name": "Asha Rani Singh",
        "aadhaar_name": "ASHA RANI SINGH",
        "aadhaar_number": "000000000000",
        "father_name": "Ravi Singh",
        "mother_name": "Meera Devi",
        "gender": "Female",
        "dob": "2000-01-01",
        "residence_address": "12 Synthetic Lane",
        "address": "This must not be copied",
        "communication_address": "residence",
        "mobile_country_code": "91",
        "mobile": "6000000099",
        "email": "synthetic@example.com",
        "residence_status": "resident",
        "income_sources": ["salary"],
        "parent_printed": "father",
        "ao_code": "WARD-1",
        "state": "Test State",
    }


def _document(document_id, doc_type, owner=1, verified=True):
    return {"id": document_id, "doc_type": doc_type, "profile_id": owner, "verified": verified}


def _consent(document_id, proof, owner=1):
    return {"document_id": document_id, "proof": proof, "profile_id": owner, "consent": True}


def test_name_parts_come_only_from_the_saved_name():
    result = map_form93(_fields(), _profile(), profile_id=1)
    assert _item(result, "applicant_first")["value"] == "Asha"
    assert _item(result, "applicant_middle")["value"] == "Rani"
    assert _item(result, "applicant_last")["value"] == "Singh"
    single = dict(_profile(), name="Asha")
    short = map_form93(_fields(), single, profile_id=1)
    assert _item(short, "applicant_first")["status"] == READY
    assert _item(short, "applicant_middle")["status"] == BLANK
    assert _item(short, "applicant_middle")["value"] == ""
    assert _item(short, "applicant_last")["status"] == REQUIRED


def test_aadhaar_name_is_not_the_aadhaar_number():
    profile = _profile()
    result = map_form93(_fields(), profile, profile_id=1)
    assert _item(result, "aadhaar_name")["value"] == "ASHA RANI SINGH"
    assert _item(result, "aadhaar_number")["value"] == "000000000000"
    missing_name = dict(profile, aadhaar_name="")
    blocked = map_form93(_fields(), missing_name, profile_id=1)
    name = _item(blocked, "aadhaar_name")
    number = _item(blocked, "aadhaar_number")
    assert name["status"] == REQUIRED
    assert name["value"] == ""
    assert number["value"] == "000000000000"
    assert name["value"] != number["value"]


def test_residence_is_not_copied_into_the_office_address():
    profile = _profile()
    result = map_form93(_fields(), profile, profile_id=1)
    assert _item(result, "residence_address")["value"] == "12 Synthetic Lane"
    office = _item(result, "office_address")
    assert office["status"] == BLANK
    assert office["value"] == ""
    assert "This must not be copied" not in office["value"]

    unlabeled = dict(profile, residence_address="")
    withheld = map_form93(_fields(), unlabeled, profile_id=1)
    assert _item(withheld, "residence_address")["status"] == REQUIRED
    assert _item(withheld, "residence_address")["value"] == ""
    confirmed = map_form93(
        _fields(),
        unlabeled,
        confirmations={"office_same_as_residence": "yes", "use_saved_address_as": "residence"},
        profile_id=1,
    )
    assert _item(confirmed, "residence_address")["value"] == "This must not be copied"
    assert _item(confirmed, "office_address")["value"] == "This must not be copied"


def test_missing_required_facts_stay_empty():
    result = map_form93(_fields(), {"name": "Asha Singh"}, profile_id=1)
    for slot in (
        "gender",
        "dob",
        "email",
        "mobile",
        "communication_address",
        "income_source",
        "parent_selection",
    ):
        item = _item(result, slot)
        assert item["status"] == REQUIRED
        assert item["value"] == ""
    assert _item(result, "landline")["status"] == BLANK
    mobile = _item(result, "mobile")
    assert not mobile["value"].startswith("91")


def test_ao_code_and_residence_status_are_not_inferred():
    profile = _profile()
    profile.pop("ao_code")
    profile["residence_status"] = "citizen"
    result = map_form93(_fields(), profile, profile_id=1)
    ao = _item(result, "ao_code")
    status = _item(result, "residence_status")
    assert ao["status"] == REQUIRED
    assert ao["value"] == ""
    assert "Test State" not in ao["value"]
    assert status["status"] == REQUIRED
    assert status["value"] == ""


def test_documents_need_ownership_and_consent():
    documents = [
        _document(1, "aadhaar", owner=2),
        _document(2, "aadhaar", owner=1, verified=False),
        _document(3, "aadhaar", owner=1),
        _document(4, "photo", owner=1),
        _document(5, "signature", owner=1),
        _document(6, "10th", owner=1),
    ]
    consents = [
        _consent(3, "identity"),
        _consent(4, "photo"),
        _consent(5, "signature"),
        _consent(6, "dob"),
    ]
    result = map_form93(
        _fields(), _profile(), documents=documents, consents=consents, profile_id=1
    )
    assert _item(result, "proof_identity")["value"] == "3"
    assert _item(result, "photo")["value"] == "4"
    assert _item(result, "signature")["value"] == "5"
    assert _item(result, "proof_dob")["value"] == "6"
    address = _item(result, "proof_address")
    assert address["status"] == REQUIRED
    assert address["value"] == ""

    foreign = map_form93(
        _fields(),
        _profile(),
        documents=[_document(1, "aadhaar", owner=9)],
        consents=[_consent(1, "identity", owner=9)],
        profile_id=1,
    )
    assert "another profile" in _item(foreign, "proof_identity")["reason"]


def test_otp_captcha_and_final_submit_are_blocked():
    result = map_form93(_fields(), _profile(), profile_id=1)
    for slot in ("otp", "captcha", "final_submit"):
        item = _item(result, slot)
        assert item["status"] == BLOCKED
        assert item["value"] == ""
    payment = map_form93(
        [{"label": "Pay now", "name": "payment", "type": "submit"}],
        _profile(),
        profile_id=1,
    )
    assert payment["items"][0]["status"] == BLOCKED
    assert payment["items"][0]["value"] == ""


def test_pan_target_is_configurable_and_not_opened_by_the_menu(monkeypatch):
    assert pan_application_url() == PAN_APPLICATION_URL
    assert PAN_APPLICATION_URL == "https://www.pan.utiitsl.com/PAN/newA.html"
    monkeypatch.setenv("FORMBHARAT_PAN_APPLICATION_URL", "https://pan.example.test/form-93")
    assert pan_application_url() == "https://pan.example.test/form-93"
    from app.apply_ui import _flow

    assert _flow("pan")["url"] == "https://pan.example.test/form-93"
    assert "incometax.gov.in/iec/foportal" not in _flow("pan")["url"]
