import importlib.util
import sqlite3
from pathlib import Path

import app.application_tracker as tracker
import app.vacancy as vacancy
from app import profile


def _load_app():
    spec = importlib.util.spec_from_file_location(
        "formbharat_main_for_application_api_test",
        Path(__file__).resolve().parents[1] / "main.py",
    )
    main = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(main)
    return main.app.test_client()


def _client(tmp_path, monkeypatch):
    from app import document_vault, verified_profile

    db = tmp_path / "applications.db"
    storage = tmp_path / "documents"
    monkeypatch.setenv("FORMBHARAT_DATABASE_PATH", str(db))
    monkeypatch.setenv("FORMBHARAT_STORAGE_DIR", str(storage))
    monkeypatch.setattr(tracker, "DB_PATH", db)
    monkeypatch.setattr(vacancy, "DB_PATH", db)
    monkeypatch.setattr(profile, "DB_PATH", db)
    monkeypatch.setattr(verified_profile, "DB_PATH", db)
    monkeypatch.setattr(document_vault, "DB_PATH", str(db))
    monkeypatch.setattr(document_vault, "STORAGE_DIR", str(storage))
    profile.save_profile({"name": "User One"}, 1)
    profile.save_profile({"name": "User Two"}, 2)
    vacancy.init_vacancy_db()
    vacancy_id = vacancy.create_vacancy(
        title="Tracked Vacancy",
        organization="Org",
        official_link="https://example.gov.in/tracked",
    )
    client = _load_app()
    connection = sqlite3.connect(db)
    try:
        connection.execute("UPDATE profile SET owner_user_id = 7 WHERE id = 1")
        connection.execute("UPDATE profile SET owner_user_id = 8 WHERE id = 2")
        connection.commit()
    finally:
        connection.close()
    from app.testing_access import bind_test_session
    with client.session_transaction() as session:
        bind_test_session(session, 7)
    return client, vacancy_id


def test_application_api_rejects_coerced_profile_ids(tmp_path, monkeypatch):
    client, _vacancy_id = _client(tmp_path, monkeypatch)

    for profile_id in (True, False, 1.9):
        response = client.post(
            "/api/applications",
            json={"profile_id": profile_id, "title": "Exam"},
        )
        assert response.status_code == 400
        body = response.get_json()
        assert body["success"] is False
        assert "profile_id" in body["error"]
        assert "integer" in body["error"]

    created = client.post(
        "/api/applications",
        json={"profile_id": 1, "title": "Valid Integer Profile"},
    )
    assert created.status_code == 201
    assert created.get_json()["application"]["profile_id"] == 1
    assert created.get_json()["application"]["title"] == "Valid Integer Profile"


def test_application_api_rejects_missing_json_invalid_profile_and_unknown_records(
    tmp_path, monkeypatch
):
    client, vacancy_id = _client(tmp_path, monkeypatch)

    missing = client.post(
        "/api/applications",
        data="not-json",
        content_type="application/json",
    )
    assert missing.status_code == 400
    assert missing.get_json()["success"] is False
    assert missing.get_json()["error"] == "Invalid or missing JSON data"

    invalid_profile = client.post(
        "/api/applications",
        json={"profile_id": 4, "title": "Exam"},
    )
    assert invalid_profile.status_code == 400
    assert invalid_profile.get_json()["success"] is False
    assert "profile_id" in invalid_profile.get_json()["error"]

    unknown_vacancy = client.post(
        "/api/applications",
        json={"profile_id": 1, "title": "Exam", "vacancy_id": 999999999},
    )
    assert unknown_vacancy.status_code == 404
    assert unknown_vacancy.get_json() == {
        "success": False,
        "error": "Vacancy not found",
    }

    unknown = client.get("/api/applications/1/999999999")
    assert unknown.status_code == 404
    assert unknown.get_json() == {
        "success": False,
        "error": "Application not found",
    }
    assert vacancy_id


