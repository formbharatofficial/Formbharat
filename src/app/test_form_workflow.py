"""Offline workflow checks. No network, no database, and no live portal."""

from app.form_workflow import (
    WorkflowSession,
    accept_answer,
    fields_from_controls,
    plan_page,
    question_for,
    reading_field,
    walk_pages,
)
from app.gemini_operator import next_action
from app.profile_matcher import match_profile_to_fields


_PROFILE = {
    "name": "Asha Singh",
    "father_name": "Ajit Singh",
    "dob": "1990-01-15",
    "address": "House 12",
}


def _clear():
    return {
        "read": True,
        "protected": False,
        "final": False,
        "sensitive_inputs": False,
        "page_text": "Applicant details",
    }


def test_missing_value_asks_in_hindi_and_english_without_saving_the_profile():
    profile = {"name": "Asha Singh"}
    field = {"id": "father", "label": "पिता का नाम", "type": "text"}
    session = WorkflowSession()

    asked = question_for(field, profile, session=session, url="http://local/page-1")
    html = match_profile_to_fields([field], profile)[0]

    assert asked["ask"] is True
    assert asked["hi"] and asked["en"]
    assert "अनुमान" not in asked["hi"] or "न लगाएँ" in asked["hi"]
    assert html["matched"] is False
    assert profile == {"name": "Asha Singh"}
    assert session.accepted(asked["field_key"]) == ""


def test_session_answer_is_kept_and_not_asked_again():
    field = {"id": "town", "label": "Town", "type": "text"}
    session = WorkflowSession()
    key = session.field_key("http://local/page-1", field)
    first = accept_answer(session, key, "Lucknow", field)
    second = question_for(field, {}, session=session, url="http://local/page-1")

    assert first["accepted"] is True
    assert second is None
    assert session.accepted(key) == "Lucknow"


def test_an_unclear_answer_asks_for_clarification_and_does_not_change_profile():
    profile = {"name": "Asha Singh"}
    field = {"id": "district", "label": "District", "type": "select", "options": [{"label": "Lucknow"}]}
    session = WorkflowSession()
    key = session.field_key("http://local/page-1", field)

    unclear = accept_answer(session, key, "?", field)
    missing = accept_answer(session, key, "Kanpur", field)

    assert unclear["clarify"] is True
    assert unclear["hi"] and unclear["en"]
    assert missing["clarify"] is True
    assert profile == {"name": "Asha Singh"}
    assert session.accepted(key) == ""


def test_protected_secrets_are_not_requested():
    for label in ("Enter OTP", "Password", "Pay now", "CAPTCHA"):
        asked = question_for({"id": "secret", "label": label, "type": "text"}, _PROFILE)
        assert asked["ask"] is False
        assert asked["kind"] == "protected"


def test_ambiguous_person_is_not_guessed_by_either_pipeline():
    field = {"label": "Father/Husband Name", "kind": "input", "type": "text", "id": "rel"}

    def ask(prompt):
        return {"action": "type", "target": "Father/Husband Name", "profile_key": "father_name"}

    live = next_action({"controls": [field]}, _PROFILE, ask=ask)
    html = question_for(field, _PROFILE, url="http://local/page-1")

    assert live["action"] == "stop"
    assert live["question"]["field_key"] == html["field_key"] or live["question"]["en"] == html["en"]
    assert html["profile_key"] == ""
    assert "guess" in html["en"].lower() or "ambiguous" in html["en"].lower()


def test_table_row_captions_map_without_a_model():
    """Row/group-only captions must fill like brief+understand, not ask blank keys."""
    profile = {
        "name": "Asha Rani",
        "email": "synthetic-profile@example.com",
        "mobile": "6000000099",
        "address": "Synthetic Lane",
    }
    controls = [
        {"kind": "input", "type": "text", "label": "", "id": "applicant", "name": "applicant", "row": "Applicant Name"},
        {"kind": "input", "type": "text", "label": "", "id": "email", "name": "email", "row": "Email"},
        {"kind": "input", "type": "text", "label": "", "id": "mobile", "name": "mobile", "row": "Mobile"},
        {"kind": "input", "type": "text", "label": "", "id": "address", "name": "address", "row": "Address"},
        {"kind": "button", "type": "button", "label": "Next"},
    ]
    fields = fields_from_controls(controls)
    assert [item["label"] for item in fields] == [
        "Applicant Name", "Email", "Mobile", "Address",
    ]
    assert reading_field({"row": "Applicant Name", "id": "applicant"})["label"] == "Applicant Name"

    plan = plan_page(
        {
            "url": "http://local/table",
            "fields": fields,
            "controls": controls,
            "evidence": _clear(),
        },
        profile,
        proposer=lambda _prompt: {"available": False},
    )

    keys = {item["profile_key"] for item in plan["fills"]}
    assert keys == {"name", "email", "mobile", "address"}
    assert plan["stop"] != "need_answer"
    assert all(item.get("profile_key") for item in plan["fills"])
    assert not any(
        item.get("ask") and not item.get("profile_key")
        for item in plan.get("questions") or []
    )


