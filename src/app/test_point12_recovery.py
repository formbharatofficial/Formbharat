import hashlib
import sqlite3
from datetime import datetime, timedelta, timezone
from io import BytesIO

from flask import Flask

from app import accounts, document_encryption, document_vault, profile
from app.form_attachments import attachment_permission
from app.ownership import SlotAccessError, assert_slot_access
from app.request_guard import attach_csrf, install_request_guard


PASSWORD = "correct-horse1"
NEW_PASSWORD = "replacement-secret"
PNG = b"\x89PNG\r\n\x1a\n"


class _Mailbox:
    def __init__(self):
        self.messages = []

    def send(self, message):
        self.messages.append(dict(message))


def _app(monkeypatch, tmp_path):
    database = tmp_path / "formbharat.db"
    monkeypatch.setenv("FORMBHARAT_DATABASE_PATH", str(database))
    monkeypatch.setattr(profile, "DB_PATH", database)
    monkeypatch.setattr(document_vault, "DB_PATH", str(database))
    monkeypatch.setattr(document_vault, "STORAGE_DIR", str(tmp_path / "documents"))
    monkeypatch.setattr(document_vault, "extract_text", lambda _path: "")
    app = Flask(__name__)
    app.config["TESTING"] = True
    app.secret_key = "point12-test"
    install_request_guard(app)
    accounts.register_account_routes(app)
    from app.profile_ui import register_profile_ui
    register_profile_ui(app)
    document_vault.register_document_vault(app)
    accounts.set_email_sender(None)
    accounts._clear_limits()
    monkeypatch.setenv("FORMBHARAT_DOCUMENT_KEY", "33" * 32)
    return app, database


def _client(monkeypatch, tmp_path):
    app, database = _app(monkeypatch, tmp_path)
    return attach_csrf(app.test_client()), database


def _register(client, email):
    response = client.post("/api/account/register", json={
        "email": email,
        "password": PASSWORD,
    })
    assert response.status_code == 200
    return response


def _verify(email):
    user_id = accounts.authenticate(email, PASSWORD)
    box = _Mailbox()
    accounts.set_email_sender(box.send)
    accounts.issue_email_verification(user_id)
    accounts.confirm_email_verification(box.messages[-1]["token"])
    return box


def test_verified_reset_is_single_use_and_hashed(monkeypatch, tmp_path):
    client, database = _client(monkeypatch, tmp_path)
    _register(client, "owner@example.com")
    box = _verify("owner@example.com")
    box.messages.clear()

    known = client.post("/api/account/reset/request", json={"email": "owner@example.com"})
    unknown = client.post("/api/account/reset/request", json={"email": "missing@example.com"})
    assert known.status_code == 200
    assert known.get_json() == unknown.get_json()
    assert "token" not in known.get_data(as_text=True)
    token = box.messages[-1]["token"]
    assert token not in known.get_data(as_text=True)

    connection = sqlite3.connect(database)
    try:
        stored = connection.execute(
            "SELECT token_hash, purpose FROM account_tokens WHERE purpose = 'reset'"
        ).fetchone()
        password_hash = connection.execute(
            "SELECT password_hash FROM users WHERE email = ?",
            ("owner@example.com",),
        ).fetchone()[0]
    finally:
        connection.close()
    assert stored[0] == hashlib.sha256(token.encode("utf-8")).hexdigest()
    assert token not in stored[0]
    assert PASSWORD not in password_hash

    bad = client.post("/api/account/reset/confirm", json={
        "token": "not-a-valid-reset-token",
        "password": NEW_PASSWORD,
    })
    assert bad.status_code == 400
    assert accounts.authenticate("owner@example.com", PASSWORD) is not None

    expired = sqlite3.connect(database)
    try:
        expired.execute(
            "UPDATE account_tokens SET expires_at = ? WHERE purpose = 'reset'",
            ((datetime.now(timezone.utc) - timedelta(minutes=1)).isoformat(),),
        )
        expired.commit()
    finally:
        expired.close()
    stale = client.post("/api/account/reset/confirm", json={
        "token": token,
        "password": NEW_PASSWORD,
    })
    assert stale.status_code == 400
    assert token not in stale.get_data(as_text=True)

    fresh = _verify("owner@example.com")
    fresh.messages.clear()
    other = attach_csrf(client.application.test_client())
    other.post("/api/account/login", json={"email": "owner@example.com", "password": PASSWORD})
    client.post("/api/account/reset/request", json={"email": "owner@example.com"})
    live = fresh.messages[-1]["token"]
    first = client.post("/api/account/reset/confirm", json={
        "token": live,
        "password": NEW_PASSWORD,
    })
    assert client.get("/api/account/session").get_json()["authenticated_account"] is False
    assert other.get("/api/account/session").get_json()["authenticated_account"] is False
    second = client.post("/api/account/reset/confirm", json={
        "token": live,
        "password": "another-secret",
    })
    assert first.status_code == 200
    assert second.status_code == 400
    assert accounts.authenticate("owner@example.com", NEW_PASSWORD) is not None
    assert accounts.authenticate("owner@example.com", "another-secret") is None
    assert accounts.authenticate("owner@example.com", PASSWORD) is None


