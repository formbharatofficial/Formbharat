import importlib.util
import io
import sqlite3
from io import BytesIO
from pathlib import Path

from flask import Flask

from app import accounts, document_encryption, document_vault, profile
from app.request_guard import attach_csrf, install_request_guard
from app.safety_controller import classify_action


PNG = b"\x89PNG\r\n\x1a\n"
PASSWORD = "correct-horse1"


def _vault(monkeypatch, tmp_path):
    database = tmp_path / "formbharat.db"
    monkeypatch.setattr(profile, "DB_PATH", database)
    monkeypatch.setattr(document_vault, "DB_PATH", str(database))
    monkeypatch.setattr(document_vault, "STORAGE_DIR", str(tmp_path / "documents"))
    monkeypatch.setattr(document_vault, "extract_text", lambda _path: "")
    monkeypatch.setenv("FORMBHARAT_DOCUMENT_KEY", "44" * 32)
    app = Flask(__name__)
    app.config["TESTING"] = True
    app.secret_key = "point13"
    install_request_guard(app)
    accounts.register_account_routes(app)
    from app.profile_ui import register_profile_ui
    register_profile_ui(app)
    document_vault.register_document_vault(app)
    return attach_csrf(app.test_client()), database


def _own(database, profile_id, user_id, name):
    profile.save_profile({"name": name}, profile_id)
    connection = sqlite3.connect(database)
    try:
        connection.execute(
            "UPDATE profile SET owner_user_id = ? WHERE id = ?",
            (user_id, profile_id),
        )
        connection.commit()
    finally:
        connection.close()


def test_unauthenticated_and_cross_user_routes_are_rejected(monkeypatch, tmp_path):
    client, database = _vault(monkeypatch, tmp_path)
    anonymous = client.application.test_client()
    assert anonymous.get("/api/profile/1").status_code == 403
    assert anonymous.get("/api/documents/1").status_code == 403
    client.post("/api/account/register", json={"email": "a@example.com", "password": PASSWORD})
    other = attach_csrf(client.application.test_client())
    other.post("/api/account/register", json={"email": "b@example.com", "password": PASSWORD})
    connection = sqlite3.connect(database)
    try:
        owner_a = connection.execute("SELECT id FROM users WHERE email = 'a@example.com'").fetchone()[0]
        owner_b = connection.execute("SELECT id FROM users WHERE email = 'b@example.com'").fetchone()[0]
    finally:
        connection.close()
    _own(database, 1, owner_a, "Person A")
    _own(database, 2, owner_b, "Person B")
    hidden = other.get("/api/profile/1")
    assert hidden.status_code == 403
    assert "Person A" not in hidden.get_data(as_text=True)
    stolen = other.post("/api/profile/1", json={
        "name": "Stolen",
        "owner_user_id": owner_b,
        "verified": True,
        "password": PASSWORD,
    })
    assert stolen.status_code == 403
    assert profile.get_profile(1)["name"] == "Person A"
    connection = sqlite3.connect(database)
    try:
        owner = connection.execute("SELECT owner_user_id FROM profile WHERE id = 1").fetchone()[0]
    finally:
        connection.close()
    assert owner == owner_a


def test_sql_like_text_is_stored_as_data(monkeypatch, tmp_path):
    client, database = _vault(monkeypatch, tmp_path)
    client.post("/api/account/register", json={"email": "a@example.com", "password": PASSWORD})
    connection = sqlite3.connect(database)
    try:
        owner = connection.execute("SELECT id FROM users WHERE email = 'a@example.com'").fetchone()[0]
    finally:
        connection.close()
    _own(database, 1, owner, "Start")
    payload = "'; DROP TABLE profile; --"
    saved = client.post("/api/profile/1", json={"name": payload})
    assert saved.status_code == 200
    assert profile.get_profile(1)["name"] == payload
    assert profile.profile_exists(1) is True


def test_malformed_and_oversized_requests_are_rejected(monkeypatch, tmp_path, capsys):
    client, _database = _vault(monkeypatch, tmp_path)
    malformed = client.post(
        "/api/account/login",
        data="not-json",
        content_type="text/plain",
    )
    assert malformed.status_code == 400
    huge = client.post(
        "/api/account/login",
        data=b'{"email":"a@example.com","password":"' + (b"x" * 1_000_001) + b'"}',
        content_type="application/json",
    )
    assert huge.status_code == 413
    assert "password" not in huge.get_data(as_text=True).lower() or "too large" in huge.get_data(as_text=True)
    monkeypatch.setattr(accounts, "LOGIN_ATTEMPT_LIMIT", 2)
    accounts._clear_limits()
    client.post("/api/account/login", json={"email": "a@example.com", "password": "wrong-pass"})
    client.post("/api/account/login", json={"email": "a@example.com", "password": "wrong-pass"})
    limited = client.post("/api/account/login", json={"email": "a@example.com", "password": PASSWORD})
    assert limited.status_code == 429
    logged = capsys.readouterr().out
    assert PASSWORD not in logged
    assert "wrong-pass" not in logged