def test_generic_two_page_form_reobserves_and_does_not_reuse_the_old_page():
    session = WorkflowSession()
    first = {
        "url": "http://local/page-1",
        "fields": [{"id": "name", "label": "Applicant Name", "type": "text"}],
        "controls": [{"kind": "button", "type": "button", "label": "Next"}],
        "evidence": _clear(),
    }
    second = {
        "url": "http://local/page-2",
        "fields": [{"id": "name", "label": "Father Name", "type": "text"}],
        "controls": [{"kind": "button", "type": "submit", "label": "Submit"}],
        "evidence": _clear(),
    }

    plans = walk_pages([first, second], _PROFILE, session=session)

    assert plans[0]["advance"]["target"] == "Next"
    assert plans[0]["fills"][0]["source"] == "profile"
    assert plans[1]["advance"] is None
    assert plans[1]["fills"][0]["profile_key"] == "father_name"
    assert plans[0]["fills"][0]["field_key"] != plans[1]["fills"][0]["field_key"]
    assert [item["url"] for item in session.pages] == ["http://local/page-1", "http://local/page-2"]


def test_clerk_picks_the_one_option_that_names_the_saved_place():
    session = WorkflowSession()
    page = {
        "url": "http://local/rto",
        "fields": [
            {
                "id": "licenceOffice",
                "label": "District",
                "type": "select",
                "kind": "select",
                "options": [
                    {"label": "Select"},
                    {"label": "RTO Fatehpur"},
                    {"label": "ARTO Bindki"},
                ],
            }
        ],
        "controls": [{"kind": "button", "type": "button", "label": "Next"}],
        "evidence": _clear(),
    }

    plan = plan_page(page, {"district": "Fatehpur"}, session=session)

    assert plan["questions"] == []
    assert plan["fills"][0]["value"] == "RTO Fatehpur"
    assert plan["fills"][0]["profile_key"] == "district"


def test_clerk_does_not_guess_when_two_options_name_the_same_place():
    session = WorkflowSession()
    page = {
        "url": "http://local/rto-two",
        "fields": [
            {
                "id": "licenceOffice",
                "label": "District",
                "type": "select",
                "kind": "select",
                "options": [
                    {"label": "RTO Fatehpur"},
                    {"label": "ARTO Fatehpur"},
                ],
            }
        ],
        "controls": [],
        "evidence": _clear(),
    }

    plan = plan_page(page, {"district": "Fatehpur"}, session=session)

    assert plan["fills"] == []
    assert any(item["kind"] == "choice" for item in plan["questions"])


def test_clerk_fills_state_and_waits_when_the_district_list_is_still_select():
    session = WorkflowSession()
    page = {
        "url": "http://local/place-cascade",
        "fields": [
            {
                "id": "state",
                "label": "State",
                "type": "select",
                "kind": "select",
                "options": [{"label": "Uttar Pradesh"}, {"label": "Bihar"}],
            },
            {
                "id": "district",
                "label": "District",
                "type": "select",
                "kind": "select",
                "options": [{"label": "Select"}],
            },
        ],
        "controls": [{"kind": "button", "type": "button", "label": "Next"}],
        "evidence": _clear(),
    }

    plan = plan_page(
        page,
        {"state": "Uttar Pradesh", "district": "Fatehpur"},
        session=session,
    )

    assert [item["profile_key"] for item in plan["fills"]] == ["state"]
    assert plan["fills"][0]["value"] == "Uttar Pradesh"
    assert plan["questions"] == []
    assert plan["reobserve"] is True
    assert plan["advance"] is None


