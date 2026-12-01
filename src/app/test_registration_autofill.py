"""Local registration autofill. The saved number stays out of prompts and plans."""

import json
import sqlite3
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from app.board_registration import CONSENT_VERSION, _CONSENT_TEXT
from app.document_encryption import protect_text
from app.form_workflow import plan_page, trusted_board_context
from app.generic_executor import step
from app.safety_controller import classify_action


def _prepare(monkeypatch, tmp_path):
    database = tmp_path / "autofill.db"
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
        connection.execute(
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
                profile_id, owner, board, record_type, stored,
                CONSENT_VERSION if consent else "",
                _CONSENT_TEXT["en"] if consent else "",
            ),
        )
        connection.commit()
    finally:
        connection.close()


def _reply(label, purpose="existing_number", confidence="high", evidence=None):
    return {
        "text": json.dumps({
            "proposed_concept": "registration_number",
            "page_purpose": purpose,
            "confidence": confidence,
            "evidence": label if evidence is None else evidence,
            "clarification_required": False,
        }),
        "usageMetadata": {
            "promptTokenCount": 5,
            "candidatesTokenCount": 5,
            "thoughtsTokenCount": 1,
        },
    }


def _page(label, page_text, extra_fields=None):
    fields = [
        {"id": "name", "label": "Applicant Name", "type": "text", "kind": "input"},
        {"id": label, "label": label, "type": "text", "kind": "input"},
    ]
    fields.extend(extra_fields or [])
    return {
        "url": "http://127.0.0.1/local-login",
        "fields": fields,
        "controls": [{"kind": "button", "type": "button", "label": "Next"}],
        "evidence": {
            "read": True,
            "protected": False,
            "final": False,
            "sensitive_inputs": False,
            "page_text": page_text,
        },
    }


def _run(database_board, label, page_text, monkeypatch, tmp_path, number, record_type, **extra):
    database = _prepare(monkeypatch, tmp_path)
    _insert(database, database_board, record_type, number)
    prompts = []

    def ask(prompt):
        prompts.append(prompt)
        return _reply(label)

    planned = step(
        _page(label, page_text),
        {"name": "Asha Singh"},
        proposer=ask,
        board_context=trusted_board_context(vacancy={"registration_board": database_board}),
        registration_identity={"profile_id": 1, "owner_user_id": 1},
    )
    rendered = json.dumps({"plan": planned["plan"], "actions": planned["actions"], "prompts": prompts})
    return planned, rendered, prompts


def test_ssc_and_rrb_actions_do_not_carry_the_number(monkeypatch, tmp_path):
    ssc, ssc_text, ssc_prompts = _run(
        "ssc", "One Time Registration Number", "Login. One Time Registration Number",
        monkeypatch, tmp_path, "SSCUSER1001", "ssc_otr",
    )
    rrb_db = tmp_path / "rrb.db"
    monkeypatch.setenv("FORMBHARAT_DATABASE_PATH", str(rrb_db))
    from app import profile
    monkeypatch.setattr(profile, "DB_PATH", rrb_db)
    profile.init_db()
    from app.testing_access import own_test_profiles
    own_test_profiles(rrb_db, (1,), user_id=1)
    from app.board_registration import init_board_registration_db
    init_board_registration_db()
    _insert(rrb_db, "rrb", "rrb_candidate_account", "RRBUSER2002")
    prompts = []

    def ask(prompt):
        prompts.append(prompt)
        return _reply("Candidate Account Number", purpose="login")

    rrb = step(
        _page("Candidate Account Number", "Login. Candidate Account Number"),
        {"name": "Asha Singh"},
        proposer=ask,
        board_context=trusted_board_context(vacancy={"registration_board": "rrb"}),
        registration_identity={"profile_id": 1, "owner_user_id": 1},
    )
    rrb_text = json.dumps({"plan": rrb["plan"], "actions": rrb["actions"], "prompts": prompts})

    ssc_action = [item for item in ssc["actions"] if item.get("source") == "registration"][0]
    rrb_action = [item for item in rrb["actions"] if item.get("source") == "registration"][0]
    assert ssc_action["target"] == "One Time Registration Number"
    assert "value" not in ssc_action
    assert rrb_action["target"] == "Candidate Account Number"
    assert "value" not in rrb_action
    assert ssc["actions"][0]["profile_key"] == "name"
    assert "SSCUSER1001" not in ssc_text
    assert "RRBUSER2002" not in rrb_text
    assert ssc["plan"]["proposals"][0]["resolution"]["board"] == "ssc"
    assert rrb["plan"]["proposals"][0]["resolution"]["board"] == "rrb"