def test_upload_signature_path_size_and_failed_write(monkeypatch, tmp_path):
    client, database = _vault(monkeypatch, tmp_path)
    client.post("/api/account/register", json={"email": "a@example.com", "password": PASSWORD})
    connection = sqlite3.connect(database)
    try:
        owner = connection.execute("SELECT id FROM users WHERE email = 'a@example.com'").fetchone()[0]
    finally:
        connection.close()
    _own(database, 1, owner, "Person A")
    token = client.get("/api/csrf").get_json()["token"]
    headers = {"X-FormBharat-Token": token}
    mismatch = client.post(
        "/api/documents/upload",
        data={"profile_id": "1", "doc_type": "identity", "file": (BytesIO(b"%PDF-not-a-png"), "identity.png")},
        content_type="multipart/form-data",
        headers=headers,
    )
    unsafe = client.post(
        "/api/documents/upload",
        data={"profile_id": "1", "doc_type": "identity", "file": (BytesIO(PNG + b"x"), "../secret.png")},
        content_type="multipart/form-data",
        headers=headers,
    )
    assert document_vault.MAX_FILE_SIZE == 10 * 1024 * 1024
    monkeypatch.setattr(document_vault, "MAX_FILE_SIZE", 8)
    oversized = client.post(
        "/api/documents/upload",
        data={"profile_id": "1", "doc_type": "identity", "file": (BytesIO(PNG + b"0123456789"), "identity.png")},
        content_type="multipart/form-data",
        headers=headers,
    )
    storage = Path(document_vault.STORAGE_DIR)
    assert mismatch.status_code == 400
    assert unsafe.status_code == 400
    assert oversized.status_code == 400
    assert list(storage.rglob("*")) == []

    monkeypatch.setattr(document_vault, "MAX_FILE_SIZE", 10 * 1024 * 1024)

    class _FailingConnection:
        def __init__(self):
            self._connection = sqlite3.connect(document_vault.DB_PATH)
            self._connection.row_factory = sqlite3.Row

        def execute(self, *args, **kwargs):
            return self._connection.execute(*args, **kwargs)

        def commit(self):
            raise sqlite3.OperationalError("database is locked")

        def close(self):
            self._connection.close()

    monkeypatch.setattr(document_vault, "get_db", lambda: _FailingConnection())
    failed = client.post(
        "/api/documents/upload",
        data={"profile_id": "1", "doc_type": "identity", "file": (BytesIO(PNG + b"owner"), "identity.png")},
        content_type="multipart/form-data",
        headers=headers,
    )
    assert failed.status_code == 500
    body = failed.get_data(as_text=True)
    assert "database is locked" not in body
    assert "identity.png" not in body or "could not be completed" in body
    assert str(storage) not in body
    assert [path for path in storage.rglob("*") if path.is_file()] == []


