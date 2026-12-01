"""Password reset stays closed until a real email channel exists."""

from flask import Flask

from app import accounts, profile
from app.request_guard import attach_csrf, install_request_guard


PASSWORD = "correct-horse1"


def _client(monkeypatch, tmp_path):
    database = tmp_path / "formbharat.db"
    monkeypatch.setenv("FORMBHARAT_DATABASE_PATH", str(database))
    monkeypatch.setattr(profile, "DB_PATH", database)
    app = Flask(__name__)
    app.config["TESTING"] = True
    app.secret_key = "test-secret-key"
    install_request_guard(app)
    accounts.register_account_routes(app)
    return attach_csrf(app.test_client())


def test_reset_does_not_change_a_password_even_with_csrf(monkeypatch, tmp_path):
    client = _client(monkeypatch, tmp_path)
    client.post("/api/account/register", json={
        "email": "owner@example.com",
        "password": PASSWORD,
    })

    page = client.get("/account/reset")
    body = page.get_data(as_text=True)
    posted = client.post("/account/reset", data={
        "email": "owner@example.com",
        "password": "replacement-secret",
        "confirm_password": "replacement-secret",
    })

    assert page.status_code == 200
    assert "पासवर्ड रीसेट अभी बंद है" in body
    assert 'name="password"' not in body
    assert posted.status_code == 403
    assert accounts.authenticate("owner@example.com", PASSWORD) is not None
    assert accounts.authenticate("owner@example.com", "replacement-secret") is None


def test_reset_without_csrf_is_rejected_and_direct_call_writes_nothing(monkeypatch, tmp_path):
    client = _client(monkeypatch, tmp_path)
    client.post("/api/account/register", json={
        "email": "owner@example.com",
        "password": PASSWORD,
    })
    bare = client.application.test_client()

    denied = bare.post("/account/reset", data={
        "email": "owner@example.com",
        "password": "replacement-secret",
        "confirm_password": "replacement-secret",
    })
    try:
        accounts.reset_password("owner@example.com", "replacement-secret")
        changed = True
    except ValueError as error:
        changed = False
        assert "held" in str(error)

    assert denied.status_code == 403
    assert denied.get_json()["error"] == "csrf token is required"
    assert changed is False
    assert accounts.authenticate("owner@example.com", PASSWORD) is not None