def test_cross_board_and_refusals_do_not_type(monkeypatch, tmp_path):
    database = _prepare(monkeypatch, tmp_path)
    _insert(database, "rrb", "rrb_candidate_account", "RRBUSER2002")
    _insert(database, "ssc", "ssc_otr", "LEGACYPLAIN1001", plaintext=True, profile_id=2)

    def planned(board, label="Registration No.", purpose="existing_number", confidence="high", evidence=None, identity=None, page_text=None):
        def ask(prompt):
            return _reply(label, purpose=purpose, confidence=confidence, evidence=evidence)
        return step(
            _page(label, page_text or f"Login. {label}"),
            {"name": "Asha Singh"},
            proposer=ask,
            board_context=None if board is None else trusted_board_context(
                vacancy={"registration_board": board} if board != "upsssc" else {"registration_board": ""}
            ),
            registration_identity=identity,
        )

    identity = {"profile_id": 1, "owner_user_id": 1}
    cases = [
        planned("ssc", identity=identity),
        planned(None, identity=identity),
        planned("", identity=identity),
        planned("ssc", confidence="low", identity=identity),
        planned("ssc", evidence="passport number", identity=identity),
        planned("ssc", purpose="new_registration", page_text="Register now. Registration No.", identity=identity),
        planned("ssc", purpose="unknown", identity=identity),
        planned("ssc", label="Enter OTP", page_text="Enter OTP", identity=identity),
        planned("ssc", label="one time offer", page_text="one time offer", identity=identity),
    ]
    assert all(
        not any(item.get("source") == "registration" for item in item["actions"])
        for item in cases
    )
    assert all("RRBUSER2002" not in json.dumps(item) for item in cases)
    assert all("LEGACYPLAIN1001" not in json.dumps(item) for item in cases)


def test_only_the_registration_field_passes_the_safety_gate():
    registration = {
        "action": "type",
        "target": "One Time Registration Number",
        "source": "registration",
        "record_id": 1,
        "value": "",
    }
    control = {"label": "One Time Registration Number", "kind": "input", "type": "text"}
    assert classify_action(registration, control)[0] is True
    assert classify_action(
        {"action": "type", "target": "One Time Password", "source": "registration", "record_id": 1, "value": ""},
        {"label": "One Time Password", "kind": "input", "type": "password"},
    )[0] is False
    assert classify_action({"action": "type", "target": "Enter OTP"}, {"label": "Enter OTP", "kind": "input", "type": "text"})[0] is False
    assert classify_action({"action": "type", "target": "CAPTCHA"}, {"label": "CAPTCHA", "kind": "input", "type": "text"})[0] is False
    assert classify_action({"action": "type", "target": "Password"}, {"label": "Password", "kind": "input", "type": "password"})[0] is False
    assert classify_action({"action": "click", "target": "Final Submit"}, {"label": "Final Submit", "kind": "button", "type": "submit"})[0] is False
    assert classify_action({"action": "click", "target": "Pay now"}, {"label": "Pay now", "kind": "button", "type": "button"})[0] is False
    assert classify_action(
        {"action": "type", "target": "one time offer", "source": "registration", "record_id": 1, "value": ""},
        {"label": "one time offer", "kind": "input", "type": "text"},
    )[0] is False
    assert classify_action(
        {"action": "type", "target": "One Time Registration OTP", "source": "registration", "record_id": 1, "value": ""},
        {"label": "One Time Registration OTP", "kind": "input", "type": "text"},
    )[0] is False


