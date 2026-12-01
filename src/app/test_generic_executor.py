"""P3 executor checks. Fake model only. No network and no database."""

import json

from app.generic_executor import choose_page, step
from app.gemini_operator import next_action
from app.model_client import complete


def _clear():
    return {
        "read": True,
        "protected": False,
        "final": False,
        "sensitive_inputs": False,
        "page_text": "Application",
    }


def test_generic_prompt_does_not_carry_the_learner_script():
    seen = []

    def ask(prompt):
        seen.append(prompt)
        return {"action": "stop", "reason": "done"}

    next_action(
        {"controls": [{"label": "Applicant Name", "kind": "input", "type": "text"}]},
        {"name": "Asha Singh"},
        ask=ask,
    )

    assert "Learner Licence" not in seen[0]
    assert "sarathi" not in seen[0].lower()
    assert "ISSUE OF LEARNERS" not in seen[0]


def test_learner_prompt_still_keeps_its_own_script():
    seen = []

    def ask(prompt):
        seen.append(prompt)
        return {"action": "stop", "reason": "done"}

    next_action(
        {"controls": [{"label": "Applicant Name", "kind": "input", "type": "text"}]},
        {"name": "Asha Singh"},
        {"state": "Uttar Pradesh", "auth": "sarathi"},
        ask=ask,
    )

    assert "Apply for Learner Licence" in seen[0]
    assert "Sarathi Mobile Authentication" in seen[0]


def test_generic_page_choice_does_not_jump_to_the_learner_site():
    urls = [
        "http://local/application",
        "https://sarathi.parivahan.gov.in/sarathiservice/stateSelection.do",
    ]

    assert choose_page(urls, "http://local/application", learner=False) == "http://local/application"
    assert "sarathi" in choose_page(urls, "http://local/application", learner=True)


def test_two_page_generic_executor_uses_the_shared_plan():
    from app.form_workflow import WorkflowSession

    session = WorkflowSession()
    first = step(
        {
            "url": "http://local/one",
            "fields": [{"id": "name", "label": "Applicant Name", "type": "text", "kind": "input"}],
            "controls": [{"kind": "button", "type": "button", "label": "Next"}],
            "evidence": _clear(),
        },
        {"name": "Asha Singh"},
        session=session,
    )
    second = step(
        {
            "url": "http://local/two",
            "fields": [{"id": "town", "label": "Town", "type": "text", "kind": "input"}],
            "controls": [{"kind": "button", "type": "submit", "label": "Submit"}],
            "evidence": _clear(),
        },
        {"name": "Asha Singh"},
        session=session,
    )

    assert first["actions"][0]["action"] == "type"
    assert first["actions"][0]["profile_key"] == "name"
    assert first["actions"][-1] == {"action": "click", "target": "Next"}
    assert second["plan"]["questions"][0]["en"]
    assert second["plan"]["questions"][0]["hi"]
    assert second["actions"] == []
    assert "sarathi" not in json.dumps(first).lower()
    assert "sarathi" not in json.dumps(second).lower()


def test_one_question_does_not_block_another_verified_fill():
    result = step(
        {
            "url": "http://local/mixed",
            "fields": [
                {"id": "name", "label": "Applicant Name", "type": "text", "kind": "input"},
                {"id": "town", "label": "Town", "type": "text", "kind": "input"},
                {"id": "relative", "label": "Father or Husband Name", "type": "text", "kind": "input"},
            ],
            "controls": [{"kind": "button", "type": "button", "label": "Next"}],
            "evidence": _clear(),
        },
        {"name": "Asha Singh", "father_name": "Ajit Singh"},
    )
    actions = result["actions"]

    assert actions == [{
        "action": "type",
        "target": "Applicant Name",
        "value": "Asha Singh",
        "source": "profile",
        "profile_key": "name",
    }]
    assert result["plan"]["advance"] is None
    assert any(item["kind"] == "missing" for item in result["plan"]["questions"])
    assert any(item["profile_key"] == "" for item in result["plan"]["questions"])
    assert "father_name" not in json.dumps(actions)


