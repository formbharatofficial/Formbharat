"""Trusted vacancy board context for the generic page planner.

These tests use local observations only. They do not read a saved
registration number and they do not call a model.
"""

import json

from app.form_workflow import trusted_board_context
from app.generic_executor import step
from app.safety_controller import classify_action


def _page(url="http://127.0.0.1/local-form", fields=None, evidence=None):
    return {
        "url": url,
        "fields": fields if fields is not None else [
            {"id": "name", "label": "Applicant Name", "type": "text", "kind": "input"},
        ],
        "controls": [{"kind": "button", "type": "button", "label": "Next"}],
        "evidence": evidence or {
            "read": True,
            "protected": False,
            "final": False,
            "sensitive_inputs": False,
            "page_text": "Applicant name",
        },
    }


def _planned(board_context, page=None, profile=None):
    return step(
        page or _page(),
        profile if profile is not None else {"name": "Asha Singh"},
        board_context=board_context,
    )


def _board_questions(plan):
    return [item for item in plan.get("questions") or [] if item.get("kind") == "board"]


def test_ssc_and_rrb_contexts_stay_separate(monkeypatch):
    monkeypatch.setattr(
        "app.board_registration.list_records",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(AssertionError("records were read")),
    )
    decoy = {
        "title": "RRB NTPC",
        "organization": "Railway Recruitment Board",
        "official_link": "https://rrb.example.test/login",
        "registration_number": "SHOULD-NOT-TRAVEL",
    }
    ssc = _planned(trusted_board_context(vacancy={
        **decoy,
        "registration_board": "ssc",
    }))
    rrb = _planned(trusted_board_context(vacancy={
        "title": "SSC CGL",
        "organization": "Staff Selection Commission",
        "official_link": "https://ssc.example.test/otr",
        "registration_board": "rrb",
    }))

    assert ssc["plan"]["board_context"]["board"] == "ssc"
    assert ssc["plan"]["board_context"]["record_type"] == "ssc_otr"
    assert rrb["plan"]["board_context"]["board"] == "rrb"
    assert rrb["plan"]["board_context"]["record_type"] == "rrb_candidate_account"
    assert ssc["plan"]["board_context"]["board"] != rrb["plan"]["board_context"]["board"]
    assert ssc["actions"][0]["profile_key"] == "name"
    assert "SHOULD-NOT-TRAVEL" not in json.dumps(ssc)
    assert "SHOULD-NOT-TRAVEL" not in json.dumps(rrb)
    assert _board_questions(ssc["plan"]) == []
    assert _board_questions(rrb["plan"]) == []


def test_none_does_not_ask_for_a_registration_number(monkeypatch):
    monkeypatch.setattr(
        "app.board_registration.list_records",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(AssertionError("records were read")),
    )
    planned = _planned(trusted_board_context(vacancy={
        "title": "SSC OTR",
        "official_link": "https://ssc.example.test/one-time-registration",
        "registration_board": "none",
    }), page=_page(fields=[
        {"id": "name", "label": "Applicant Name", "type": "text", "kind": "input"},
        {"id": "reg", "label": "Registration Number", "type": "text", "kind": "input"},
    ]))

    assert planned["plan"]["board_context"]["state"] == "skip"
    assert planned["plan"]["board_context"]["board"] == ""
    assert _board_questions(planned["plan"]) == []
    assert all(item.get("profile_key") != "registration_number" for item in planned["actions"])
    assert planned["actions"][0]["value"] == "Asha Singh"


def test_blank_or_unknown_board_asks_without_guessing():
    blank = _planned(trusted_board_context(vacancy={
        "title": "SSC CGL",
        "official_link": "https://ssc.example.test/candidate",
        "registration_board": "",
    }))
    unknown = _planned(trusted_board_context(vacancy={
        "title": "Railway",
        "official_link": "https://rrb.example.test/apply",
        "registration_board": "upsssc",
    }))

    for planned in (blank, unknown):
        assert planned["plan"]["board_context"]["state"] == "ask"
        assert planned["plan"]["board_context"]["board"] == ""
        assert planned["plan"]["board_context"]["trusted"] is False
        question = _board_questions(planned["plan"])[0]
        assert question["en"]
        assert question["hi"]
        assert planned["actions"][0]["profile_key"] == "name"
        assert "ssc_otr" not in json.dumps(planned["plan"]["board_context"])
        assert "rrb_candidate_account" not in json.dumps(planned["plan"]["board_context"])