def test_application_api_creates_lists_filters_and_isolates_profiles(
    tmp_path, monkeypatch
):
    client, vacancy_id = _client(tmp_path, monkeypatch)

    created = client.post(
        "/api/applications",
        json={
            "profile_id": 1,
            "title": "SSC CGL",
            "organization": "SSC",
            "vacancy_id": vacancy_id,
        },
    )
    assert created.status_code == 201
    body = created.get_json()
    assert body["success"] is True
    application = body["application"]
    assert application["profile_id"] == 1
    assert application["title"] == "SSC CGL"
    assert application["vacancy_id"] == vacancy_id
    assert application["status"] == "draft"
    application_id = application["id"]

    rejected = client.post(
        "/api/applications",
        json={"profile_id": 1, "title": "Submitted Exam", "status": "submitted"},
    )
    assert rejected.status_code == 400
    assert "personally submitted" in rejected.get_json()["error"]
    opened = client.post(
        "/api/applications",
        json={"profile_id": 1, "title": "Submitted Exam"},
    )
    opened_id = opened.get_json()["application"]["id"]
    confirmed = client.put(
        f"/api/applications/1/{opened_id}",
        json={"confirm_submission": True},
    )
    assert confirmed.status_code == 200
    assert confirmed.get_json()["application"]["status"] == "submitted"
    client.post(
        "/api/applications",
        json={"profile_id": 2, "title": "Other Profile Exam"},
    )

    listed = client.get("/api/applications/1")
    assert listed.status_code == 200
    assert listed.get_json()["authenticated_account"] is True
    assert listed.get_json()["access"] == "account"
    listed_items = listed.get_json()["applications"]
    titles = [item["title"] for item in listed_items]
    assert titles == ["Submitted Exam", "SSC CGL"]
    tracked = next(item for item in listed_items if item["title"] == "SSC CGL")
    assert tracked["official_link"] == "https://example.gov.in/tracked"
    assert tracked["deadline"] == ""
    assert all(item["profile_id"] == 1 for item in listed.get_json()["applications"])

    filtered = client.get("/api/applications/1?status=submitted")
    assert filtered.status_code == 200
    filtered_items = filtered.get_json()["applications"]
    assert [item["title"] for item in filtered_items] == ["Submitted Exam"]

    other = client.get(f"/api/applications/2/{application_id}")
    assert other.status_code == 403

    other_history = client.get(f"/api/applications/2/{application_id}/history")
    assert other_history.status_code == 403

    other_update = client.put(
        f"/api/applications/2/{application_id}",
        json={"status": "withdrawn"},
    )
    assert other_update.status_code == 403
    assert client.get(
        f"/api/applications/1/{application_id}"
    ).get_json()["application"]["status"] == "draft"


def test_anonymous_application_read_and_write_are_rejected(tmp_path, monkeypatch):
    client, _vacancy_id = _client(tmp_path, monkeypatch)
    anonymous = client.application.test_client()
    created = anonymous.post("/api/applications", json={"profile_id": 1, "title": "No access"})
    listed = anonymous.get("/api/applications/1")
    assert created.status_code == 403
    assert listed.status_code == 403


def test_application_api_status_update_is_stored_in_history(tmp_path, monkeypatch):
    client, _vacancy_id = _client(tmp_path, monkeypatch)

    created = client.post(
        "/api/applications",
        json={"profile_id": 1, "title": "Railway Exam"},
    )
    application_id = created.get_json()["application"]["id"]

    invalid = client.put(
        f"/api/applications/1/{application_id}",
        json={"status": "notified"},
    )
    assert invalid.status_code == 400
    assert invalid.get_json()["success"] is False

    updated = client.put(
        f"/api/applications/1/{application_id}",
        json={"status": "in_progress", "note": "Started filling"},
    )
    assert updated.status_code == 200
    assert updated.get_json()["application"]["status"] == "in_progress"

    history = client.get(f"/api/applications/1/{application_id}/history")
    assert history.status_code == 200
    entries = history.get_json()["history"]
    assert [entry["status"] for entry in entries] == ["draft", "in_progress"]
    assert entries[1]["note"] == "Started filling"