def test_a_changed_page_does_not_reuse_the_old_decision(monkeypatch, tmp_path):
    database = _prepare(monkeypatch, tmp_path)
    _insert(database, "ssc", "ssc_otr", "SSCUSER1001")
    context = trusted_board_context(vacancy={"registration_board": "ssc"})
    identity = {"profile_id": 1, "owner_user_id": 1}

    def ask(prompt):
        return _reply("Registration No.")

    first = step(_page("Registration No.", "Login. Registration No."), {"name": "Asha Singh"}, proposer=ask, board_context=context, registration_identity=identity)
    second = step(
        _page("Registration No.", "Create a new registration. Registration No."),
        {"name": "Asha Singh"},
        proposer=ask,
        board_context=context,
        registration_identity=identity,
    )
    assert any(item.get("source") == "registration" for item in first["actions"])
    assert not any(item.get("source") == "registration" for item in second["actions"])
    assert "SSCUSER1001" not in json.dumps(first)
    assert "SSCUSER1001" not in json.dumps(second)


def test_future_board_uses_the_same_action_path(monkeypatch, tmp_path):
    from app.board_registration import clear_extra_boards, register_board_definition

    try:
        register_board_definition({
            "board": "ibps",
            "record_type": "ibps_registration",
            "account_name_hi": "पंजीकरण",
            "account_name_en": "Registration",
            "board_name_hi": "आईबीपीएस",
            "board_name_en": "IBPS",
        })
        planned, rendered, _prompts = _run(
            "ibps", "Registration No.", "Login. Registration No.",
            monkeypatch, tmp_path, "IBPSUSER1001", "ibps_registration",
        )
    finally:
        clear_extra_boards()
    action = [item for item in planned["actions"] if item.get("source") == "registration"][0]
    assert action["target"] == "Registration No."
    assert "value" not in action
    assert "IBPSUSER1001" not in rendered


def test_ownership_consent_and_key_failures_do_not_type(monkeypatch, tmp_path):
    database = _prepare(monkeypatch, tmp_path)
    _insert(database, "ssc", "ssc_otr", "SSCUSER1001", owner=2)
    _insert(database, "ssc", "ssc_otr", "LEGACYPLAIN1001", profile_id=2, owner=2, plaintext=True)
    context = trusted_board_context(vacancy={"registration_board": "ssc"})

    def once(identity):
        def ask(prompt):
            return _reply("Registration No.")
        return step(
            _page("Registration No.", "Login. Registration No."),
            {"name": "Asha Singh"},
            proposer=ask,
            board_context=context,
            registration_identity=identity,
        )

    wrong_owner = once({"profile_id": 1, "owner_user_id": 1})
    wrong_profile = once({"profile_id": 2, "owner_user_id": 1})
    connection = sqlite3.connect(database)
    connection.execute("DELETE FROM board_registration_records")
    connection.commit()
    connection.close()
    _insert(database, "ssc", "ssc_otr", "SSCUSER1001", consent=False)
    missing_consent = once({"profile_id": 1, "owner_user_id": 1})
    connection = sqlite3.connect(database)
    connection.execute("DELETE FROM board_registration_records")
    connection.commit()
    connection.close()
    _insert(database, "ssc", "ssc_otr", "LEGACYPLAIN1001", plaintext=True)
    legacy = once({"profile_id": 1, "owner_user_id": 1})
    connection = sqlite3.connect(database)
    connection.execute("DELETE FROM board_registration_records")
    connection.commit()
    connection.close()
    _insert(database, "ssc", "ssc_otr", "SSCUSER1001")
    monkeypatch.delenv("FORMBHARAT_DOCUMENT_KEY", raising=False)
    missing_key = once({"profile_id": 1, "owner_user_id": 1})
    monkeypatch.setenv("FORMBHARAT_DOCUMENT_KEY", "22" * 32)
    failed = once({"profile_id": 1, "owner_user_id": 1})
    for item in (wrong_owner, wrong_profile, missing_consent, legacy, missing_key, failed):
        rendered = json.dumps(item)
        assert not any(action.get("source") == "registration" for action in item["actions"])
        assert "SSCUSER1001" not in rendered
        assert "LEGACYPLAIN1001" not in rendered


