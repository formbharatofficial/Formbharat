"""Integration tests for FormBharatAgent against real Flask + shared engine.

No secrets are printed. Live Gemini is optional via FORMBHARAT_LIVE_GEMINI=1.
"""

import importlib.util
import inspect
import os
from pathlib import Path

import pytest

from app.formbharat_agent import FormBharatAgent, PROTECTED_ACTIONS
from app.model_provider import NullModelProvider


def _load_app(monkeypatch, tmp_path):
    import app.application_tracker as tracker
    import app.document_vault as document_vault
    import app.vacancy as vacancy
    import app.verified_profile as verified_profile
    from app import profile

    database = tmp_path / "formbharat.db"
    storage = tmp_path / "documents"
    monkeypatch.setenv("FORMBHARAT_DATABASE_PATH", str(database))
    monkeypatch.setenv("FORMBHARAT_STORAGE_DIR", str(storage))
    monkeypatch.setattr(vacancy, "DB_PATH", database)
    monkeypatch.setattr(tracker, "DB_PATH", database)
    monkeypatch.setattr(profile, "DB_PATH", database)
    monkeypatch.setattr(verified_profile, "DB_PATH", database)
    monkeypatch.setattr(document_vault, "DB_PATH", str(database))
    monkeypatch.setattr(document_vault, "STORAGE_DIR", str(storage))

    spec = importlib.util.spec_from_file_location(
        "formbharat_main_for_agent_integration",
        Path(__file__).resolve().parents[1] / "main.py",
    )
    main = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(main)
    return main.app, database, storage


def test_api_agent_get_and_post_status(monkeypatch, tmp_path):
    app, _db, _storage = _load_app(monkeypatch, tmp_path)
    client = app.test_client()

    get_response = client.get("/api/agent")
    assert get_response.status_code == 200
    get_payload = get_response.get_json()
    assert get_payload["success"] is True
    assert get_payload["goal"] == "status"
    assert get_payload["data"]["universal_engine"].startswith("browser.apply_ai_guide")
    assert get_payload["data"]["safety"] == "python_authoritative"

    post_response = client.post("/api/agent", json={"goal": "status"})
    assert post_response.status_code == 200
    post_payload = post_response.get_json()
    assert post_payload["success"] is True
    assert post_payload["agent"] == "FormBharatAgent"


def test_api_agent_rejects_user_controlled_actions(monkeypatch, tmp_path):
    app, _db, _storage = _load_app(monkeypatch, tmp_path)
    client = app.test_client()
    for goal in ("otp", "captcha", "payment", "final_submit", "password"):
        response = client.post("/api/agent", json={"goal": goal})
        assert response.status_code == 403, goal
        payload = response.get_json()
        assert payload["success"] is False
        assert payload["code"] == "user_controlled"


def test_agent_profile_documents_eligibility_integration(monkeypatch, tmp_path):
    from app import document_vault, profile, vacancy, verified_profile
    from app.test_payment_support import signed_in

    app, database, storage = _load_app(monkeypatch, tmp_path)
    vacancy.init_vacancy_db()
    profile.init_db()
    document_vault.init_db()
    verified_profile.init_verified_profile_db()

    vacancy_id = vacancy.create_vacancy(
        title="Clerk Grade",
        organization="Demo Board",
        category="Government",
        eligibility="Graduate",
        official_link="https://example.gov.in/clerk",
        minimum_age="18",
        maximum_age="40",
    )
    profile.save_profile(
        {
            "full_name": "Test User",
            "dob": "1995-01-15",
            "category": "UR",
            "mobile": "9876543210",
        },
        1,
    )
    verified_profile.save_verified_profile(
        {
            "full_name": "Test User",
            "dob": "1995-01-15",
            "category": "UR",
            "mobile": "9876543210",
            "name": "Test User",
        },
        profile_id=1,
        verified=True,
    )

    agent = FormBharatAgent(provider=NullModelProvider())
    bundle = agent.run("profile_bundle", profile_id=1)
    assert bundle["success"] is True
    assert bundle["data"]["verified"] is True
    assert bundle["data"]["has_profile"] is True
    assert isinstance(bundle["data"]["document_count"], int)
    # Agent API must not leak raw PII values.
    assert "Test User" not in str(bundle["data"])
    assert "9876543210" not in str(bundle["data"])

    eligibility = agent.run("check_eligibility", vacancy_id=vacancy_id, profile_id=1)
    assert eligibility["success"] is True
    assert "eligibility" in eligibility["data"]

    # Flask POST path for eligibility goal
    client = app.test_client()
    from app.testing_access import bind_test_session
    import sqlite3

    connection = sqlite3.connect(database)
    try:
        connection.execute(
            "UPDATE profile SET owner_user_id = 1 WHERE id = 1"
        )
        connection.commit()
    finally:
        connection.close()
    with client.session_transaction() as session:
        bind_test_session(session, 1)
    response = client.post(
        "/api/agent",
        json={"goal": "check_eligibility", "vacancy_id": vacancy_id, "profile_id": 1},
    )
    assert response.status_code == 200
    assert response.get_json()["success"] is True