def test_a_full_application_fills_known_choices_and_does_not_stop_for_blanks():
    session = WorkflowSession()
    page = {
        "url": "http://local/full-application",
        "fields": [
            {"id": "applicant", "label": "Applicant Name", "type": "text", "kind": "input"},
            {
                "id": "gender",
                "label": "Gender",
                "type": "select",
                "kind": "select",
                "options": [{"label": "Select"}, {"label": "Male"}, {"label": "Female"}],
            },
            {"id": "email", "label": "Email Address", "type": "email", "kind": "input"},
            {
                "id": "eduQual",
                "label": "Educational Qualification",
                "type": "select",
                "kind": "select",
                "options": [
                    {"label": "Select"},
                    {"label": "Intermediate (12th)"},
                    {"label": "Graduate"},
                ],
            },
            {
                "id": "licenceFromRTO",
                "label": "RTO Office",
                "type": "select",
                "kind": "select",
                "options": [
                    {"label": "Select"},
                    {"label": "RTO Fatehpur"},
                    {"label": "ARTO Bindki"},
                ],
            },
            {
                "id": "bloodGroup",
                "label": "Blood Group",
                "type": "select",
                "kind": "select",
                "options": [{"label": "A+"}, {"label": "B+"}],
            },
        ],
        "controls": [{"kind": "button", "type": "button", "label": "Next"}],
        "evidence": _clear(),
    }
    profile = {
        "name": "Asha Singh",
        "gender": "Male",
        "email": "asha@example.com",
        "other_qualification": "12th",
        "district": "Fatehpur",
    }

    plan = plan_page(page, profile, session=session)
    filled = {item["profile_key"]: item["value"] for item in plan["fills"]}

    assert filled["name"] == "Asha Singh"
    assert filled["gender"] == "Male"
    assert filled["email"] == "asha@example.com"
    assert filled["other_qualification"] == "Intermediate (12th)"
    assert filled["district"] == "RTO Fatehpur"
    assert "blood" not in " ".join(filled)
    assert plan["questions"] == []
    assert plan["reobserve"] is True
    for field in page["fields"]:
        if field["id"] == "eduQual":
            field["value"] = "Intermediate (12th)"
        elif field["id"] == "licenceFromRTO":
            field["value"] = "RTO Fatehpur"
        elif field["id"] == "gender":
            field["value"] = "Male"
        elif field["id"] == "applicant":
            field["value"] = "Asha Singh"
        elif field["id"] == "email":
            field["value"] = "asha@example.com"
    again = plan_page(page, profile, session=WorkflowSession())
    assert again["questions"] == []
    assert again["advance"]["target"] == "Next"


def test_two_rto_offices_are_left_blank():
    session = WorkflowSession()
    page = {
        "url": "http://local/two-rto",
        "fields": [
            {"id": "applicant", "label": "Applicant Name", "type": "text"},
            {
                "id": "licenceFromRTO",
                "label": "RTO Office",
                "type": "select",
                "kind": "select",
                "options": [{"label": "RTO Fatehpur"}, {"label": "ARTO Fatehpur"}],
            },
        ],
        "controls": [{"kind": "button", "type": "button", "label": "Next"}],
        "evidence": _clear(),
    }

    plan = plan_page(page, {"name": "Asha Singh", "district": "Fatehpur"}, session=session)

    assert [item["profile_key"] for item in plan["fills"]] == ["name"]
    assert plan["questions"] == []
    assert plan["advance"]["target"] == "Next"


def test_the_same_birth_date_in_two_writings_is_not_a_new_question():
    session = WorkflowSession()
    page = {
        "url": "http://local/dob",
        "fields": [
            {
                "id": "dob",
                "label": "Date of Birth",
                "type": "text",
                "kind": "input",
                "value": "15-01-1990",
            }
        ],
        "controls": [{"kind": "button", "type": "button", "label": "Next"}],
        "evidence": _clear(),
    }

    plan = plan_page(page, {"dob": "1990-01-15"}, session=session)

    assert plan["questions"] == []
    assert plan["fills"] == []


def test_dynamic_dropdown_asks_when_choices_are_missing_and_then_stops_safely():
    session = WorkflowSession()
    waiting = {
        "url": "http://local/address",
        "fields": [
            {"id": "state", "label": "State", "type": "select", "options": [{"label": "Uttar Pradesh"}]},
            {"id": "district", "label": "District", "type": "select", "options": []},
        ],
        "controls": [{"kind": "button", "type": "button", "label": "Continue"}],
        "evidence": _clear(),
    }
    refreshed = {
        "url": "http://local/address",
        "fields": [
            {"id": "state", "label": "State", "type": "select", "options": [{"label": "Uttar Pradesh"}]},
            {"id": "district", "label": "District", "type": "select", "options": [{"label": "Lucknow"}]},
        ],
        "controls": [{"kind": "button", "type": "button", "label": "Continue"}],
        "evidence": _clear(),
    }

    first = plan_page(waiting, {"name": "Asha"}, session=session)
    second = plan_page(refreshed, {"name": "Asha"}, session=session)
    third = plan_page(refreshed, {"name": "Asha"}, session=session)

    assert first["advance"] is None
    assert any(item["kind"] == "dynamic" for item in first["questions"])
    assert first["reobserve"] is True
    assert any(item["kind"] == "choice" for item in second["questions"])
    assert third["stop"] == "bounded_retry"
    assert third["advance"] is None