def test_missing_or_malformed_context_fails_closed():
    missing = _planned(None)
    forged = _planned({
        "state": "board",
        "board": "ssc",
        "record_type": "rrb_candidate_account",
        "trusted": True,
        "reason": "vacancy",
        "registration_number": "HIDDEN",
    })
    broken = _planned(trusted_board_context(vacancy="ssc"))

    assert missing["plan"]["board_context"]["state"] == "untrusted"
    assert missing["plan"]["board_context"]["board"] == ""
    assert _board_questions(missing["plan"]) == []
    assert missing["actions"][0]["value"] == "Asha Singh"
    assert forged["plan"]["board_context"]["state"] == "untrusted"
    assert forged["plan"]["board_context"]["board"] == ""
    assert "HIDDEN" not in json.dumps(forged)
    assert broken["plan"]["board_context"]["state"] == "untrusted"
    assert broken["actions"][0]["profile_key"] == "name"


def test_user_confirmation_is_explicit_and_cannot_override_a_conflict():
    confirmed = trusted_board_context(
        vacancy={"title": "RRB", "registration_board": ""},
        confirmed_board="ssc",
    )
    conflict = trusted_board_context(
        vacancy={"registration_board": "rrb", "title": "SSC"},
        confirmed_board="ssc",
    )

    assert confirmed["state"] == "board"
    assert confirmed["board"] == "ssc"
    assert confirmed["record_type"] == "ssc_otr"
    assert confirmed["reason"] == "user"
    assert conflict["state"] == "ask"
    assert conflict["board"] == ""
    assert conflict["reason"] == "conflict"


def test_future_board_definition_uses_the_same_context():
    from app.board_registration import clear_extra_boards, register_board_definition

    try:
        register_board_definition({
            "board": "ibps",
            "record_type": "ibps_registration",
            "account_name_hi": "पंजीकरण",
            "account_name_en": "Registration",
            "board_name_hi": "आईबीपीएस",
            "board_name_en": "IBPS",
            "portal_url": "https://example.test/ibps",
        })
        context = trusted_board_context(vacancy={"registration_board": "ibps"})
    finally:
        clear_extra_boards()

    assert context["board"] == "ibps"
    assert context["record_type"] == "ibps_registration"
    assert trusted_board_context(vacancy={"registration_board": "ibps"})["state"] == "ask"


def test_a_registered_future_board_is_stored_on_the_same_vacancy(monkeypatch, tmp_path):
    import pytest

    from app import vacancy
    from app.board_registration import clear_extra_boards, register_board_definition
    from app.rendered_assist import _board_context_for_vacancy

    monkeypatch.setattr(vacancy, "DB_PATH", tmp_path / "future-board.db")
    vacancy.init_vacancy_db()
    definition = {
        "board": "ibps",
        "record_type": "ibps_registration",
        "account_name_hi": "पंजीकरण",
        "account_name_en": "Registration",
        "board_name_hi": "आईबीपीएस",
        "board_name_en": "IBPS",
    }
    try:
        with pytest.raises(ValueError):
            vacancy.create_vacancy(
                title="Future Exam",
                organization="Example Board",
                official_link="https://example.test/future",
                registration_board="ibps",
            )
        register_board_definition(definition)
        vacancy_id = vacancy.create_vacancy(
            title="SSC looking title",
            organization="Example Board",
            official_link="https://example.test/future",
            registration_board="ibps",
        )
        context = _board_context_for_vacancy(vacancy_id)
        planned = _planned(context)
    finally:
        clear_extra_boards()

    assert context["state"] == "board"
    assert context["trusted"] is True
    assert context["board"] == "ibps"
    assert context["record_type"] == "ibps_registration"
    assert "registration_number" not in context
    assert planned["plan"]["board_context"]["board"] == "ibps"
    assert planned["actions"][0]["profile_key"] == "name"
    stored = vacancy.get_vacancy(vacancy_id)
    assert stored["registration_board"] == "ibps"
    assert stored["title"] == "SSC looking title"
    assert _board_context_for_vacancy(vacancy_id)["state"] == "ask"
    with pytest.raises(ValueError):
        vacancy.create_vacancy(
            title="Future Exam",
            organization="Example Board",
            official_link="https://example.test/future",
            registration_board="ibps",
        )
    with pytest.raises(ValueError):
        vacancy.create_vacancy(
            title="UPSSSC",
            organization="Example Board",
            official_link="https://example.test/future",
            registration_board="upsssc",
        )