def test_a_missing_provider_does_not_guess(monkeypatch, tmp_path):
    database = _prepare(monkeypatch, tmp_path)
    _insert(database, "ssc", "ssc_otr", "SSCUSER1001")
    planned = step(
        _page("Registration No.", "Login. Registration No."),
        {"name": "Asha Singh"},
        board_context=trusted_board_context(vacancy={"registration_board": "ssc"}),
        registration_identity={"profile_id": 1, "owner_user_id": 1},
    )
    assert planned["actions"][0]["profile_key"] == "name"
    assert not any(item.get("source") == "registration" for item in planned["actions"])
    assert "SSCUSER1001" not in json.dumps(planned)


def test_multiple_matches_do_not_type(monkeypatch, tmp_path):
    database = _prepare(monkeypatch, tmp_path)
    connection = sqlite3.connect(database)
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
    planned = step(
        _page("Registration No.", "Login. Registration No."),
        {"name": "Asha Singh"},
        proposer=lambda prompt: _reply("Registration No."),
        board_context=trusted_board_context(vacancy={"registration_board": "ssc"}),
        registration_identity={"profile_id": 1, "owner_user_id": 1},
    )
    rendered = json.dumps(planned)
    assert not any(item.get("source") == "registration" for item in planned["actions"])
    assert "SSCUSER1001" not in rendered
    assert "SSCUSER1002" not in rendered