def test_a_state_fill_reobserves_even_when_block_still_asks():
    session = WorkflowSession()
    page = {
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
    }
    profile = {"name": "Asha", "state": "Uttar Pradesh", "district": "Lucknow"}

    first = plan_page(page, profile, session=session)

    assert any(item.get("profile_key") == "state" for item in first["fills"])
    assert first["reobserve"] is True
    assert first["advance"] is None
    assert first["stop"] == "need_answer"
    assert any("Block" in str(item.get("en") or "") for item in first["questions"])


def test_final_submit_and_unreadable_page_do_not_advance():
    session = WorkflowSession()
    final_page = plan_page(
        {
            "url": "http://local/end",
            "fields": [{"id": "name", "label": "Applicant Name", "type": "text"}],
            "controls": [{"kind": "button", "type": "submit", "label": "Submit"}],
            "evidence": _clear(),
        },
        _PROFILE,
        session=session,
    )
    unreadable = plan_page(
        {
            "url": "http://local/blank",
            "fields": [],
            "controls": [{"kind": "button", "type": "button", "label": "Next"}],
            "evidence": {"read": False},
        },
        _PROFILE,
        session=WorkflowSession(),
    )

    assert final_page["advance"] is None
    assert final_page["fills"][0]["profile_key"] == "name"
    assert unreadable["stop"] == "unreadable"
    assert unreadable["advance"] is None


def test_ai_understanding_hint_drives_unmapped_email_fill():
    """Validated Gemini field_semantics must reach plan_page via model_hint.

    Label intentionally avoids the deterministic email reader so only the AI
    hint can map the box.
    """
    session = WorkflowSession()
    session.last_ai_understanding = {
        "ok": True,
        "understanding": {
            "validated": True,
            "page_purpose": "registration",
            "field_semantics": [
                {
                    "ref": "alt_channel",
                    "profile_key": "email",
                    "person": "applicant",
                    "confidence": "high",
                    "ask_user": False,
                    "reason": "alternate channel is email",
                }
            ],
            "required_info": [],
            "handoff": False,
            "handoff_reason": "",
        },
    }
    profile = dict(_PROFILE)
    profile["email"] = "asha@example.com"
    without_ai = plan_page(
        {
            "url": "http://local/register",
            "fields": [
                {
                    "id": "alt_channel",
                    "name": "alt_channel",
                    "label": "Alternate Channel",
                    "type": "text",
                }
            ],
            "controls": [],
            "evidence": _clear(),
        },
        profile,
        session=WorkflowSession(),
    )
    assert not any(item.get("profile_key") == "email" for item in without_ai.get("fills") or [])
    plan = plan_page(
        {
            "url": "http://local/register",
            "fields": [
                {
                    "id": "alt_channel",
                    "name": "alt_channel",
                    "label": "Alternate Channel",
                    "type": "text",
                }
            ],
            "controls": [],
            "evidence": _clear(),
        },
        profile,
        session=session,
    )
    assert any(
        item.get("profile_key") == "email" and item.get("value") == "asha@example.com"
        for item in plan.get("fills") or []
    )


def test_low_confidence_ai_hint_does_not_invent_fill():
    session = WorkflowSession()
    session.last_ai_understanding = {
        "ok": True,
        "understanding": {
            "validated": True,
            "field_semantics": [
                {
                    "ref": "mystery",
                    "profile_key": "email",
                    "confidence": "low",
                    "ask_user": True,
                }
            ],
        },
    }
    plan = plan_page(
        {
            "url": "http://local/mystery",
            "fields": [{"id": "mystery", "label": "Mystery Box", "type": "text"}],
            "controls": [],
            "evidence": _clear(),
        },
        {"email": "asha@example.com"},
        session=session,
    )
    assert not any(item.get("profile_key") == "email" for item in plan.get("fills") or [])