def test_saved_vacancy_reaches_the_agent_without_a_registration_number(monkeypatch, tmp_path):
    from app import vacancy
    from app.rendered_assist import _board_context_for_vacancy

    monkeypatch.setattr(vacancy, "DB_PATH", tmp_path / "boards.db")
    vacancy.init_vacancy_db()
    vacancy_id = vacancy.create_vacancy(
        title="RRB NTPC",
        organization="Railway Recruitment Board",
        official_link="https://rrb.example.test/candidate-login",
        registration_board="ssc",
    )
    context = _board_context_for_vacancy(vacancy_id)
    planned = _planned(context)

    assert context["board"] == "ssc"
    assert context["record_type"] == "ssc_otr"
    assert "registration_number" not in context
    assert planned["plan"]["board_context"]["board"] == "ssc"
    assert _board_context_for_vacancy(None) is None
    assert _board_context_for_vacancy("bad")["state"] == "untrusted"


def test_protected_actions_stay_blocked_with_board_context():
    planned = _planned(
        trusted_board_context(vacancy={"registration_board": "ssc"}),
        page=_page(
            url="http://127.0.0.1/local-protected",
            fields=[
                {"id": "name", "label": "Applicant Name", "type": "text", "kind": "input"},
                {"id": "otp", "label": "Enter OTP", "type": "text", "kind": "input"},
                {"id": "captcha", "label": "CAPTCHA", "type": "text", "kind": "input"},
                {"id": "password", "label": "Password", "type": "password", "kind": "input"},
                {"id": "otr", "label": "One Time Registration Number", "type": "text", "kind": "input"},
            ],
            evidence={
                "read": True,
                "protected": True,
                "final": True,
                "sensitive_inputs": True,
                "page_text": "Enter OTP, CAPTCHA, password, and pay the fee before final submit",
            },
        ),
    )

    assert planned["actions"] == []
    assert planned["plan"]["stop"] == "protected"
    assert planned["plan"]["board_context"]["board"] == "ssc"
    assert classify_action(
        {"action": "type", "target": "OTP"},
        {"label": "OTP", "kind": "input", "type": "text"},
    )[0] is False
    assert classify_action(
        {"action": "type", "target": "Captcha"},
        {"label": "Captcha", "kind": "input", "type": "text"},
    )[0] is False
    assert classify_action(
        {"action": "type", "target": "Password"},
        {"label": "Password", "kind": "input", "type": "password"},
    )[0] is False
    assert classify_action(
        {"action": "click", "target": "Pay now"},
        {"label": "Pay now", "kind": "button", "type": "button"},
    )[0] is False
    assert classify_action(
        {"action": "click", "target": "Final Submit"},
        {"label": "Final Submit", "kind": "button", "type": "submit"},
    )[0] is False


def test_board_planning_does_not_call_the_model(monkeypatch):
    def transport(*_args, **_kwargs):
        raise AssertionError("a model transport was called")

    monkeypatch.delenv("FORMBHARAT_SEMANTIC_PROVIDER", raising=False)
    monkeypatch.setattr("app.gemini_semantic_provider.default_transport", transport)
    planned = _planned(trusted_board_context(vacancy={"registration_board": "rrb"}))

    assert planned["actions"][0]["profile_key"] == "name"
    assert planned["plan"]["board_context"]["board"] == "rrb"
