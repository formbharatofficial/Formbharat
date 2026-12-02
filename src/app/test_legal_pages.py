"""Privacy / Terms routes and registration links."""

import importlib.util
from pathlib import Path


def _load_app(monkeypatch, tmp_path):
    from app import application_tracker, document_vault, profile, vacancy, verified_profile

    db = tmp_path / "formbharat.db"
    storage = tmp_path / "documents"
    monkeypatch.setenv("FORMBHARAT_DATABASE_PATH", str(db))
    monkeypatch.setenv("FORMBHARAT_STORAGE_DIR", str(storage))
    monkeypatch.setattr(vacancy, "DB_PATH", db)
    monkeypatch.setattr(application_tracker, "DB_PATH", db)
    monkeypatch.setattr(profile, "DB_PATH", db)
    monkeypatch.setattr(verified_profile, "DB_PATH", db)
    monkeypatch.setattr(document_vault, "DB_PATH", str(db))
    monkeypatch.setattr(document_vault, "STORAGE_DIR", str(storage))

    spec = importlib.util.spec_from_file_location(
        "formbharat_legal_main",
        Path(__file__).resolve().parents[1] / "main.py",
    )
    loaded = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(loaded)
    loaded.app.config["TESTING"] = True
    loaded.app.secret_key = "legal-pages-test"
    return loaded.app.test_client()


def test_privacy_and_terms_pages_render(monkeypatch, tmp_path):
    client = _load_app(monkeypatch, tmp_path)
    privacy = client.get("/privacy")
    terms = client.get("/terms")
    assert privacy.status_code == 200
    assert terms.status_code == 200
    assert b"Privacy Policy" in privacy.data
    assert b"Terms of Use" in terms.data
    assert b"counsel" in privacy.data.lower()


def test_register_page_links_legal_routes(monkeypatch, tmp_path):
    client = _load_app(monkeypatch, tmp_path)
    response = client.get("/account/register")
    assert response.status_code == 200
    body = response.data.decode("utf-8", errors="ignore")
    assert 'href="/terms"' in body
    assert 'href="/privacy"' in body


def test_home_page_links_privacy_and_terms(monkeypatch, tmp_path):
    client = _load_app(monkeypatch, tmp_path)
    home = client.get("/")
    assert home.status_code == 200
    body = home.data.decode("utf-8", errors="ignore")
    assert "/privacy" in body
    assert "/terms" in body
    assert "Saved Jobs" in body or "local/operator vacancy" in body
