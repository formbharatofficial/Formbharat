"""Minimum Working FormBharat Agent tests — no live network, no secrets."""

from app.formbharat_agent import FormBharatAgent, PROTECTED_ACTIONS
from app.model_provider import NullModelProvider


class _FakeProvider:
    name = "fake"

    def __init__(self, text='{"profile_key":"full_name"}'):
        self._text = text
        self.calls = 0
        self.last_error = ""

    def available(self):
        return True

    def complete(self, prompt, model=None, timeout=20):
        self.calls += 1
        return self._text


def test_status_reports_provider_and_safety():
    agent = FormBharatAgent(provider=NullModelProvider())
    result = agent.run("status")
    assert result["success"] is True
    assert result["data"]["provider"] == "null"
    assert result["data"]["provider_available"] is False
    assert result["data"]["safety"] == "python_authoritative"
    assert "otp" in result["data"]["protected_actions"]


def test_protected_goals_are_rejected():
    agent = FormBharatAgent(provider=NullModelProvider())
    for goal in sorted(PROTECTED_ACTIONS):
        result = agent.run(goal)
        assert result["success"] is False
        assert result["code"] == "user_controlled"


def test_unknown_goal_is_rejected():
    agent = FormBharatAgent(provider=NullModelProvider())
    result = agent.run("hack_the_portal")
    assert result["success"] is False
    assert result["code"] == "unknown_goal"


def test_plan_page_uses_existing_form_workflow_without_inventing():
    agent = FormBharatAgent(provider=NullModelProvider())
    observation = {
        "url": "https://example.test/form",
        "title": "Demo form",
        "fields": [
            {
                "kind": "input",
                "type": "text",
                "label": "Full Name",
                "name": "full_name",
                "id": "full_name",
            }
        ],
        "evidence": {"read": True, "protected": False, "reasons": []},
    }
    profile = {"full_name": "Test User"}
    result = agent.run("plan_page", observation=observation, profile=profile)
    assert result["success"] is True
    plan = result["data"]["plan"]
    assert isinstance(plan, dict)
    assert result["data"]["provider_used"] is False
    # Missing mapping must not invent unrelated secrets.
    fills = plan.get("fills") or []
    for fill in fills:
        assert fill.get("value") != "invented"


def test_plan_page_hands_off_on_protected_otp_field():
    agent = FormBharatAgent(provider=NullModelProvider())
    observation = {
        "url": "https://example.test/otp",
        "title": "Enter OTP",
        "fields": [
            {
                "kind": "input",
                "type": "text",
                "label": "OTP",
                "name": "otp",
                "id": "otp",
            }
        ],
        "evidence": {
            "read": True,
            "protected": True,
            "reasons": ["otp"],
            "challenge": True,
        },
    }
    result = agent.run("plan_page", observation=observation, profile={"full_name": "X"})
    assert result["success"] is True
    assert result["data"]["user_handoff"] is True or result["data"]["stop"]


def test_complete_fails_cleanly_without_model():
    agent = FormBharatAgent(provider=NullModelProvider())
    result = agent.run("complete", prompt="hello")
    assert result["success"] is False
    assert result["code"] == "no_model"


def test_complete_uses_provider_when_available():
    provider = _FakeProvider(text="ok-json")
    agent = FormBharatAgent(provider=provider)
    result = agent.run("complete", prompt="summarize")
    assert result["success"] is True
    assert result["data"]["text"] == "ok-json"
    assert provider.calls == 1
    assert agent.usage["model_calls"] == 1


def test_autofill_requires_wiring():
    agent = FormBharatAgent(provider=NullModelProvider())
    result = agent.run("autofill", profile_id=1, url="http://127.0.0.1/test")
    assert result["success"] is False
    assert result["code"] == "wiring_required"


def test_fill_application_requires_same_wiring():
    agent = FormBharatAgent(provider=NullModelProvider())
    result = agent.run("fill_application", profile_id=1, url="http://127.0.0.1/test")
    assert result["success"] is False
    assert result["code"] == "wiring_required"
    assert result["goal"] == "fill_application"


