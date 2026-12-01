"""Resolver tests use a temporary database and fake decisions. No network."""

import json
import sqlite3

from app.board_registration import CONSENT_VERSION, _CONSENT_TEXT, clear_extra_boards, register_board_definition
from app.document_encryption import protect_text
from app.form_workflow import trusted_board_context
from app.generic_executor import step
from app.registration_resolver import resolve_registration


def _prepare(monkeypatch, tmp_path):
    database = tmp_path / "resolver.db"
    monkeypatch.setenv("FORMBHARAT_DATABASE_PATH", str(database))
    monkeypatch.setenv("FORMBHARAT_DOCUMENT_KEY", "11" * 32)
    monkeypatch.delenv("FORMBHARAT_REQUIRE_DOCUMENT_ENCRYPTION", raising=False)
    monkeypatch.delenv("FORMBHARAT_SEMANTIC_PROVIDER", raising=False)
    from app import profile

    monkeypatch.setattr(profile, "DB_PATH", database)
    profile.init_db()
    from app.testing_access import own_test_profiles

    own_test_profiles(database, (1, 2), user_id=1)
    connection = sqlite3.connect(database)
    connection.execute("UPDATE profile SET owner_user_id = 2 WHERE id = 2")
    connection.commit()
    connection.close()
    from app.board_registration import init_board_registration_db

    init_board_registration_db()
    return database


def _insert(database, board, record_type, number, profile_id=1, owner=1, consent=True, plaintext=False):
    stored = number if plaintext else protect_text(number)
    connection = sqlite3.connect(database)
    try:
        cursor = connection.execute(
            """
            INSERT INTO board_registration_records (
                profile_id, owner_user_id, board, record_type,
                registration_number, status, confirmation_source,
                account_path, consent_version, consent_text,
                consent_at, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, 'user_confirmed', 'user', 'existing',
                      ?, ?, '2026-11-12T00:00:00+00:00',
                      '2026-11-12T00:00:00+00:00', '2026-11-12T00:00:00+00:00')
            """,
            (
                profile_id,
                owner,
                board,
                record_type,
                stored,
                CONSENT_VERSION if consent else "",
                _CONSENT_TEXT["en"] if consent else "",
            ),
        )
        connection.commit()
        return cursor.lastrowid
    finally:
        connection.close()


def _decision(label="Registration No.", **extra):
    item = {
        "concept": "registration_number",
        "page_purpose": "existing_number",
        "confidence": "high",
        "evidence": label,
        "ask_reason": "",
        "fill": False,
    }
    item.update(extra)
    return item


def _resolve(board, profile_id=1, owner=1, label="Registration No.", decision=None, context=None):
    return resolve_registration({
        "board_context": context or trusted_board_context(vacancy={"registration_board": board}),
        "decision": _decision(label) if decision is None else decision,
        "profile_id": profile_id,
        "owner_user_id": owner,
        "field_label": label,
        "page_text": "Enter the number you already have",
    })


def test_each_board_resolves_only_its_own_record(monkeypatch, tmp_path):
    database = _prepare(monkeypatch, tmp_path)
    _insert(database, "ssc", "ssc_otr", "SSCUSER1001")
    _insert(database, "rrb", "rrb_candidate_account", "RRBUSER2002")
    try:
        register_board_definition({
            "board": "ibps",
            "record_type": "ibps_registration",
            "account_name_hi": "पंजीकरण",
            "account_name_en": "Registration",
            "board_name_hi": "आईबीपीएस",
            "board_name_en": "IBPS",
        })
        _insert(database, "ibps", "ibps_registration", "IBPSUSER1001")
        ssc = _resolve("ssc")
        rrb = _resolve("rrb")
        future = _resolve("ibps")
    finally:
        clear_extra_boards()

    assert ssc["status"] == "resolved"
    assert ssc["registration_value"] == "SSCUSER1001"
    assert ssc["record_type"] == "ssc_otr"
    assert rrb["registration_value"] == "RRBUSER2002"
    assert rrb["record_type"] == "rrb_candidate_account"
    assert future["registration_value"] == "IBPSUSER1001"
    assert future["board"] == "ibps"
    assert "RRBUSER2002" not in json.dumps(ssc)
    assert "SSCUSER1001" not in json.dumps(rrb)
    assert "SSCUSER1001" not in json.dumps(future)


