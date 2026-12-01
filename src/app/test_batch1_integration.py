"""Batch 1 integration. Offline only. No database and no live portal."""

from app.fill_engine import fill_form
from app.form_attachments import plan_attachments
from app.form_workflow import WorkflowSession, accept_answer
from app.generic_executor import step


def _clear():
    return {
        "read": True,
        "protected": False,
        "final": False,
        "sensitive_inputs": False,
        "page_text": "Application",
    }


def _page(url, fields, controls=None):
    return {
        "url": url,
        "fields": fields,
        "controls": controls or [{"kind": "button", "type": "button", "label": "Next"}],
        "evidence": _clear(),
    }


_PROFILE = {"name": "Asha Singh", "father_name": "Ajit Singh"}


def test_safe_fields_are_actions_while_town_stays_a_question():
    result = step(_page("http://local/one", [
        {"id": "name", "label": "Applicant Name", "type": "text", "kind": "input"},
        {"id": "father", "label": "Father Name", "type": "text", "kind": "input"},
        {"id": "town", "label": "Town", "type": "text", "kind": "input"},
    ]), _PROFILE)

    assert [item.get("target") for item in result["actions"]] == ["Applicant Name", "Father Name"]
    assert result["plan"]["stop"] == "need_answer"
    assert any("Town" in item["en"] for item in result["plan"]["questions"])
    assert all(item.get("action") != "click" for item in result["actions"])


def test_live_executor_runs_safe_fields_and_does_not_click_next():
    from app.browser import BrowserSession

    browser = BrowserSession()
    executed = []

    def perform(page, action, profile):
        executed.append((page.url, action["action"], action["target"]))
        return True

    browser._perform_action = perform
    page = type("Page", (), {"url": "http://local/one"})()
    planned = step(_page("http://local/one", [
        {"id": "name", "label": "Applicant Name", "type": "text", "kind": "input"},
        {"id": "father", "label": "Father Name", "type": "text", "kind": "input"},
        {"id": "town", "label": "Town", "type": "text", "kind": "input"},
    ]), _PROFILE)
    for action in browser._actions_for_plan(planned):
        browser._perform_action(page, action, _PROFILE)
    browser._network_permit = None

    assert executed == [
        ("http://local/one", "type", "Applicant Name"),
        ("http://local/one", "type", "Father Name"),
    ]
    assert browser._network_permit is None


def test_a_session_answer_updates_only_the_related_field():
    session = WorkflowSession()
    first = step(_page("http://local/one", [
        {"id": "name", "label": "Applicant Name", "type": "text", "kind": "input", "value": "Asha Singh"},
        {"id": "father", "label": "Father Name", "type": "text", "kind": "input", "value": "Ajit Singh"},
        {"id": "town", "label": "Town", "type": "text", "kind": "input"},
    ]), _PROFILE, session=session)
    question = first["plan"]["questions"][0]
    accepted = accept_answer(session, question["field_key"], "Lucknow", {"id": "town", "label": "Town"})
    second = step(_page("http://local/one", [
        {"id": "name", "label": "Applicant Name", "type": "text", "kind": "input", "value": "Asha Singh"},
        {"id": "father", "label": "Father Name", "type": "text", "kind": "input", "value": "Ajit Singh"},
        {"id": "town", "label": "Town", "type": "text", "kind": "input"},
    ]), _PROFILE, session=session)

    assert accepted["accepted"] is True
    assert first["actions"] == []
    assert [item.get("target") for item in second["actions"] if item.get("action") == "type"] == ["Town"]
    assert second["actions"][0]["value"] == "Lucknow"
    assert second["actions"][0]["source"] == "session"
    assert all(item.get("target") != "Applicant Name" for item in second["actions"])
    assert _PROFILE == {"name": "Asha Singh", "father_name": "Ajit Singh"}


def test_attachment_consent_does_not_survive_another_page(tmp_path):
    session = WorkflowSession()
    photo = {
        "id": 2,
        "profile_id": 1,
        "verified": True,
        "doc_type": "photo",
        "filename": "face.jpg",
        "data": b"\xff\xd8\xff",
    }
    field = {"id": "photo", "name": "photo", "type": "file", "label": "Photograph"}
    session.grant_attachment("http://local/one", field, 2, 1)
    stale = plan_attachments(
        [field],
        [photo],
        tmp_path / "stale",
        profile_id=1,
        page_url="http://local/two",
        consents=session.attachment_consents,
    )
    other_user = dict(photo, profile_id=2)
    session.grant_attachment("http://local/two", field, 2, 1)
    foreign = plan_attachments(
        [field],
        [other_user],
        tmp_path / "foreign",
        profile_id=1,
        page_url="http://local/two",
        consents=session.attachment_consents,
    )

    assert stale[0]["status"] != "ready"
    assert stale[0]["reason"] == "consent_required"
    assert "path" not in stale[0]
    assert foreign[0]["reason"] == "wrong_owner"


def test_verified_consent_plans_and_missing_consent_does_not(tmp_path):
    session = WorkflowSession()
    field = {"id": "photo", "name": "photo", "type": "file", "label": "Photograph"}
    from PIL import Image
    import io
    image = Image.new("RGB", (40, 40), "white")
    buffer = io.BytesIO()
    image.save(buffer, format="PNG")
    photo = {
        "id": 2,
        "profile_id": 1,
        "verified": True,
        "doc_type": "photo",
        "filename": "face.png",
        "data": buffer.getvalue(),
    }
    blocked = plan_attachments([field], [photo], tmp_path / "no", profile_id=1, page_url="http://local/one")
    session.grant_attachment("http://local/one", field, 2, 1)
    allowed = plan_attachments(
        [field],
        [photo],
        tmp_path / "yes",
        profile_id=1,
        page_url="http://local/one",
        consents=session.attachment_consents,
    )

    assert blocked[0]["status"] == "needs_user"
    assert "path" not in blocked[0]
    assert allowed[0]["status"] == "ready"
    assert allowed[0]["permission"] == "verified_owned_and_consented"
    assert allowed[0]["page_url"] == "http://local/one"


def test_html_string_does_not_rewrite_an_already_correct_value():
    html = '<form><input id="name" name="name" type="text" value="Asha Singh"></form>'
    result = fill_form(html, [{
        "id": "name",
        "name": "name",
        "type": "text",
        "label": "Applicant Name",
        "matched": True,
        "profile_key": "name",
        "profile_value": "Asha Singh",
    }])

    assert result["filled"] == []
    assert result["skipped"][0]["reason"] == "already shown"
    assert result["html"].count("Asha Singh") == 1