def test_understand_form_falls_back_to_plan_page_summary():
    agent = FormBharatAgent(provider=NullModelProvider())
    observation = {
        "url": "https://example.test/form",
        "title": "Demo form",
        "fields": [
            {
                "kind": "input",
                "type": "text",
                "label": "Full Name",
                "name": "full_name",
                "id": "full_name",
            }
        ],
        "evidence": {"read": True, "protected": False, "reasons": []},
    }
    result = agent.run("understand_form", observation=observation, profile_id=1)
    assert result["success"] is True
    assert result["goal"] == "understand_form"
    assert result["data"]["source"] in {"plan_page", "page_intelligence"}
    if result["data"]["source"] == "plan_page":
        assert result["data"]["summary"]["field_count"] == 1


def test_prepare_application_reports_bundle_without_pii(monkeypatch):
    agent = FormBharatAgent(provider=NullModelProvider())
    monkeypatch.setattr(
        agent,
        "_verified_profile",
        lambda profile_id: {"full_name": "Secret Name", "email": "x@example.test"},
    )
    monkeypatch.setattr(
        "app.document_vault.verified_documents_for_profile",
        lambda profile_id: [{"id": 1}, {"id": 2}],
        raising=False,
    )
    result = agent.run("prepare_application", profile_id=7)
    assert result["success"] is True
    data = result["data"]
    assert data["profile_id"] == 7
    assert data["document_count"] == 2
    assert data["ready"] is True
    assert "Secret Name" not in str(data)
    assert "x@example.test" not in str(data)
    assert "full_name" in data["profile_keys"]


def test_verify_application_counts_without_inventing():
    agent = FormBharatAgent(provider=NullModelProvider())
    observation = {
        "url": "https://example.test/form",
        "fields": [
            {
                "kind": "input",
                "type": "text",
                "label": "Full Name",
                "id": "full_name",
                "name": "full_name",
                "value": "Ada Lovelace",
            },
            {
                "kind": "input",
                "type": "email",
                "label": "Email",
                "id": "email",
                "name": "email",
                "value": "ada@example.test",
            },
            {
                "kind": "input",
                "type": "text",
                "label": "City",
                "id": "city",
                "name": "city",
                "value": "Pune",
            },
        ],
    }
    result = agent.run(
        "verify_application",
        observation=observation,
        profile_id=1,
        expected_fills={
            "full_name": {"value": "Ada Lovelace", "profile_key": "name"},
            "email": {"value": "wrong@example.test", "profile_key": "email"},
        },
    )
    assert result["success"] is True
    data = result["data"]
    assert data["verified"] == 1
    assert data["mismatched"] == 1
    assert data["skipped"] == 1
    # Counts only — no invented fill values.
    assert set(data.keys()) >= {"verified", "mismatched", "skipped", "profile_id"}


def test_check_eligibility_requires_verified_profile(monkeypatch):
    agent = FormBharatAgent(provider=NullModelProvider())

    monkeypatch.setattr(
        "app.vacancy.get_vacancy",
        lambda vacancy_id: {
            "id": vacancy_id,
            "title": "Demo",
            "min_age": 18,
            "max_age": 30,
        },
    )
    monkeypatch.setattr(agent, "_verified_profile", lambda profile_id: None)
    result = agent.run("check_eligibility", vacancy_id=1, profile_id=1)
    assert result["success"] is False
    assert result["code"] == "profile_required"


def test_create_application_rejects_submitted_status():
    agent = FormBharatAgent(provider=NullModelProvider())
    result = agent.run(
        "create_application",
        profile_id=1,
        title="Demo",
        status="submitted",
    )
    assert result["success"] is False
    assert result["code"] == "user_controlled"


def _load_app(monkeypatch, tmp_path):
    import importlib.util
    from pathlib import Path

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
        "formbharat_main_for_agent_test",
        Path(__file__).resolve().parents[1] / "main.py",
    )
    main = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(main)
    return main.app


def test_agent_api_status_route(monkeypatch, tmp_path):
    client = _load_app(monkeypatch, tmp_path).test_client()
    response = client.get("/api/agent")
    assert response.status_code == 200
    payload = response.get_json()
    assert payload["success"] is True
    assert payload["goal"] == "status"
    assert payload["data"]["safety"] == "python_authoritative"


def test_agent_api_rejects_otp_goal(monkeypatch, tmp_path):
    client = _load_app(monkeypatch, tmp_path).test_client()
    response = client.post("/api/agent", json={"goal": "otp"})
    assert response.status_code == 403
    payload = response.get_json()
    assert payload["success"] is False
    assert payload["code"] == "user_controlled"