def test_headed_edge_types_only_the_matching_registration_number(monkeypatch, tmp_path):
    from app.board_registration import clear_extra_boards, register_board_definition
    from app.browser import BrowserSession

    database = _prepare(monkeypatch, tmp_path)
    register_board_definition({
        "board": "ibps",
        "record_type": "ibps_registration",
        "account_name_hi": "पंजीकरण",
        "account_name_en": "Registration",
        "board_name_hi": "आईबीपीएस",
        "board_name_en": "IBPS",
    })
    _insert(database, "ssc", "ssc_otr", "SSCUSER1001")
    _insert(database, "rrb", "rrb_candidate_account", "RRBUSER2002")
    _insert(database, "ibps", "ibps_registration", "IBPSUSER1001")
    pages = {
        "/ssc": """<!doctype html><html><body><form>
            <h1>Login</h1>
            <p><label for="name">Applicant Name</label><input id="name" type="text"></p>
            <p><label for="reg">One Time Registration Number</label><input id="reg" type="text"></p>
            </form></body></html>""",
        "/rrb": """<!doctype html><html><body><form>
            <h1>Login</h1>
            <p><label for="reg">Candidate Account Number</label><input id="reg" type="text"></p>
            <p><label for="otp">Enter OTP</label><input id="otp" type="text"></p>
            <p><label for="cap">CAPTCHA</label><input id="cap" type="text"></p>
            <p><label for="pw">Password</label><input id="pw" type="password"></p>
            <p><label for="pay">UPI</label><input id="pay" type="text"></p>
            <p><label for="offer">one time offer</label><input id="offer" type="text"></p>
            <button type="submit">Final Submit</button>
            </form></body></html>""",
        "/ibps": """<!doctype html><html><body><form>
            <h1>Login</h1>
            <p><label for="reg">Registration No.</label><input id="reg" type="text"></p>
            </form></body></html>""",
        "/ssc-cross": """<!doctype html><html><body><form>
            <h1>Login</h1>
            <p><label for="reg">One Time Registration Number</label><input id="reg" type="text"></p>
            </form></body></html>""",
    }
    for body in pages.values():
        assert "SSCUSER1001" not in body
        assert "RRBUSER2002" not in body
        assert "IBPSUSER1001" not in body

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            body = pages.get(self.path, "").encode("utf-8")
            self.send_response(200 if body else 404)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, fmt, *args):
            return

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    host, port = server.server_address
    prompts = []

    def ask(prompt):
        prompts.append(prompt)
        if "One Time Registration Number" in prompt:
            return _reply("One Time Registration Number", purpose="login")
        if "Candidate Account Number" in prompt:
            return _reply("Candidate Account Number", purpose="existing_number")
        if "Registration No." in prompt:
            return _reply("Registration No.", purpose="existing_number")
        return _reply("not-a-field", confidence="low", evidence="missing")

    def guide(browser, path, board):
        browser.open(f"http://{host}:{port}{path}")
        browser.apply_ai_guide(
            {"name": "Asha Singh"},
            board_context=trusted_board_context(vacancy={"registration_board": board}),
            registration_identity={"profile_id": 1, "owner_user_id": 1},
            proposer=ask,
        )

    browser = BrowserSession()
    try:
        guide(browser, "/ssc", "ssc")
        ssc_value = browser._page.locator("#reg").input_value()
        ssc_name = browser._page.locator("#name").input_value()
        ssc_note = browser.registration_note
        ssc_plan = json.dumps(browser._workflow_plan)
        ssc_report = json.dumps(browser.field_report())
        connection = sqlite3.connect(database)
        connection.execute(
            "UPDATE board_registration_records SET registration_number = ? WHERE board = 'ssc'",
            (protect_text("SSCUSER1002"),),
        )
        connection.commit()
        connection.close()
        browser.apply_ai_guide(
            {"name": "Asha Singh"},
            board_context=trusted_board_context(vacancy={"registration_board": "ssc"}),
            registration_identity={"profile_id": 1, "owner_user_id": 1},
            proposer=ask,
        )
        ssc_again = browser._page.locator("#reg").input_value()
        guide(browser, "/rrb", "rrb")
        rrb_value = browser._page.locator("#reg").input_value()
        otp_value = browser._page.locator("#otp").input_value()
        captcha_value = browser._page.locator("#cap").input_value()
        password_value = browser._page.locator("#pw").input_value()
        pay_value = browser._page.locator("#pay").input_value()
        offer_value = browser._page.locator("#offer").input_value()
        rrb_url = browser._page.url
        rrb_plan = json.dumps(browser._workflow_plan)
        rrb_report = json.dumps(browser.field_report())
        guide(browser, "/ibps", "ibps")
        ibps_value = browser._page.locator("#reg").input_value()
        ibps_plan = json.dumps(browser._workflow_plan)
        connection = sqlite3.connect(database)
        connection.execute("DELETE FROM board_registration_records WHERE board = 'ssc'")
        connection.commit()
        connection.close()
        guide(browser, "/ssc-cross", "ssc")
        cross_value = browser._page.locator("#reg").input_value()
        cross_plan = json.dumps(browser._workflow_plan)
    finally:
        browser.close()
        server.shutdown()
        clear_extra_boards()

    hidden = ("SSCUSER1001", "SSCUSER1002", "RRBUSER2002", "IBPSUSER1001")
    stored = "\n".join(prompts + [ssc_plan, ssc_report, rrb_plan, rrb_report, ibps_plan, cross_plan, ssc_note])
    assert ssc_value == "SSCUSER1001"
    assert ssc_again == "SSCUSER1001"
    assert ssc_name == "Asha Singh"
    assert ssc_note == "typed_locally"
    assert rrb_value == "RRBUSER2002"
    assert otp_value == ""
    assert captcha_value == ""
    assert password_value == ""
    assert pay_value == ""
    assert offer_value == ""
    assert rrb_url.endswith("/rrb")
    assert ibps_value == "IBPSUSER1001"
    assert cross_value == ""
    assert all(number not in stored for number in hidden)
    assert "portal accepted" not in ssc_note
