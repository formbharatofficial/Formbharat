"""Mocked semantic proposals. No network and no browser."""

import json

from app.form_workflow import WorkflowSession, accept_answer, plan_page
from app.generic_executor import step
from app.semantic_proposal import build_prompt, consider_unmapped


_PROFILE = {
    "name": "Asha Singh",
    "father_name": "Ajit Singh",
    "mother_name": "Meera Singh",
    "state": "Uttar Pradesh",
}


def _page(fields):
    return {
        "url": "http://local/hybrid",
        "fields": fields,
        "controls": [{"kind": "button", "type": "button", "label": "Next"}],
        "evidence": {
            "read": True,
            "protected": False,
            "final": False,
            "sensitive_inputs": False,
            "page_text": "Service desk",
        },
    }


def _reply(key, confidence="high", clarify=False, meaning="applicant"):
    return {
        "text": json.dumps({
            "semantic_meaning": meaning,
            "proposed_profile_key": key,
            "confidence": confidence,
            "explanation": "mock reading",
            "clarification_required": clarify,
        }),
        "usageMetadata": {
            "promptTokenCount": 12,
            "candidatesTokenCount": 8,
            "thoughtsTokenCount": 3,
        },
    }


def test_known_field_does_not_ask_the_model_and_unknown_field_reaches_the_hook():
    calls = []

    def ask(prompt):
        calls.append(prompt)
        return _reply("name")

    plan = plan_page(
        _page([
            {"id": "applicant", "label": "Applicant Name", "type": "text"},
            {"id": "enrollee", "label": "Enrollee", "type": "text"},
        ]),
        _PROFILE,
        session=WorkflowSession(),
        proposer=ask,
    )

    assert len(calls) == 1
    assert "Enrollee" in calls[0]
    assert "Asha Singh" not in calls[0]
    assert "name" in calls[0]
    assert [item["profile_key"] for item in plan["fills"]] == ["name", "name"]
    assert plan["proposals"][0]["model_called"] is True
    assert plan["proposals"][0]["usage"]["thinking_tokens"] == 3
    assert plan["questions"] == []


def test_generic_step_reaches_the_hook_and_does_not_call_a_model():
    planned = step(
        _page([
            {"id": "applicant", "label": "Applicant Name", "type": "text"},
            {"id": "enrollee", "label": "Enrollee", "type": "text"},
        ]),
        _PROFILE,
        session=WorkflowSession(),
    )

    proposal = planned["plan"]["proposals"][0]
    assert proposal["status"] == "not_called"
    assert proposal["model_called"] is False
    assert [item["profile_key"] for item in planned["plan"]["fills"]] == ["name"]
    assert planned["plan"]["questions"][0]["en"].startswith('What should be entered in "Enrollee"')
    assert {item["action"] for item in planned["actions"]} == {"type"}


def test_relative_confusion_and_ambiguous_household_do_not_fill():
    def ask(prompt):
        if "Enrollee" in prompt:
            return _reply("father_name", meaning="father")
        return _reply("name", meaning="the father in the household")

    plan = plan_page(
        _page([
            {"id": "enrollee", "label": "Enrollee", "type": "text"},
            {"id": "adult", "label": "Named adult", "legend": "Origin household", "type": "text"},
        ]),
        _PROFILE,
        session=WorkflowSession(),
        proposer=ask,
    )

    assert plan["fills"] == []
    assert {item["validated"] for item in plan["proposals"]} == {"reject"}
    assert len(plan["questions"]) == 2