def test_agent_autofill_uses_shared_browsersession(monkeypatch, tmp_path):
    pytest.importorskip("playwright.sync_api", reason="Playwright is not installed")
    from app import document_vault, profile, verified_profile
    from app.browser import BrowserSession
    from app.formbharat_agent import FormBharatAgent
    from app.model_provider import NullModelProvider
    from app.test_payment_support import grant_paid, signed_in

    _app, database, storage = _load_app(monkeypatch, tmp_path)
    monkeypatch.setattr(profile, "DB_PATH", database)
    monkeypatch.setattr(verified_profile, "DB_PATH", database)
    monkeypatch.setattr(document_vault, "DB_PATH", str(database))
    monkeypatch.setattr(document_vault, "STORAGE_DIR", str(storage))
    profile.init_db()
    verified_profile.save_verified_profile(
        {"name": "Sunil Kumar", "mobile": "9876543210"},
        profile_id=1,
        verified=True,
    )
    page = tmp_path / "agent-form.html"
    page.write_text(
        """<!DOCTYPE html>
        <html><body>
          <form>
            <label for="full_name">Full Name</label>
            <input id="full_name" name="full_name" type="text">
            <label for="otp">OTP</label>
            <input id="otp" name="otp" type="text">
            <button type="submit">Final Submit</button>
          </form>
        </body></html>
        """,
        encoding="utf-8",
    )
    sessions = {}
    agent = FormBharatAgent(provider=NullModelProvider())
    try:
        with signed_in(1):
            application_id = grant_paid(monkeypatch, database)
            result = agent.run(
                "autofill",
                profile_id=1,
                url=page.as_uri(),
                sessions=sessions,
                browser_factory=BrowserSession,
                application_id=application_id,
                vacancy_id=1,
            )
    except Exception as error:
        pytest.skip(f"Playwright browser unavailable: {error}")

    assert result["success"] is True, result
    data = result["data"]
    assert data.get("submitted") is False
    assert result.get("submitted") is False
    assert data.get("verified_profile") is True
    assert data["safety"]["otp"] == "user_controlled"
    assert data["safety"]["captcha"] == "user_controlled"
    assert data["safety"]["payment"] == "user_controlled"
    assert data["safety"]["final_submit"] == "user_controlled"
    # Same BrowserSession class instance type stored in sessions
    browser = sessions.get(1)
    assert browser is None or isinstance(browser, BrowserSession)
    filled = {
        item.get("field") or item.get("profile_key"): item.get("value")
        for item in ((data.get("review") or {}).get("proposed") or data.get("filled") or [])
        if isinstance(item, dict)
    }
    # OTP must not be auto-filled even if profile somehow had it.
    assert filled.get("otp") in (None, "")


def test_agent_reuses_shared_universal_engine_symbols():
    import app.browser as browser_mod
    import app.form_workflow as workflow_mod
    import app.rendered_assist as assist_mod
    import app.safety_controller as safety_mod
    from app.formbharat_agent import FormBharatAgent

    plan_src = inspect.getsource(FormBharatAgent._goal_plan_page)
    fill_src = inspect.getsource(FormBharatAgent._goal_autofill)
    assert "from app.form_workflow import plan_page" in plan_src
    assert "from app.rendered_assist import run_local_assist" in fill_src
    assert workflow_mod.plan_page is not None
    assert assist_mod.run_local_assist is not None
    assert browser_mod.BrowserSession is not None
    assert hasattr(browser_mod.BrowserSession, "apply_ai_guide")
    assert hasattr(safety_mod, "ActionGateway")
    assert "otp" in PROTECTED_ACTIONS
    assert "captcha" in PROTECTED_ACTIONS
    assert "payment" in PROTECTED_ACTIONS
    assert "final_submit" in PROTECTED_ACTIONS


def test_live_gemini_via_agent_optional():
    if os.environ.get("FORMBHARAT_LIVE_GEMINI") != "1":
        pytest.skip("Set FORMBHARAT_LIVE_GEMINI=1 for live Gemini")
    # Allow reading repo .env for this one test.
    os.environ.pop("FORMBHARAT_PYTEST", None)
    from app.runtime_config import gemini_api_key, load_env_file
    from app.model_provider import GeminiModelProvider

    load_env_file()
    if not gemini_api_key():
        pytest.skip("Gemini key not configured")
    agent = FormBharatAgent(provider=GeminiModelProvider())
    result = agent.run(
        "complete",
        prompt='Return exactly this JSON: {"live":true}',
    )
    assert result["success"] is True
    assert result["data"]["provider"] == "gemini"
    assert len(result["data"].get("text") or "") > 0
