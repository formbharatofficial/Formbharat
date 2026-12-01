import os

from app.eligibility import assess_eligibility
from app.access_boundary import slot_access
from app.document_encryption import encryption_status


def test_free_text_eligibility_stays_unknown():
    result = assess_eligibility(
        {"eligibility": "Graduate", "title": "Clerk"},
        {"category": "OBC"},
    )

    assert result["status"] == "unknown"
    assert result["checks"] == []
    assert "free-text" in result["reason"]


def test_explicit_criteria_compare_only_supplied_fields():
    vacancy = {
        "criteria": [
            {"field": "category", "equals": "OBC"},
            {"field": "state", "equals": "UP"},
        ]
    }

    met = assess_eligibility(
        vacancy,
        {"category": "obc", "state": "UP"},
    )
    missing = assess_eligibility(vacancy, {"category": "OBC"})
    unmet = assess_eligibility(
        vacancy,
        {"category": "SC", "state": "UP"},
    )

    assert met["status"] == "met"
    assert missing["status"] == "unknown"
    assert unmet["status"] == "not_met"
    assert unmet["checks"][0] == {"field": "category", "status": "not_met"}


def test_structured_age_and_qualification_are_explicit():
    vacancy = {
        "minimum_age": "18",
        "maximum_age": "30",
        "application_end": "2026-11-06",
        "qualification": "B.Sc",
        "eligibility": "Graduate",
        "age_relaxation": [{"category": "OBC", "years": 3}],
    }
    met = assess_eligibility(
        vacancy,
        {"dob": "2000-01-01", "graduation_degree": "B.Sc", "category": "OBC"},
    )
    too_old = assess_eligibility(
        vacancy,
        {"dob": "1990-01-01", "graduation_degree": "B.Sc", "category": "General"},
    )
    relaxed = assess_eligibility(
        vacancy,
        {"dob": "1994-01-01", "graduation_degree": "B.Sc", "category": "OBC"},
    )
    missing = assess_eligibility(vacancy, {"category": "OBC"})
    free_text = assess_eligibility(
        {"eligibility": "Graduate"},
        {"graduation_degree": "Graduate"},
    )

    assert met["status"] == "met"
    assert too_old["status"] == "not_met"
    assert relaxed["status"] == "met"
    assert missing["status"] == "unknown"
    assert free_text["status"] == "unknown"


def test_category_relaxation_needs_a_verified_category_and_rule():
    vacancy = {
        "maximum_age": "30",
        "application_end": "2026-11-06",
        "age_relaxation": [{"category": "SC", "years": 5}],
    }
    unknown = assess_eligibility(vacancy, {"dob": "1992-01-01"})
    unmet = assess_eligibility(
        vacancy,
        {"dob": "1992-01-01", "category": "OBC"},
    )
    assert unknown["status"] == "unknown"
    assert unmet["status"] == "not_met"


def test_unclear_criterion_is_unknown():
    result = assess_eligibility(
        {"criteria": [{"field": "category"}]},
        {"category": "OBC"},
    )

    assert result["status"] == "unknown"
    assert result["reason"] == "a criterion is not explicit"


def test_slots_are_not_accounts_and_files_are_not_encrypted(monkeypatch):
    monkeypatch.delenv("FORMBHARAT_DOCUMENT_KEY", raising=False)
    monkeypatch.delenv("FORMBHARAT_REQUIRE_DOCUMENT_ENCRYPTION", raising=False)
    access = slot_access()
    storage = encryption_status()

    assert access["authenticated_account"] is False
    assert access["access"] == "profile_slot"
    assert storage["enabled"] is False
    assert storage["existing_files"] == "unchanged"


def test_eligibility_and_access_routes_do_not_invent_a_decision(
    monkeypatch, tmp_path
):
    import importlib.util
    from pathlib import Path

    from app import application_tracker, document_vault, profile, vacancy, verified_profile
    import sqlite3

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
    monkeypatch.delenv("FORMBHARAT_DOCUMENT_KEY", raising=False)
    monkeypatch.delenv("FORMBHARAT_REQUIRE_DOCUMENT_ENCRYPTION", raising=False)
    isolated_env = tmp_path / "empty.env"
    isolated_env.write_text("", encoding="utf-8")
    from app import runtime_config
    original_load = runtime_config.load_env_file

    def _load_isolated(path=None):
        original_load(isolated_env)

    monkeypatch.setattr(runtime_config, "load_env_file", _load_isolated)
    vacancy.init_vacancy_db()
    vacancy_id = vacancy.create_vacancy(
        title="Clerk",
        organization="Board",
        eligibility="Graduate",
        official_link="https://example.gov.in/clerk",
    )
    profile.save_profile({}, 1)
    connection = sqlite3.connect(db)
    try:
        connection.execute("UPDATE profile SET owner_user_id = 55 WHERE id = 1")
        connection.commit()
    finally:
        connection.close()

    spec = importlib.util.spec_from_file_location(
        "formbharat_eligibility_main",
        Path(__file__).resolve().parents[1] / "main.py",
    )
    loaded = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(loaded)
    client = loaded.app.test_client()
    from app.testing_access import bind_test_session
    with client.session_transaction() as session:
        bind_test_session(session, 55)

    access = client.get("/api/access")
    decision = client.get(f"/api/vacancies/{vacancy_id}/eligibility?profile_id=1")

    assert "FORMBHARAT_DOCUMENT_KEY" not in os.environ
    assert "FORMBHARAT_REQUIRE_DOCUMENT_ENCRYPTION" not in os.environ
    assert access.status_code == 200
    assert access.get_json()["authenticated_account"] is True
    assert access.get_json()["documents"]["enabled"] is False
    assert decision.status_code == 200
    assert decision.get_json()["status"] == "unknown"
    assert decision.get_json()["authenticated_account"] is True