def test_clear_legal_names_are_accepted_and_alternate_names_need_confirmation():
    cases = (
        ("Candidate Name", "name", "accepted", "accept", "name"),
        ("Candidate Name (As per Matriculation Certificate)", "name", "accepted", "accept", "name"),
        ("Preferred Calling Name", "name", "needs_user", "ask", ""),
        ("Preferred Name", "name", "needs_user", "ask", ""),
        ("Display Name", "name", "needs_user", "ask", ""),
        ("Calling Name", "name", "needs_user", "ask", ""),
        ("Nickname", "name", "needs_user", "ask", ""),
        ("Alias", "name", "needs_user", "ask", ""),
        ("Father's Name", "father_name", "accepted", "accept", "father_name"),
        ("Mother's Name", "mother_name", "accepted", "accept", "mother_name"),
    )

    for label, proposed, status, validated, key in cases:
        record = consider_unmapped(
            {"id": label, "label": label, "type": "text"},
            ask=lambda prompt, proposed=proposed: _reply(proposed, meaning="high confidence guess"),
        )
        assert record["status"] == status
        assert record["validated"] == validated
        assert record["profile_key"] == key
        assert record["model_called"] is True
        if status == "needs_user":
            assert record["reading"] is None
            assert record["reason"] == "an alternate name needs confirmation"

    swapped = consider_unmapped(
        {"id": "father", "label": "Father's Name", "type": "text"},
        ask=lambda prompt: _reply("name", meaning="applicant"),
    )
    mother_as_father = consider_unmapped(
        {"id": "mother", "label": "Mother's Name", "type": "text"},
        ask=lambda prompt: _reply("father_name", meaning="father"),
    )
    assert swapped["status"] == "rejected"
    assert swapped["validated"] == "reject"
    assert swapped["reading"] is None
    assert mother_as_father["status"] == "rejected"
    assert mother_as_father["validated"] == "reject"
    assert mother_as_father["reading"] is None


def test_zip_contact_and_consent_follow_confirmation():
    profile = {
        "name": "Asha Kumari",
        "email": "asha.kumari@example.com",
        "mobile": "9000000001",
        "address": "123 Test Street",
        "state": "California",
        "district": "Beverly Hills",
        "pincode": "90210",
        "contact_preference": "Email",
    }
    radios = {
        "id": "contact",
        "label": "Contact me by",
        "type": "radio",
        "kind": "radio",
        "name": "contact",
        "legend": "Contact me by",
        "options": [{"label": "Email"}, {"label": "Phone"}],
    }
    consent = {
        "id": "terms",
        "label": "I agree that this is a practice form and nothing is sent.",
        "type": "checkbox",
    }
    page = _page([
        {"id": "street", "label": "Street address", "type": "text"},
        {"id": "zip", "label": "ZIP code", "type": "text"},
        radios,
        consent,
    ])
    plan = plan_page(page, profile, session=WorkflowSession())
    filled = {item["target"]: item for item in plan["fills"]}

    assert filled["Street address"]["value"] == "123 Test Street"
    assert filled["ZIP code"]["profile_key"] == "pincode"
    assert filled["ZIP code"]["value"] == "90210"
    assert filled["Contact me by"]["value"] == "Email"
    assert "terms" not in filled
    assert any("Confirm before checking" in item["en"] for item in plan["questions"])

    phone_profile = dict(profile, contact_preference="Phone")
    phone_plan = plan_page(page, phone_profile, session=WorkflowSession())
    phone_filled = {item["target"]: item["value"] for item in phone_plan["fills"]}
    assert phone_filled["Contact me by"] == "Phone"
    assert phone_filled["ZIP code"] == "90210"

    withheld = plan_page(page, {"address": "123 Test Street"}, session=WorkflowSession())
    withheld_targets = {item["target"] for item in withheld["fills"]}
    assert "ZIP code" not in withheld_targets
    assert "Contact me by" not in withheld_targets
    assert any("ZIP code" in item["en"] for item in withheld["questions"])
    assert any("Contact me by" in item["en"] for item in withheld["questions"])

    confirmed = WorkflowSession()
    field_key = confirmed.field_key("http://local/hybrid", consent)
    assert accept_answer(confirmed, field_key, consent["label"], consent)["accepted"] is True
    agreed = plan_page(page, profile, session=confirmed)
    assert any(
        item["target"] == consent["label"] and item["source"] == "session"
        for item in agreed["fills"]
    )