def test_payment_timeout_and_safety_do_not_submit(monkeypatch, tmp_path):
    import hashlib
    import hmac
    from flask import session
    import app.application_tracker as tracker
    import app.vacancy as vacancy
    from app import fill_fee
    from app.fill_fee import FillFeeError, claim_agent_start, confirm_razorpay_payment, create_fee, remember_provider_order

    database = tmp_path / "applications.db"
    monkeypatch.setattr(tracker, "DB_PATH", database)
    monkeypatch.setattr(vacancy, "DB_PATH", database)
    monkeypatch.setattr(fill_fee, "_db_path", lambda: database)
    monkeypatch.setattr(profile, "DB_PATH", database)
    monkeypatch.setenv("FORMBHARAT_RAZORPAY_KEY_SECRET", "point13-secret")
    vacancy.init_vacancy_db()
    saved = vacancy.create_vacancy(
        title="Clerk",
        organization="SSC",
        official_link="https://ssc.gov.in/clerk",
    )
    profile.save_profile({"name": "Person A"}, 1)
    fill_fee.init_fill_fee_db()
    app = Flask(__name__)
    app.secret_key = "point13-pay"
    signature = hmac.new(b"point13-secret", b"order_13|pay_13", hashlib.sha256).hexdigest()
    with app.test_request_context("/"):
        from app.testing_access import bind_test_session
        bind_test_session(session, 4)
        fee = create_fee(saved, 1, "upi")
        found = sqlite3.connect(database).execute(
            "SELECT name FROM sqlite_master WHERE name = 'applications'"
        ).fetchone()
        assert found is None
        remember_provider_order(fee["id"], "order_13")
        confirm_razorpay_payment(
            "order_13",
            "pay_13",
            signature,
            lookup=lambda _payment: {
                "id": "pay_13",
                "order_id": "order_13",
                "amount": 2000,
                "currency": "INR",
                "status": "captured",
            },
        )
        claim_agent_start(fee["application_id"], 1, vacancy_id=saved)
        try:
            claim_agent_start(fee["application_id"], 1, vacancy_id=saved)
        except FillFeeError:
            pass
        else:
            raise AssertionError("agent started twice")
    assert len(tracker.list_applications(1)) == 1
    item = tracker.list_applications(1)[0]
    progressed = tracker.note_assisted_progress(item["id"], "navigation timeout")
    assert progressed["status"] == "in_progress"
    assert progressed["submitted"] is False
    assert profile.get_profile(1)["name"] == "Person A"
    denied, reason = classify_action(
        {"action": "click", "target": "final submit"},
        {"kind": "button", "type": "submit", "label": "final submit"},
    )
    assert denied is False
    assert "submit" in reason or "handoff" in reason
    monkeypatch.delenv("FORMBHARAT_DOCUMENT_KEY", raising=False)
    stored = tmp_path / "sealed.bin"
    monkeypatch.setenv("FORMBHARAT_DOCUMENT_KEY", "55" * 32)
    stored.write_bytes(document_encryption.store_bytes(PNG + b"secret"))
    monkeypatch.setenv("FORMBHARAT_DOCUMENT_KEY", "66" * 32)
    try:
        document_encryption.read_bytes(stored)
    except document_encryption.DocumentStorageError as error:
        assert "could not be read" in str(error)
        assert "55" not in str(error)
    else:
        raise AssertionError("wrong key decrypted a file")
    assert document_encryption.recovery_state(stored)["plaintext_fallback"] is False


def test_application_history_is_owner_scoped(monkeypatch, tmp_path):
    import app.application_tracker as tracker
    import app.vacancy as vacancy
    from app import verified_profile

    database = tmp_path / "formbharat.db"
    storage = tmp_path / "documents"
    monkeypatch.setenv("FORMBHARAT_DATABASE_PATH", str(database))
    monkeypatch.setenv("FORMBHARAT_STORAGE_DIR", str(storage))
    monkeypatch.setattr(profile, "DB_PATH", database)
    monkeypatch.setattr(tracker, "DB_PATH", database)
    monkeypatch.setattr(vacancy, "DB_PATH", database)
    monkeypatch.setattr(verified_profile, "DB_PATH", database)
    monkeypatch.setattr(document_vault, "DB_PATH", str(database))
    monkeypatch.setattr(document_vault, "STORAGE_DIR", str(storage))
    profile.save_profile({"name": "Person A"}, 1)
    profile.save_profile({"name": "Person B"}, 2)
    connection = sqlite3.connect(database)
    try:
        connection.execute("UPDATE profile SET owner_user_id = 7 WHERE id = 1")
        connection.execute("UPDATE profile SET owner_user_id = 8 WHERE id = 2")
        connection.commit()
    finally:
        connection.close()
    spec = importlib.util.spec_from_file_location(
        "formbharat_main_for_point13",
        Path(__file__).resolve().parents[1] / "main.py",
    )
    main = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(main)
    client = main.app.test_client()
    from app.testing_access import bind_test_session
    with client.session_transaction() as session:
        bind_test_session(session, 7)
    created = client.post("/api/applications", json={
        "profile_id": 1,
        "title": "Clerk",
        "status": "submitted",
        "official_status": "selected",
        "user_id": 8,
    })
    assert created.status_code == 400
    opened = client.post("/api/applications", json={"profile_id": 1, "title": "Clerk"})
    item = opened.get_json()["application"]
    assert opened.status_code == 201
    assert item["status"] == "draft"
    assert item["official_status"] == ""
    with client.session_transaction() as session:
        bind_test_session(session, 8)
    assert client.get(f"/api/applications/1/{item['id']}").status_code == 403
    assert client.get(f"/api/applications/1/{item['id']}/history").status_code == 403
    changed = vacancy.update_vacancy(
        vacancy.create_vacancy(
            title="Post",
            organization="SSC",
            official_link="https://ssc.gov.in/post",
        ),
        trust_status="verified",
        verification_evidence="forged",
    )
    assert changed["trust_status"] != "verified"
    assert changed["verification_evidence"] == ""