def test_unverified_unknown_and_unconfigured_reset_stay_closed(monkeypatch, tmp_path):
    client, _database = _client(monkeypatch, tmp_path)
    _register(client, "owner@example.com")
    box = _Mailbox()
    accounts.set_email_sender(box.send)
    unverified = client.post("/api/account/reset/request", json={"email": "owner@example.com"})
    unknown = client.post("/api/account/reset/request", json={"email": "missing@example.com"})
    assert unverified.get_json() == unknown.get_json()
    assert box.messages == []
    assert accounts.authenticate("owner@example.com", PASSWORD) is not None

    accounts.set_email_sender(None)
    closed_known = client.post("/api/account/reset/request", json={"email": "owner@example.com"})
    closed_unknown = client.post("/api/account/reset/request", json={"email": "missing@example.com"})
    assert closed_known.status_code == 503
    assert closed_known.get_json() == closed_unknown.get_json()
    assert closed_known.get_json()["email_sent"] is False
    assert "token" not in closed_known.get_data(as_text=True)
    page = client.get("/account/reset")
    assert "पासवर्ड रीसेट अभी बंद है" in page.get_data(as_text=True)
    assert 'name="password"' not in page.get_data(as_text=True)


def test_reset_requests_are_rate_limited_without_a_different_body(monkeypatch, tmp_path):
    client, _database = _client(monkeypatch, tmp_path)
    accounts.set_email_sender(_Mailbox().send)
    accounts.RESET_REQUEST_LIMIT = 3
    bodies = []
    for _count in range(3):
        response = client.post("/api/account/reset/request", json={"email": "owner@example.com"})
        bodies.append(response.get_json())
        assert response.status_code == 200
    limited = client.post("/api/account/reset/request", json={"email": "owner@example.com"})
    other = client.post("/api/account/reset/request", json={"email": "missing@example.com"})
    assert bodies[0] == bodies[1] == bodies[2]
    assert limited.status_code == 429
    assert other.status_code == 200


def test_password_change_reset_logout_and_expiry_invalidate_sessions(monkeypatch, tmp_path):
    client, database = _client(monkeypatch, tmp_path)
    other = attach_csrf(client.application.test_client())
    _register(client, "owner@example.com")
    other.post("/api/account/login", json={"email": "owner@example.com", "password": PASSWORD})
    with client.session_transaction() as session:
        first_token = session["auth_token"]
    client.post("/api/account/login", json={"email": "owner@example.com", "password": PASSWORD})
    with client.session_transaction() as session:
        session["auth_token"] = first_token
    assert client.get("/api/account/session").get_json()["authenticated_account"] is False

    client.post("/api/account/login", json={"email": "owner@example.com", "password": PASSWORD})
    changed = client.post("/api/account/password", json={
        "current_password": PASSWORD,
        "new_password": NEW_PASSWORD,
    })
    assert changed.status_code == 200
    assert client.get("/api/account/session").get_json()["authenticated_account"] is False
    assert other.get("/api/account/session").get_json()["authenticated_account"] is False
    assert accounts.authenticate("owner@example.com", NEW_PASSWORD) is not None

    client.post("/api/account/login", json={
        "email": "owner@example.com",
        "password": NEW_PASSWORD,
    })
    with client.session_transaction() as session:
        current = session["auth_token"]
        user_id = session["user_id"]
    client.post("/api/account/logout")
    assert client.get("/api/account/session").get_json()["authenticated_account"] is False
    with client.session_transaction() as session:
        session["user_id"] = user_id
        session["auth_token"] = current
    assert client.get("/api/account/session").get_json()["authenticated_account"] is False

    client.post("/api/account/login", json={
        "email": "owner@example.com",
        "password": NEW_PASSWORD,
    })
    connection = sqlite3.connect(database)
    try:
        connection.execute(
            "UPDATE account_sessions SET expires_at = ?",
            ((datetime.now(timezone.utc) - timedelta(minutes=1)).isoformat(),),
        )
        connection.commit()
    finally:
        connection.close()
    assert client.get("/api/account/session").get_json()["authenticated_account"] is False

    cookie = client.post("/api/account/login", json={
        "email": "owner@example.com",
        "password": NEW_PASSWORD,
    }).headers.get("Set-Cookie", "")
    assert "HttpOnly" in cookie
    assert "SameSite=Strict" in cookie
    assert "Secure" not in cookie
    secure = client.post(
        "/api/account/login",
        json={"email": "owner@example.com", "password": NEW_PASSWORD},
        base_url="https://localhost",
    ).headers.get("Set-Cookie", "")
    assert "Secure" in secure
    assert "HttpOnly" in secure


