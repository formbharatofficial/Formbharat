"""P5 local scenarios. No paid API, no real application, no database."""

from app.form_workflow import WorkflowSession
from app.p5_validation import (
    AMBIGUOUS_FORM,
    DOCUMENT_FORM,
    DYNAMIC_FORM,
    GOVERNMENT_FORM,
    MISSING_FORM,
    MIXED_FORM,
    OTP_FORM,
    PAGE_ONE,
    PAGE_TWO,
    RECRUITMENT_FORM,
    SAMPLE_PROFILE,
    clear_evidence,
    validate_page,
    validate_walk,
)
from app.safety_controller import network_decision


def _keys(result):
    return [item.get("profile_key") for item in result["fills"]]


def _targets(result):
    return [item.get("target") for item in result["actions"]]


def test_government_form_fills_known_fields_and_stops_before_submit():
    result = validate_page(GOVERNMENT_FORM, "http://local/application", SAMPLE_PROFILE)

    assert _keys(result) == ["name", "father_name", "dob"]
    assert result["advance"]["target"] == "Next"
    assert "Submit" not in _targets(result)
    assert result["navigation"]["label"] == "Next"
    assert result["navigation"]["gateway"] is True
    assert result["handoff"]["stop"] == ""
    assert result["readback"][0]["already_shown"] is False


def test_government_readback_sees_a_value_already_on_the_page():
    html = GOVERNMENT_FORM.replace(
        '<input id="applicant" name="applicant" type="text">',
        '<input id="applicant" name="applicant" type="text" value="Asha Singh">',
    )
    result = validate_page(html, "http://local/application", SAMPLE_PROFILE)
    shown = [item for item in result["readback"] if item["target"] == "Applicant Name"]

    assert shown[0]["already_shown"] is True
    assert "Applicant Name" not in _targets(result)
    assert "father_name" in _keys(result)


def test_recruitment_form_asks_for_the_post_and_does_not_invent_a_site():
    result = validate_page(RECRUITMENT_FORM, "http://local/recruitment", SAMPLE_PROFILE)

    assert any(item["profile_key"] == "name" for item in result["understanding"])
    assert any(item["kind"] == "choice" and "Post Applied" in item["en"] for item in result["questions"])
    assert result["actions"][0]["profile_key"] == "name"
    assert all(item.get("action") != "click" for item in result["actions"])
    assert "sarathi" not in result["url"]


def test_multipage_form_changes_page_before_the_final_button():
    walked = validate_walk(
        [
            {"html": PAGE_ONE, "url": "http://local/step-1"},
            {"html": PAGE_TWO, "url": "http://local/step-2"},
        ],
        SAMPLE_PROFILE,
    )

    assert walked["pages"][0]["fills"] == ["name"]
    assert walked["pages"][0]["advance"] == "Next"
    assert walked["pages"][1]["fills"] == ["father_name"]
    assert walked["pages"][1]["advance"] == ""
    assert walked["pages"][1]["stop"] == ""


def test_mixed_language_form_uses_the_shared_field_reading():
    result = validate_page(MIXED_FORM, "http://local/mixed", SAMPLE_PROFILE)

    assert _keys(result) == ["name", "father_name"]
    assert result["advance"]["target"] == "Next"
    assert any(item["hi"] for item in result["questions"]) is False


def test_dynamic_dropdown_is_selected_then_reread_before_next():
    result = validate_page(DYNAMIC_FORM, "http://local/choices", SAMPLE_PROFILE)

    assert result["actions"][0]["action"] == "select"
    assert result["actions"][0]["target"] == "Category"
    assert result["actions"][0]["value"] == "General"
    assert result["actions"][1]["action"] == "reobserve"
    assert result["advance"] is None


def test_missing_information_asks_in_hindi_and_english_without_saving_the_profile():
    profile = dict(SAMPLE_PROFILE)
    session = WorkflowSession()
    result = validate_page(MISSING_FORM, "http://local/missing", profile, session=session)

    assert result["questions"][0]["kind"] == "missing"
    assert result["questions"][0]["en"]
    assert result["questions"][0]["hi"]
    assert result["actions"] == []
    assert profile == SAMPLE_PROFILE
    assert session.answers == {}


def test_document_field_is_not_attached_or_invented():
    result = validate_page(DOCUMENT_FORM, "http://local/documents", SAMPLE_PROFILE)
    assert all(item.get("action") != "attach" for item in result["actions"])
    assert all(item.get("profile_key") != "photo" for item in result["fills"])
    assert any(item.get("profile_key") == "name" for item in result["actions"])
    assert any(item["kind"] == "missing" for item in result["questions"])


def test_otp_page_pauses_and_unauthorized_post_is_blocked():
    result = validate_page(
        OTP_FORM,
        "http://local/otp",
        SAMPLE_PROFILE,
        evidence={
            "read": True,
            "protected": True,
            "final": False,
            "sensitive_inputs": True,
            "page_text": "Enter the OTP sent to your mobile",
        },
    )
    blocked, reason = network_decision("POST", "document", "http://local/otp/verify")

    assert result["handoff"]["stop"] == "protected"
    assert result["actions"] == []
    assert blocked is False
    assert reason


def test_final_submit_stays_user_controlled():
    result = validate_page(GOVERNMENT_FORM, "http://local/application", SAMPLE_PROFILE)
    submit = [item for item in result["observation"]["fields"]]

    assert "Submit" not in submit
    assert result["advance"]["target"] == "Next"


def test_stale_screenshot_and_ambiguous_field_and_unreadable_page_fail_closed():
    stale = validate_page(
        '<html><body><input id="blank" type="text"></body></html>',
        "http://local/visual",
        SAMPLE_PROFILE,
        screenshot={"url": "http://local/old", "marker": "old", "image": b"png", "readable": True},
        reader=lambda image, marker: {"readable": True, "suggestions": []},
    )
    ambiguous = validate_page(AMBIGUOUS_FORM, "http://local/relative", SAMPLE_PROFILE)
    unread = validate_page(
        GOVERNMENT_FORM,
        "http://local/application",
        SAMPLE_PROFILE,
        evidence={"read": False, "protected": False, "final": False, "sensitive_inputs": False, "page_text": ""},
    )
    other_origin = network_decision("GET", "document", "https://other.example/form")

    assert stale["handoff"]["stop"] == "unreadable"
    assert stale["observation"]["vision_stop"] == "vision_stale"
    assert ambiguous["understanding"][0]["profile_key"] == ""
    assert "father_name" not in _keys(ambiguous)
    assert unread["handoff"]["stop"] == "unreadable"
    assert unread["actions"] == []
    assert other_origin[0] is False


def test_local_fixture_opens_read_only_in_the_browser(tmp_path):
    page = tmp_path / "application.html"
    page.write_text(GOVERNMENT_FORM, encoding="utf-8")
    from app.browser import Browser, BrowserSession

    html = Browser().open(page.as_uri())
    session = BrowserSession()
    try:
        session.open(page.as_uri())
        brief = session._page_brief(session._page)
    finally:
        session.close()
    labels = [item.get("label") for item in brief.get("controls") or []]

    assert "Applicant Name" in html
    assert "Father Name" in html
    assert "submitted" not in html.lower()
    assert "Applicant Name" in labels
    assert "Next" in labels
    assert "Submit" in labels
    assert session._submission_blocked is False


def test_safe_public_page_is_read_without_submission():
    from app.browser import Browser

    html = Browser().open("https://example.com/")

    assert "Example Domain" in html
    assert "<form" not in html.lower()
