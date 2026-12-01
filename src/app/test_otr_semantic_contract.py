"""Registration proposals stay semantic. No saved number and no network."""

import json

from app.form_workflow import plan_page, trusted_board_context
from app.generic_executor import step
from app.semantic_proposal import consider_unmapped


def _usage(text):
    return {
        "text": text if isinstance(text, str) else json.dumps(text),
        "usageMetadata": {
            "promptTokenCount": 10,
            "candidatesTokenCount": 8,
            "thoughtsTokenCount": 1,
        },
    }


def _registration(label, purpose="existing_number", confidence="high", evidence=None, extra=None):
    body = {
        "proposed_concept": "registration_number",
        "page_purpose": purpose,
        "confidence": confidence,
        "evidence": label if evidence is None else evidence,
        "ask_reason": "",
        "clarification_required": False,
    }
    if extra:
        body.update(extra)
    return body


def _page(label, page_text, board):
    return plan_page(
        {
            "url": "http://127.0.0.1/local-registration",
            "fields": [
                {"id": "name", "label": "Applicant Name", "type": "text"},
                {"id": "reg", "label": label, "type": "text"},
            ],
            "controls": [{"kind": "button", "type": "button", "label": "Next"}],
            "evidence": {
                "read": True,
                "protected": False,
                "final": False,
                "sensitive_inputs": False,
                "page_text": page_text,
            },
        },
        {"name": "Asha Singh"},
        proposer=lambda prompt: _usage(_registration(label)),
        board_context=board,
    )


def _block_records(monkeypatch):
    monkeypatch.setattr(
        "app.board_registration.list_records",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(AssertionError("records were read")),
    )


def test_high_confidence_ssc_and_rrb_interpretations_do_not_fill(monkeypatch):
    _block_records(monkeypatch)
    ssc = consider_unmapped(
        {"id": "otr", "label": "One Time Registration Number"},
        ask=lambda prompt: _usage(_registration("One Time Registration Number")),
        page_context={"page_text": "Enter the number you already have"},
        board_context=trusted_board_context(vacancy={"registration_board": "ssc"}),
    )
    rrb = _page(
        "Candidate Account Number",
        "Enter the number you already have",
        trusted_board_context(vacancy={"registration_board": "rrb"}),
    )

    assert ssc["validated"] == "accept"
    assert ssc["decision"]["concept"] == "registration_number"
    assert ssc["decision"]["page_purpose"] == "existing_number"
    assert ssc["decision"]["fill"] is False
    assert ssc["reading"] is None
    assert ssc["profile_key"] == ""
    assert ssc["trusted_board"] == "ssc"
    assert rrb["board_context"]["board"] == "rrb"
    assert rrb["proposals"][0]["decision"]["fill"] is False
    assert rrb["fills"][0]["profile_key"] == "name"
    assert all(item.get("profile_key") != "registration_number" for item in rrb["fills"])
    asked = []

    def remember(prompt):
        asked.append(prompt)
        return _usage(_registration("One Time Registration Number", purpose="login"))

    reachable = plan_page(
        {
            "url": "http://127.0.0.1/local-otr",
            "fields": [{"id": "otr", "label": "One Time Registration Number", "type": "text"}],
            "controls": [],
            "evidence": {
                "read": True, "protected": False, "final": False,
                "sensitive_inputs": False,
                "page_text": "Login. One Time Registration Number",
            },
        },
        {"name": "Asha Singh"},
        proposer=remember,
        board_context=trusted_board_context(vacancy={"registration_board": "ssc"}),
    )
    assert asked
    assert reachable["proposals"][0]["validated"] == "accept"
    assert reachable["fills"] == []
    assert reachable["stop"] == "need_answer"
    assert "SSCUSER1001" not in json.dumps(reachable)


def test_model_cannot_select_or_override_the_trusted_board(monkeypatch):
    from app.board_registration import clear_extra_boards, register_board_definition

    _block_records(monkeypatch)
    try:
        register_board_definition({
            "board": "ibps",
            "record_type": "ibps_registration",
            "account_name_hi": "पंजीकरण",
            "account_name_en": "Registration",
            "board_name_hi": "आईबीपीएस",
            "board_name_en": "IBPS",
        })
        future = trusted_board_context(vacancy={"registration_board": "ibps"})
        selected = consider_unmapped(
            {"id": "reg", "label": "Registration No."},
            ask=lambda prompt: _usage(_registration("Registration No.", extra={"board": "ssc"})),
            page_context={"page_text": "Enter the number you already have"},
            board_context=future,
        )
    finally:
        clear_extra_boards()
    override = consider_unmapped(
        {"id": "reg", "label": "Candidate Registration ID"},
        ask=lambda prompt: _usage(_registration(
            "Candidate Registration ID",
            extra={"registration_board": "ssc"},
        )),
        page_context={"page_text": "Enter the number you already have"},
        board_context=trusted_board_context(vacancy={"registration_board": "rrb"}),
    )

    assert future["board"] == "ibps"
    assert selected["validated"] == "reject"
    assert selected["trusted_board"] == "ibps"
    assert selected["decision"] is None
    assert "ssc" not in selected["trusted_board"]
    assert override["validated"] == "reject"
    assert override["trusted_board"] == "rrb"
    assert override["reading"] is None