def test_radio_and_checkbox_use_check_actions():
    result = step(
        {
            "url": "http://local/choice",
            "fields": [
                {
                    "id": "female",
                    "name": "gender",
                    "label": "Female",
                    "legend": "Gender",
                    "type": "radio",
                    "kind": "input",
                    "value": "",
                },
                {
                    "id": "general",
                    "name": "category",
                    "label": "Category",
                    "type": "checkbox",
                    "kind": "input",
                    "value": "",
                },
            ],
            "controls": [{"kind": "button", "type": "button", "label": "Next"}],
            "evidence": _clear(),
        },
        {"gender": "Female", "category": "General"},
    )
    actions = result["actions"]

    assert {"action": "check", "target": "Female", "value": "Female", "source": "profile"} in actions
    assert {"action": "check", "target": "Category", "value": "General", "source": "profile"} in actions


def test_dynamic_state_fill_still_reobserves_when_block_asks():
    result = step(
        {
            "url": "http://local/place",
            "fields": [
                {
                    "id": "state",
                    "label": "State",
                    "type": "select",
                    "kind": "select",
                    "value": "",
                    "options": [{"label": "Uttar Pradesh"}, {"label": "Bihar"}],
                },
                {"id": "block", "label": "Block", "type": "text", "kind": "input", "value": ""},
            ],
            "controls": [{"kind": "button", "type": "button", "label": "Next"}],
            "evidence": _clear(),
        },
        {"name": "Asha Singh", "state": "Uttar Pradesh", "district": "Lucknow"},
    )
    actions = result["actions"]

    assert any(item.get("action") == "select" and item.get("target") == "State" for item in actions)
    assert actions[-1] == {"action": "reobserve"}
    assert result["plan"]["stop"] == "need_answer"
    assert result["plan"]["advance"] is None


def test_an_already_correct_value_is_not_typed_again():
    result = step(
        {
            "url": "http://local/filled",
            "fields": [
                {"id": "name", "label": "Applicant Name", "type": "text", "kind": "input", "value": "Asha Singh"},
                {"id": "father", "label": "Father Name", "type": "text", "kind": "input", "value": ""},
            ],
            "controls": [{"kind": "button", "type": "button", "label": "Next"}],
            "evidence": _clear(),
        },
        {"name": "Asha Singh", "father_name": "Ajit Singh"},
    )
    targets = [item.get("target") for item in result["actions"]]

    assert "Applicant Name" not in targets
    assert "Father Name" in targets
    assert result["actions"][-1] == {"action": "click", "target": "Next"}


def test_a_protected_page_still_has_no_fill_action():
    result = step(
        {
            "url": "http://local/otp",
            "fields": [
                {"id": "name", "label": "Applicant Name", "type": "text", "kind": "input"},
                {"id": "otp", "label": "Enter OTP", "type": "text", "kind": "input"},
            ],
            "controls": [{"kind": "button", "type": "submit", "label": "Submit"}],
            "evidence": {
                "read": True,
                "protected": True,
                "final": False,
                "sensitive_inputs": True,
                "page_text": "Enter OTP",
            },
        },
        {"name": "Asha Singh"},
    )

    assert result["plan"]["stop"] == "protected"
    assert result["actions"] == []


def test_shared_model_client_reads_text_and_does_not_call_without_a_key(monkeypatch):
    calls = []

    class Response:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def read(self):
            return json.dumps({
                "candidates": [{"content": {"parts": [{"text": "{\"action\":\"stop\"}"}]}}],
            }).encode("utf-8")

    def fake_open(request, timeout):
        calls.append((request.full_url, timeout, request.get_header("X-goog-api-key")))
        return Response()

    monkeypatch.setattr("app.model_client.urlopen", fake_open)

    assert complete("gemini-test", "hello", "fake-key", timeout=7) == '{"action":"stop"}'
    assert calls[0][1] == 7
    assert calls[0][2] == "fake-key"
    try:
        complete("gemini-test", "hello", "")
    except ValueError as error:
        assert "key" in str(error)
    else:
        raise AssertionError("missing key must not call the network")
    assert len(calls) == 1