def test_rejections_return_no_number(monkeypatch, tmp_path):
    database = _prepare(monkeypatch, tmp_path)
    _insert(database, "ssc", "ssc_otr", "SSCUSER1001", owner=2)
    mismatched = dict(trusted_board_context(vacancy={"registration_board": "ssc"}))
    mismatched["record_type"] = "rrb_candidate_account"
    cases = [
        _resolve("ssc"),
        _resolve("ssc", profile_id=2, owner=1),
        _resolve("ssc", context={"state": "untrusted", "board": "", "record_type": "", "trusted": False}),
        _resolve("ssc", context={
            "state": "board", "board": "upsssc", "record_type": "upsssc_registration", "trusted": True,
        }),
        _resolve("ssc", decision=_decision(board="rrb")),
        _resolve("ssc", context=mismatched),
        _resolve("ssc", decision=_decision(confidence="low")),
        _resolve("ssc", decision=_decision(evidence="")),
        _resolve("ssc", label="पंजीकरण संख्या", decision=_decision("passport number")),
        _resolve("ssc", decision=_decision(page_purpose="new_registration")),
        _resolve("ssc", decision=_decision(page_purpose="unknown")),
        _resolve("ssc", label="Enter OTP", decision=_decision("Enter OTP")),
        _resolve("ssc", label="CAPTCHA", decision=_decision("CAPTCHA")),
        _resolve("ssc", label="Password", decision=_decision("Password")),
        _resolve("ssc", label="Pay now", decision=_decision("Pay now")),
    ]
    reasons = {item["reason"] for item in cases}

    assert reasons >= {
        "wrong_owner", "wrong_profile", "missing_board", "unknown_board",
        "model_board", "record_type_mismatch", "low_confidence",
        "missing_evidence", "unrelated_evidence", "new_registration",
        "unknown_purpose", "protected",
    }
    assert all(item["registration_value"] == "" for item in cases)
    assert all("SSCUSER1001" not in json.dumps(item) for item in cases)


def test_missing_duplicate_legacy_key_consent_and_decrypt(monkeypatch, tmp_path):
    database = _prepare(monkeypatch, tmp_path)
    missing = _resolve("ssc")
    _insert(database, "ssc", "not_ssc_otr", "SSCUSER1001")
    wrong_type = _resolve("ssc")
    connection = sqlite3.connect(database)
    connection.execute("DELETE FROM board_registration_records")
    connection.commit()
    connection.close()
    _insert(database, "ssc", "ssc_otr", "LEGACYPLAIN1001", plaintext=True)
    legacy = _resolve("ssc")
    connection = sqlite3.connect(database)
    connection.execute("DELETE FROM board_registration_records")
    connection.commit()
    connection.close()
    _insert(database, "ssc", "ssc_otr", "SSCUSER1001", consent=False)
    consent = _resolve("ssc")
    connection = sqlite3.connect(database)
    connection.execute("DELETE FROM board_registration_records")
    connection.execute("DROP TABLE board_registration_records")
    connection.execute(
        """
        CREATE TABLE board_registration_records (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            profile_id INTEGER NOT NULL,
            owner_user_id INTEGER,
            board TEXT NOT NULL,
            record_type TEXT NOT NULL,
            registration_number TEXT NOT NULL,
            status TEXT NOT NULL,
            confirmation_source TEXT NOT NULL,
            account_path TEXT NOT NULL,
            consent_version TEXT NOT NULL,
            consent_text TEXT NOT NULL,
            consent_at TEXT NOT NULL,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        )
        """
    )
    connection.commit()
    connection.close()
    _insert(database, "ssc", "ssc_otr", "SSCUSER1001")
    _insert(database, "ssc", "ssc_otr", "SSCUSER1002")
    ambiguous = _resolve("ssc")
    monkeypatch.delenv("FORMBHARAT_DOCUMENT_KEY", raising=False)
    connection = sqlite3.connect(database)
    connection.execute("DELETE FROM board_registration_records")
    connection.commit()
    connection.close()
    monkeypatch.setenv("FORMBHARAT_DOCUMENT_KEY", "11" * 32)
    _insert(database, "ssc", "ssc_otr", "SSCUSER1001")
    monkeypatch.delenv("FORMBHARAT_DOCUMENT_KEY", raising=False)
    missing_key = _resolve("ssc")
    monkeypatch.setenv("FORMBHARAT_DOCUMENT_KEY", "22" * 32)
    failed = _resolve("ssc")

    assert missing["reason"] == "missing_record"
    assert wrong_type["reason"] == "wrong_record_type"
    assert legacy["reason"] == "legacy_plaintext"
    assert legacy["registration_value"] == ""
    assert "LEGACYPLAIN1001" not in json.dumps(legacy)
    assert consent["reason"] == "missing_consent"
    assert ambiguous["reason"] == "ambiguous"
    assert ambiguous["registration_value"] == ""
    assert "SSCUSER1001" not in json.dumps(ambiguous)
    assert missing_key["reason"] == "missing_key"
    assert failed["reason"] == "decryption_failed"
    assert failed["registration_value"] == ""


