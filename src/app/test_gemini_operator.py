from app.gemini_operator import next_action


def test_an_open_dialog_is_closed_without_asking_the_model():
    def ask(prompt):
        raise AssertionError(prompt)

    action = next_action(
        {"dialog": True, "text": "Contactless Licence Services ISSUE OF LEARNERS LICENCE", "controls": []},
        {"name": "Asha"},
        {"state": "Uttar Pradesh"},
        ask=ask,
    )

    assert action == {"action": "close"}


def test_otp_or_captcha_stops_before_the_model():
    def ask(prompt):
        raise AssertionError(prompt)

    action = next_action({"otp": True, "controls": [{"label": "Submit"}]}, ask=ask)

    assert action["action"] == "stop"
    assert action["reason"] == "otp_or_captcha"


def test_payment_login_and_invented_values_are_refused():
    def ask(prompt):
        return {"action": "click", "target": "Pay now"}

    assert next_action(
        {"controls": [{"label": "Pay now"}]},
        ask=ask,
    )["action"] == "stop"

    def login(prompt):
        return {"action": "click", "target": "Login"}

    assert next_action({"controls": [{"label": "Login", "kind": "a", "href": "/login"}]}, ask=login)["action"] == "stop"

    def invent(prompt):
        return {"action": "type", "target": "Name", "profile_key": "name", "value": "Someone Else"}

    refused = next_action({"controls": [{"label": "Name"}]}, {"email": "a@b.c"}, ask=invent)
    assert refused["action"] == "stop"


def test_a_saved_name_key_can_be_typed():
    def ask(prompt):
        assert "Asha" not in prompt
        assert "9876543210" not in prompt
        assert "1234 5678 9012" not in prompt
        return {"action": "type", "target": "Name of the Applicant", "profile_key": "name"}

    action = next_action(
        {"text": "Applicant 1234 5678 9012", "controls": [
            {"label": "Name of the Applicant", "kind": "input", "type": "text", "value": "9876543210"},
        ]},
        {"name": "Asha Singh"},
        ask=ask,
    )

    assert action == {
        "action": "type",
        "target": "Name of the Applicant",
        "profile_key": "name",
    }


def test_contactless_service_buttons_are_not_clicked():
    def ask(prompt):
        return {"action": "click", "target": "ISSUE OF LEARNERS LICENCE"}

    action = next_action(
        {"controls": [{"label": "ISSUE OF LEARNERS LICENCE", "kind": "a", "href": "/issue"}], "text": "services"},
        ask=ask,
    )

    assert action["action"] == "stop"
    assert action["reason"] == "wrong_service"