def test_gemini_cannot_turn_consent_or_a_street_into_permission():
    consent = consider_unmapped(
        {
            "id": "terms",
            "label": "I agree that this is a practice form and nothing is sent.",
            "type": "checkbox",
        },
        ask=lambda prompt: _reply("name", meaning="the applicant agrees"),
    )
    assert consent["status"] == "needs_user"
    assert consent["validated"] == "ask"
    assert consent["reading"] is None
    assert consent["reason"] == "consent needs confirmation"


def test_a_postal_code_is_not_filled_from_the_street_address():
    labels = ("ZIP code", "Postal code", "PIN code")
    for label in labels:
        record = consider_unmapped(
            {"id": label, "label": label, "type": "text"},
            ask=lambda prompt: _reply("address", meaning="postal code"),
        )
        assert record["status"] == "needs_user"
        assert record["validated"] == "ask"
        assert record["reading"] is None
        assert record["reason"] == "a postal code needs its own confirmed value"

    street = consider_unmapped(
        {"id": "street", "label": "Street address", "type": "text"},
        ask=lambda prompt: _reply("address", meaning="street"),
    )
    assert street["status"] == "accepted"
    assert street["profile_key"] == "address"


def test_a_choose_placeholder_does_not_block_the_saved_state():
    waiting = plan_page(
        _page([{
            "id": "state",
            "label": "State",
            "kind": "select",
            "type": "select",
            "value": "Choose a state",
            "options": ["Choose a state", "California", "Texas"],
        }]),
        {"name": "Asha Kumari", "state": "California"},
        session=WorkflowSession(),
    )
    assert [item["value"] for item in waiting["fills"]] == ["California"]
    assert waiting["questions"] == []

    occupied = plan_page(
        _page([{
            "id": "state",
            "label": "State",
            "kind": "select",
            "type": "select",
            "value": "Texas",
            "options": ["Choose a state", "California", "Texas"],
        }]),
        {"name": "Asha Kumari", "state": "California"},
        session=WorkflowSession(),
    )
    assert occupied["fills"] == []
    assert "different value" in occupied["questions"][0]["en"]


def test_alternate_name_is_not_filled_when_the_model_is_confident():
    def ask(prompt):
        if "Preferred Calling Name" in prompt:
            return _reply("name", meaning="preferred_name")
        if "Display Name" in prompt:
            return _reply("name", meaning="display name")
        return _reply("name")

    plan = plan_page(
        _page([
            {"id": "candidate", "label": "Candidate Name", "type": "text"},
            {"id": "certificate", "label": "Candidate Name (As per Matriculation Certificate)", "type": "text"},
            {"id": "preferred", "label": "Preferred Calling Name", "type": "text"},
            {"id": "display", "label": "Display Name", "type": "text"},
            {"id": "father", "label": "Father's Name", "type": "text"},
            {"id": "mother", "label": "Mother's Name", "type": "text"},
        ]),
        _PROFILE,
        session=WorkflowSession(),
        proposer=ask,
    )

    assert [item["profile_key"] for item in plan["fills"]] == ["name", "name", "father_name", "mother_name"]
    assert [item["target"] for item in plan["fills"]] == [
        "Candidate Name",
        "Candidate Name (As per Matriculation Certificate)",
        "Father's Name",
        "Mother's Name",
    ]
    assert [item["value"] for item in plan["fills"]] == [
        "Asha Singh", "Asha Singh", "Ajit Singh", "Meera Singh",
    ]
    assert [item["status"] for item in plan["proposals"]] == ["needs_user", "needs_user"]
    assert {item["validated"] for item in plan["proposals"]} == {"ask"}
    assert all(item["reading"] is None for item in plan["proposals"])
    assert len(plan["questions"]) == 2