def test_profile_fill_stays_and_the_number_does_not_reach_actions_or_prompts(monkeypatch, tmp_path):
    database = _prepare(monkeypatch, tmp_path)
    _insert(database, "ssc", "ssc_otr", "SSCUSER1001")
    prompts = []

    def ask(prompt):
        prompts.append(prompt)
        return {
            "text": json.dumps(_decision("Registration No.") | {
                "proposed_concept": "registration_number",
                "clarification_required": False,
            }),
            "usageMetadata": {
                "promptTokenCount": 4,
                "candidatesTokenCount": 4,
                "thoughtsTokenCount": 1,
            },
        }

    def transport(*_args, **_kwargs):
        raise AssertionError("a model transport was called")

    monkeypatch.setattr("app.gemini_semantic_provider.default_transport", transport)
    planned = step(
        {
            "url": "http://127.0.0.1/local-registration",
            "fields": [
                {"id": "name", "label": "Applicant Name", "type": "text"},
                {"id": "Registration No.", "label": "Registration No.", "type": "text"},
            ],
            "controls": [{"kind": "button", "type": "button", "label": "Next"}],
            "evidence": {
                "read": True,
                "protected": False,
                "final": False,
                "sensitive_inputs": False,
                "page_text": "Registration No. Enter the number you already have",
            },
        },
        {"name": "Asha Singh"},
        proposer=ask,
        board_context=trusted_board_context(vacancy={"registration_board": "ssc"}),
        registration_identity={"profile_id": 1, "owner_user_id": 1},
    )
    protected = step(
        {
            "url": "http://127.0.0.1/local-otp",
            "fields": [{"id": "otp", "label": "Enter OTP", "type": "text"}],
            "controls": [],
            "evidence": {
                "read": True, "protected": True, "final": False,
                "sensitive_inputs": True, "page_text": "Enter OTP",
            },
        },
        {"name": "Asha Singh"},
        proposer=lambda prompt: (_ for _ in ()).throw(AssertionError("otp reached the model")),
        board_context=trusted_board_context(vacancy={"registration_board": "ssc"}),
        registration_identity={"profile_id": 1, "owner_user_id": 1},
    )
    rendered = json.dumps({"plan": planned["plan"], "actions": planned["actions"], "prompts": prompts})

    assert planned["actions"][0]["profile_key"] == "name"
    assert planned["actions"][0]["value"] == "Asha Singh"
    assert planned["plan"]["proposals"][0]["resolution"]["status"] == "resolved"
    assert "registration_value" not in planned["plan"]["proposals"][0]["resolution"]
    assert "SSCUSER1001" not in rendered
    assert protected["actions"] == []
    assert protected["plan"]["stop"] == "protected"