def test_weak_evidence_and_page_purpose_do_not_become_a_fill(monkeypatch):
    _block_records(monkeypatch)
    board = trusted_board_context(vacancy={"registration_board": "ssc"})
    field = {"id": "reg", "label": "पंजीकरण संख्या"}
    page = {"page_text": "Enter the number you already have"}

    low = consider_unmapped(
        field,
        ask=lambda prompt: _usage(_registration("पंजीकरण संख्या", confidence="low")),
        page_context=page,
        board_context=board,
    )
    missing = consider_unmapped(
        field,
        ask=lambda prompt: _usage(_registration("पंजीकरण संख्या", evidence="")),
        page_context=page,
        board_context=board,
    )
    unrelated = consider_unmapped(
        field,
        ask=lambda prompt: _usage(_registration("पंजीकरण संख्या", evidence="passport number")),
        page_context=page,
        board_context=board,
    )
    conflict = consider_unmapped(
        {"id": "reg", "label": "Registration No."},
        ask=lambda prompt: _usage(_registration("Registration No.")),
        page_context={"page_text": "Create a new registration"},
        board_context=board,
    )
    new_page = consider_unmapped(
        {"id": "reg", "label": "Registration No."},
        ask=lambda prompt: _usage(_registration("Registration No.", purpose="new_registration")),
        page_context={"page_text": "Register now"},
        board_context=board,
    )
    login = consider_unmapped(
        {"id": "user", "label": "Username"},
        ask=lambda prompt: _usage(_registration("Username", purpose="login")),
        page_context={"page_text": "Login"},
        board_context=board,
    )
    unknown = consider_unmapped(
        field,
        ask=lambda prompt: _usage(_registration("पंजीकरण संख्या", purpose="unknown")),
        page_context=page,
        board_context=board,
    )

    assert low["validated"] == "ask"
    assert missing["validated"] == "reject"
    assert unrelated["validated"] == "reject"
    assert conflict["validated"] == "reject"
    assert new_page["validated"] == "reject"
    assert login["validated"] == "reject"
    assert unknown["validated"] == "ask"
    assert all(item["reading"] is None for item in (
        low, missing, unrelated, conflict, new_page, login, unknown
    ))
    assert all(item["decision"] is None for item in (
        low, missing, unrelated, conflict, new_page, login, unknown
    ))


def test_language_variants_are_interpreted_without_a_number(monkeypatch):
    _block_records(monkeypatch)
    labels = [
        "Candidate Registration ID",
        "Registration No.",
        "पंजीकरण संख्या",
        "अभ्यर्थी पंजीकरण नंबर",
        "उम्मीदवार आईडी",
    ]
    for label in labels:
        record = consider_unmapped(
            {"id": "reg", "label": label},
            ask=lambda prompt, label=label: _usage(_registration(label)),
            page_context={"page_text": "Enter the number you already have"},
            board_context=trusted_board_context(vacancy={"registration_board": "ssc"}),
        )
        assert record["decision"]["evidence"] == label
        assert record["decision"]["fill"] is False
        assert record["reading"] is None


def test_malformed_secret_and_protected_outputs_are_not_usable(monkeypatch):
    _block_records(monkeypatch)
    malformed = consider_unmapped(
        {"id": "reg", "label": "Registration No."},
        ask=lambda prompt: "not json",
    )
    secret = consider_unmapped(
        {"id": "reg", "label": "Registration No."},
        ask=lambda prompt: _usage(_registration(
            "Registration No.",
            extra={"registration_number": "99881234", "password": "hidden-secret"},
        )),
        page_context={"page_text": "Enter the number you already have"},
        board_context=trusted_board_context(vacancy={"registration_board": "ssc"}),
    )
    protected = []
    for label in ("Enter OTP", "CAPTCHA", "Password", "Pay now"):
        protected.append(consider_unmapped(
            {"id": "secret", "label": label},
            ask=lambda prompt: _usage(_registration(label)),
            page_context={"page_text": label},
            board_context=trusted_board_context(vacancy={"registration_board": "ssc"}),
        ))

    assert malformed["status"] == "malformed"
    assert malformed["validated"] == "ask"
    assert secret["validated"] == "reject"
    dumped = json.dumps(secret)
    assert "99881234" not in dumped
    assert "hidden-secret" not in dumped
    assert {item["validated"] for item in protected} == {"reject"}


def test_profile_proposals_still_fill_and_a_disabled_provider_stays_local(monkeypatch):
    def transport(*_args, **_kwargs):
        raise AssertionError("a model transport was called")

    def ask(prompt):
        return _usage({
            "semantic_meaning": "applicant",
            "proposed_profile_key": "name",
            "confidence": "high",
            "explanation": "mock reading",
            "clarification_required": False,
        })

    plan = plan_page(
        {
            "url": "http://127.0.0.1/local-person",
            "fields": [{"id": "enrollee", "label": "Enrollee", "type": "text"}],
            "controls": [{"kind": "button", "type": "button", "label": "Next"}],
            "evidence": {
                "read": True, "protected": False, "final": False,
                "sensitive_inputs": False, "page_text": "Service desk",
            },
        },
        {"name": "Asha Singh"},
        proposer=ask,
    )
    monkeypatch.delenv("FORMBHARAT_SEMANTIC_PROVIDER", raising=False)
    monkeypatch.setattr("app.gemini_semantic_provider.default_transport", transport)
    disabled = step({
        "url": "http://127.0.0.1/local-person",
        "fields": [{"id": "enrollee", "label": "Enrollee", "type": "text"}],
        "controls": [],
        "evidence": {
            "read": True, "protected": False, "final": False,
            "sensitive_inputs": False, "page_text": "Service desk",
        },
    }, {"name": "Asha Singh"})

    assert plan["fills"][0]["profile_key"] == "name"
    assert plan["fills"][0]["value"] == "Asha Singh"
    assert disabled["plan"]["proposals"][0]["status"] == "not_called"
    assert disabled["plan"]["proposals"][0]["model_called"] is False