def test_cross_user_profile_and_document_access_is_rejected(monkeypatch, tmp_path):
    client, database = _client(monkeypatch, tmp_path)
    _register(client, "a@example.com")
    other = attach_csrf(client.application.test_client())
    _register(other, "b@example.com")
    profile.save_profile({"name": "Person A"}, 1)
    profile.save_profile({"name": "Person B"}, 2)
    connection = sqlite3.connect(database)
    try:
        owner_a = connection.execute(
            "SELECT id FROM users WHERE email = ?",
            ("a@example.com",),
        ).fetchone()[0]
        owner_b = connection.execute(
            "SELECT id FROM users WHERE email = ?",
            ("b@example.com",),
        ).fetchone()[0]
        connection.execute("UPDATE profile SET owner_user_id = ? WHERE id = 1", (owner_a,))
        connection.execute("UPDATE profile SET owner_user_id = ? WHERE id = 2", (owner_b,))
        connection.commit()
    finally:
        connection.close()

    hidden = other.get("/api/profile/1")
    assert hidden.status_code == 403
    assert "Person A" not in hidden.get_data(as_text=True)
    changed = other.post("/api/profile/1", json={"name": "Stolen"})
    assert changed.status_code == 403
    assert profile.get_profile(1)["name"] == "Person A"

    token = client.get("/api/csrf").get_json()["token"]
    uploaded = client.post(
        "/api/documents/upload",
        data={
            "profile_id": "1",
            "doc_type": "identity",
            "file": (BytesIO(PNG + b"owner-file"), "identity.png"),
        },
        content_type="multipart/form-data",
        headers={"X-FormBharat-Token": token},
    )
    document_id = uploaded.get_json()["document_id"]
    denied_download = other.get(f"/api/documents/file/{document_id}?profile_id=1")
    denied_other_slot = other.get(f"/api/documents/file/{document_id}?profile_id=2")
    denied_delete = other.delete(f"/api/documents/{document_id}?profile_id=1")
    assert uploaded.status_code == 200
    assert denied_download.status_code == 403
    assert denied_other_slot.status_code == 404
    assert denied_delete.status_code == 403
    assert PNG + b"owner-file" not in denied_download.data
    assert client.get(f"/api/documents/file/{document_id}?profile_id=1").status_code == 200

    blocked = attachment_permission(
        {"label": "Identity", "name": "identity"},
        {"id": document_id, "verified": True, "profile_id": 2, "doc_type": "identity"},
        1,
        consent=True,
    )
    missing = attachment_permission(
        {"label": "Identity", "name": "identity"},
        {"id": document_id, "verified": True, "profile_id": 1, "doc_type": "identity"},
        1,
        consent=False,
    )
    assert blocked["allowed"] is False
    assert blocked["reason"] == "wrong_owner"
    assert missing["reason"] == "consent_required"
    with client.application.test_request_context("/"):
        from flask import session
        from app.testing_access import bind_test_session
        bind_test_session(session, owner_b)
        assert_slot_access(2)
        try:
            assert_slot_access(1)
        except SlotAccessError:
            pass
        else:
            raise AssertionError("another profile was opened")


def test_missing_and_lost_document_keys_do_not_fall_back_to_plaintext(monkeypatch, tmp_path):
    monkeypatch.setenv("FORMBHARAT_DOCUMENT_KEY", "11" * 32)
    stored = document_encryption.store_bytes(PNG + b"secret")
    path = tmp_path / "private.bin"
    path.write_bytes(stored)
    before = path.read_bytes()

    monkeypatch.delenv("FORMBHARAT_DOCUMENT_KEY", raising=False)
    missing = document_encryption.recovery_state(path)
    lost = document_encryption.recovery_state(path, permanent=True)
    try:
        document_encryption.read_bytes(path)
    except document_encryption.DocumentStorageError as error:
        assert "could not be read" in str(error)
        assert "11" not in str(error)
    else:
        raise AssertionError("missing key decrypted a file")
    assert missing["state"] == "key_temporarily_unavailable"
    assert lost["state"] == "key_permanently_lost"
    assert missing["plaintext_fallback"] is False
    assert lost["recoverable"] is False
    assert "11" * 32 not in document_encryption.key_backup_procedure()
    assert path.read_bytes() == before

    monkeypatch.setenv("FORMBHARAT_DOCUMENT_KEY", "22" * 32)
    damaged = bytearray(before)
    damaged[-1] ^= 1
    path.write_bytes(damaged)
    failed = document_encryption.recovery_state(path)
    try:
        document_encryption.read_bytes(path)
    except document_encryption.DocumentStorageError:
        pass
    else:
        raise AssertionError("damaged ciphertext was accepted")
    assert failed["state"] == "authentication_failed"
    assert failed["plaintext_fallback"] is False
    assert PNG not in path.read_bytes()
