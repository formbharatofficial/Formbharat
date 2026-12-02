"""Account export and delete APIs (no document bytes)."""

import importlib.util
from pathlib import Path

from app.testing_access import own_test_profiles, sign_in_test_client


def _load(monkeypatch, tmp_path):
    from app import accounts, application_tracker, document_vault, profile, vacancy, verified_profile

    db = tmp_path / "formbharat.db"
    storage = tmp_path / "documents"
    monkeypatch.setenv("FORMBHARAT_DATABASE_PATH", str(db))
    monkeypatch.setenv("FORMBHARAT_STORAGE_DIR", str(storage))
    for module in (vacancy, application_tracker, profile, verified_profile, accounts):
        if hasattr(module, "DB_PATH"):
            monkeypatch.setattr(module, "DB_PATH", db)
    monkeypatch.setattr(document_vault, "DB_PATH", str(db))
    monkeypatch.setattr(document_vault, "STORAGE_DIR", str(storage))

    spec = importlib.util.spec_from_file_location(
        "formbharat_account_delete_main",
        Path(__file__).resolve().parents[1] / "main.py",
    )
    loaded = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(loaded)
    loaded.app.config["TESTING"] = True
    loaded.app.secret_key = "account-delete-test"
    return loaded, db


def test_export_and_delete_require_login(monkeypatch, tmp_path):
    loaded, _db = _load(monkeypatch, tmp_path)
    client = loaded.app.test_client()
    exported = client.get("/api/account/export")
    assert exported.status_code == 401
    deleted = client.post("/api/account/delete", json={"confirm_delete": True})
    assert deleted.status_code == 401


def test_export_and_delete_for_signed_in_user(monkeypatch, tmp_path):
    from app.accounts import init_accounts, register_user

    loaded, db = _load(monkeypatch, tmp_path)
    init_accounts()
    user_id = register_user(
        "owner-delete@example.com",
        "Password1!",
        "Owner Delete",
        "9876543210",
    )
    own_test_profiles(db, profile_ids=(1,), user_id=user_id)
    client = sign_in_test_client(loaded.app.test_client(), user_id)

    exported = client.get("/api/account/export")
    assert exported.status_code == 200
    payload = exported.get_json()
    assert payload["success"] is True
    assert payload["export"]["user_id"] == user_id
    assert 1 in payload["export"]["owned_profile_slots"]
    assert "Document file bytes are not included" in payload["export"]["note"]

    refused = client.post("/api/account/delete", json={})
    assert refused.status_code == 400

    deleted = client.post("/api/account/delete", json={"confirm_delete": True})
    assert deleted.status_code == 200
    body = deleted.get_json()
    assert body["success"] is True
    assert body["deleted_user_id"] == user_id

    again = client.get("/api/account/export")
    assert again.status_code == 401