def test_production_requests_reject_user_id_only_sessions(monkeypatch, tmp_path):
    from datetime import datetime, timedelta, timezone

    client, database = _vault(monkeypatch, tmp_path)
    bare = client.application.test_client()
    with bare.session_transaction() as session:
        session["user_id"] = 1
    assert bare.get("/api/account/session").get_json()["authenticated_account"] is False
    assert bare.get("/api/profile/1").status_code == 403

    registered = client.post("/api/account/register", json={
        "email": "owner@example.com",
        "password": PASSWORD,
    })
    assert registered.status_code == 200
    assert client.get("/api/account/session").get_json()["authenticated_account"] is True
    connection = sqlite3.connect(database)
    try:
        owner_id = connection.execute(
            "SELECT id FROM users WHERE email = ?",
            ("owner@example.com",),
        ).fetchone()[0]
    finally:
        connection.close()
    _own(database, 1, owner_id, "Owner")
    assert client.get("/api/profile/1").status_code == 200

    other = attach_csrf(client.application.test_client())
    assert other.post("/api/account/register", json={
        "email": "other@example.com",
        "password": PASSWORD,
    }).status_code == 200
    with client.session_transaction() as session:
        issued = session["auth_token"]
        owner_id = session["user_id"]
    with other.session_transaction() as session:
        other_id = session["user_id"]
    with client.session_transaction() as session:
        session["user_id"] = other_id
        session["auth_token"] = issued
    assert client.get("/api/account/session").get_json()["authenticated_account"] is False
    denied = client.get("/api/profile/1")
    assert denied.status_code == 403
    assert "Owner" not in denied.get_data(as_text=True)
    assert profile.get_profile(1)["name"] == "Owner"

    with client.session_transaction() as session:
        session["user_id"] = owner_id
        session["auth_token"] = issued
    assert client.get("/api/account/session").get_json()["authenticated_account"] is True

    with client.session_transaction() as session:
        session["auth_token"] = 12
    assert client.get("/api/account/session").get_json()["authenticated_account"] is False
    with client.session_transaction() as session:
        session["user_id"] = "1"
        session["auth_token"] = issued
    assert client.get("/api/account/session").get_json()["authenticated_account"] is False
    with client.session_transaction() as session:
        session["user_id"] = owner_id
        session["auth_token"] = ""
    assert client.get("/api/account/session").get_json()["authenticated_account"] is False
    with client.session_transaction() as session:
        session["user_id"] = owner_id
        session.pop("auth_token", None)
    assert client.get("/api/account/session").get_json()["authenticated_account"] is False

    with client.session_transaction() as session:
        session["user_id"] = owner_id
        session["auth_token"] = issued
    assert client.post("/api/account/logout").status_code == 200
    with client.session_transaction() as session:
        session["user_id"] = owner_id
        session["auth_token"] = issued
    assert client.get("/api/account/session").get_json()["authenticated_account"] is False

    signed_in = client.post("/api/account/login", json={
        "email": "owner@example.com",
        "password": PASSWORD,
    })
    assert signed_in.status_code == 200
    connection = sqlite3.connect(database)
    try:
        connection.execute(
            "UPDATE account_sessions SET expires_at = ? WHERE user_id = ?",
            (
                (datetime.now(timezone.utc) - timedelta(minutes=1)).isoformat(),
                owner_id,
            ),
        )
        connection.commit()
    finally:
        connection.close()
    assert client.get("/api/account/session").get_json()["authenticated_account"] is False

    signed_in = client.post("/api/account/login", json={
        "email": "owner@example.com",
        "password": PASSWORD,
    })
    assert signed_in.status_code == 200
    changed = client.post("/api/account/password", json={
        "current_password": PASSWORD,
        "new_password": "replacement-secret",
    })
    assert changed.status_code == 200
    assert client.get("/api/account/session").get_json()["authenticated_account"] is False
    assert other.get("/api/account/session").get_json()["authenticated_account"] is True