def test_low_confidence_and_clarification_ask_the_user():
    def ask(prompt):
        if "Home region" in prompt:
            return _reply("state", confidence="low")
        return _reply("address", clarify=True, meaning="postal destination")

    plan = plan_page(
        _page([
            {"id": "letters", "label": "Where letters should arrive", "type": "text"},
            {"id": "region", "label": "Home region", "type": "text"},
        ]),
        _PROFILE,
        session=WorkflowSession(),
        proposer=ask,
    )

    assert plan["fills"] == []
    assert all(item["validated"] == "ask" for item in plan["proposals"])
    assert len(plan["questions"]) == 2


def test_malformed_unavailable_and_timeout_ask_and_do_not_fill():
    malformed = consider_unmapped({"id": "one", "label": "Enrollee"}, ask=lambda prompt: "not json")
    unavailable = consider_unmapped(
        {"id": "two", "label": "Enrollee"},
        ask=lambda prompt: (_ for _ in ()).throw(OSError("down")),
    )
    timed_out = consider_unmapped(
        {"id": "three", "label": "Enrollee"},
        ask=lambda prompt: (_ for _ in ()).throw(TimeoutError("slow")),
    )

    assert malformed["status"] == "malformed"
    assert unavailable["status"] == "unavailable"
    assert timed_out["status"] == "timeout"
    assert {item["validated"] for item in (malformed, unavailable, timed_out)} == {"ask"}
    assert all(item["reading"] is None for item in (malformed, unavailable, timed_out))


def test_protected_field_is_not_sent_to_the_model():
    def ask(prompt):
        raise AssertionError("protected field reached the model")

    plan = plan_page(
        _page([
            {"id": "secret", "label": "Enter OTP", "type": "text"},
            {"id": "pay", "label": "Pay now", "type": "text"},
        ]),
        _PROFILE,
        session=WorkflowSession(),
        proposer=ask,
    )

    assert plan["proposals"] == []
    assert plan["fills"] == []
    assert plan["stop"] == "protected"


def test_browser_control_in_a_proposal_is_rejected():
    def ask(prompt):
        return {"text": '{"action":"click","target":"Submit","proposed_profile_key":"name","confidence":"high","clarification_required":false}'}

    plan = plan_page(
        _page([{"id": "enrollee", "label": "Enrollee", "type": "text"}]),
        _PROFILE,
        session=WorkflowSession(),
        proposer=ask,
    )

    assert plan["fills"] == []
    assert plan["proposals"][0]["validated"] == "reject"
    assert plan["questions"][0]["ask"] is True
    assert "click" not in {item.get("action") for item in plan.get("actions") or []}


def test_prompt_lists_keys_and_not_profile_values():
    prompt = build_prompt({"id": "enrollee", "label": "Enrollee", "legend": "Person seeking help"})

    assert "father_name" in prompt
    assert "Asha Singh" not in prompt
    assert "Ajit Singh" not in prompt
    assert "click" in prompt


def test_a_joining_date_is_not_accepted_as_the_date_of_birth():
    joining = consider_unmapped(
        {"id": "doj", "label": "Date of Joining", "placeholder": "dd/mm/yyyy", "type": "text"},
        ask=lambda prompt: _reply("dob", meaning="date of birth"),
    )
    birth = consider_unmapped(
        {"id": "dob", "label": "Date of Birth", "placeholder": "YYYY-MM-DD", "type": "text"},
        ask=lambda prompt: _reply("dob", meaning="date of birth"),
    )

    assert joining["validated"] == "ask"
    assert joining["profile_key"] == ""
    assert joining["reason"] == "another date needs its own confirmed value"
    assert birth["validated"] == "accept"
    assert birth["profile_key"] == "dob"


def test_prompt_does_not_send_page_text_or_identity_numbers():
    prompt = build_prompt(
        {"id": "enrollee", "label": "Enrollee"},
        page_context={
            "page_text": "Asha Singh 9876543210 ABCDE1234F 1234 5678 9012 1998-04-12",
        },
    )

    assert "Enrollee" in prompt
    assert "Asha Singh" not in prompt
    assert "9876543210" not in prompt
    assert "ABCDE1234F" not in prompt
    assert "1234 5678 9012" not in prompt
