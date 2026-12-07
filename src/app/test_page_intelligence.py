"""Offline page intelligence checks. Synthetic observations only — no network."""

from app.page_intelligence import analyze_observation


def _evidence(**extra):
    base = {
        "read": True,
        "protected": False,
        "final": False,
        "sensitive_inputs": False,
        "page_text": "Applicant details",
    }
    base.update(extra)
    return base


def test_application_purpose_and_sarathi_style_semantic_keys():
    observation = {
        "url": "http://local/sarathi/application",
        "marker": "page-1",
        "controls": [
            {"id": "fname", "name": "fname", "kind": "input", "type": "text", "label": "First Name"},
            {"id": "swdfName", "name": "swdfName", "kind": "input", "type": "text", "label": "First Name"},
            {"id": "presPinCode", "name": "presPinCode", "kind": "input", "type": "text", "label": "Pin Code"},
            {"id": "presState", "name": "presState", "kind": "select", "type": "select", "label": "State"},
            {"id": "presDistrict", "name": "presDistrict", "kind": "select", "type": "select", "label": "District"},
            {"kind": "button", "type": "button", "label": "Next"},
        ],
        "evidence": _evidence(page_text="Learner licence application form"),
    }
    profile = {"name": "SECRET NAME", "father_name": "SECRET FATHER", "pincode": "226410"}

    result = analyze_observation(observation, profile=profile)

    assert result["page_purpose"] == "application"
    assert result["controls_summary"]["input"] == 3
    assert result["controls_summary"]["select"] == 2
    by_id = {item["id"]: item for item in result["fields"]}
    assert by_id["fname"]["semantic_hint"]["profile_key"] == "name"
    assert by_id["swdfName"]["semantic_hint"]["profile_key"] == "father_name"
    assert by_id["presPinCode"]["semantic_hint"]["profile_key"] == "pincode"
    assert by_id["presState"]["semantic_hint"]["profile_key"] == "state"
    assert by_id["presDistrict"]["semantic_hint"]["profile_key"] == "district"
    assert result["dependencies"]
    assert result["dependencies"][0]["note"] == "state→district"
    assert result["workflow"]["has_cascade"] is True
    assert result["workflow"]["likely_multipage"] is True
    assert "next" in result["workflow"]["advance_labels"]
    assert "applicant" in result["person_roles"] or "father" in result["person_roles"]
    assert result["protected_cues"] is False
    dumped = str(result)
    assert "SECRET NAME" not in dumped
    assert "SECRET FATHER" not in dumped
    assert "226410" not in dumped


def test_application_fields_win_over_otp_in_the_url():
    result = analyze_observation({
        "url": "https://sarathi.example/eKycOTPAuth.do",
        "controls": [
            {"id": "fname", "kind": "input", "type": "text", "label": "Name of the Applicant"},
            {"id": "dateOfBirth", "kind": "input", "type": "text", "label": "Date of Birth"},
            {"id": "presDistrict", "kind": "select", "type": "select", "label": "District"},
        ],
        "evidence": _evidence(page_text="Application for Learner's Licence"),
    })
    assert result["page_purpose"] == "application"


def test_login_and_auth_detection_with_protected_cues():
    login = analyze_observation({
        "url": "http://local/login",
        "controls": [
            {"id": "user", "kind": "input", "type": "text", "label": "Username"},
            {"id": "pass", "kind": "input", "type": "password", "label": "Password"},
        ],
        "evidence": _evidence(page_text="Sign in to continue"),
    })
    otp = analyze_observation({
        "url": "http://local/auth/otp",
        "controls": [
            {"id": "otp", "kind": "input", "type": "text", "label": "Enter OTP"},
            {"id": "captcha", "kind": "input", "type": "text", "label": "CAPTCHA"},
        ],
        "evidence": _evidence(page_text="One time password verification", protected=True),
    })

    assert login["page_purpose"] == "login"
    assert login["protected_cues"] is True
    assert otp["page_purpose"] in {"auth", "login"}
    assert otp["protected_cues"] is True


def test_payment_purpose_and_controls_summary_kinds():
    result = analyze_observation({
        "url": "http://local/fee/payment",
        "controls": [
            {"id": "upi", "kind": "input", "type": "text", "label": "UPI ID"},
            {"id": "agree", "kind": "input", "type": "checkbox", "label": "I agree"},
            {"id": "mode", "kind": "input", "type": "radio", "label": "Card"},
            {"id": "notes", "kind": "textarea", "type": "textarea", "label": "Notes"},
            {"id": "board", "kind": "select", "type": "select", "label": "Board"},
        ],
        "evidence": _evidence(page_text="Pay fee now to complete payment"),
    })

    assert result["page_purpose"] == "payment"
    assert result["protected_cues"] is True
    assert result["controls_summary"] == {
        "input": 1,
        "select": 1,
        "radio": 1,
        "checkbox": 1,
        "textarea": 1,
    }
    assert result["evidence"]["control_count"] == 5


def test_required_guess_and_unlabeled_evidence_counts():
    result = analyze_observation({
        "url": "http://local/form",
        "controls": [
            {"id": "a", "kind": "input", "type": "text", "label": "Name *", "required": True},
            {"id": "b", "kind": "input", "type": "text", "label": ""},
        ],
        "evidence": _evidence(),
    })

    by_id = {item["id"]: item for item in result["fields"]}
    assert by_id["a"]["required_guess"] is True
    assert by_id["a"]["label_present"] is True
    assert by_id["b"]["label_present"] is False
    assert result["evidence"]["unlabeled_count"] == 1
    assert result["evidence"]["url"] == "http://local/form"


def test_uses_existing_fields_list_when_present():
    result = analyze_observation({
        "url": "http://local/prebuilt",
        "controls": [],
        "fields": [
            {"id": "fname", "name": "fname", "type": "text", "kind": "input", "label": "First Name"},
        ],
        "evidence": _evidence(page_text="Application"),
    })

    assert len(result["fields"]) == 1
    assert result["fields"][0]["semantic_hint"]["profile_key"] == "name"
    assert result["evidence"]["control_count"] == 0
