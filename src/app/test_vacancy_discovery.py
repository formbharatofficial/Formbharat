import importlib.util
import json
import sqlite3
from pathlib import Path

import pytest

import app.vacancy as vacancy
from app.eligibility import assess_eligibility
from app.form_workflow import trusted_board_context
from app.vacancy_sources import get_source, source_for_url, trust_for_entry


def _prepare(monkeypatch, tmp_path):
    import app.application_tracker as tracker
    from app import profile

    database = tmp_path / "formbharat.db"
    monkeypatch.setenv("FORMBHARAT_DATABASE_PATH", str(database))
    monkeypatch.setattr(vacancy, "DB_PATH", database)
    monkeypatch.setattr(tracker, "DB_PATH", database)
    monkeypatch.setattr(profile, "DB_PATH", database)
    vacancy.init_vacancy_db()
    tracker.init_application_tracker_db()
    return database


def _app(monkeypatch, tmp_path, database):
    import app.application_tracker as tracker
    import app.document_vault as document_vault
    import app.verified_profile as verified_profile
    from app import profile

    storage = tmp_path / "documents"
    monkeypatch.setenv("FORMBHARAT_STORAGE_DIR", str(storage))
    monkeypatch.setattr(verified_profile, "DB_PATH", database)
    monkeypatch.setattr(document_vault, "DB_PATH", str(database))
    monkeypatch.setattr(document_vault, "STORAGE_DIR", str(storage))
    monkeypatch.setattr(profile, "DB_PATH", database)
    monkeypatch.setattr(tracker, "DB_PATH", database)
    spec = importlib.util.spec_from_file_location(
        "formbharat_main_for_discovery",
        Path(__file__).resolve().parents[1] / "main.py",
    )
    loaded = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(loaded)
    return loaded.app


def test_sources_do_not_treat_a_url_as_verified():
    assert get_source("ssc")["official_domain"] == "ssc.gov.in"
    assert get_source("not-a-board") is None
    assert source_for_url("https://jobs.example/ssc-copy") is None
    assert trust_for_entry("ssc", "https://ssc.gov.in/notice.pdf", curated=True) == "curated"
    assert trust_for_entry("ssc", "https://ssc.gov.in/notice.pdf", curated=False) == "unverified"
    assert trust_for_entry("unverified-copy", "https://ssc.gov.in/notice.pdf", curated=True) == "unverified"
    assert trust_for_entry("", "https://example.gov.in/notice", curated=True) == "unverified"


def test_old_vacancy_rows_migrate_without_losing_data(monkeypatch, tmp_path):
    database = _prepare(monkeypatch, tmp_path)
    connection = sqlite3.connect(database)
    connection.execute("DROP TABLE vacancies")
    connection.execute(
        """
        CREATE TABLE vacancies (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            title TEXT NOT NULL,
            organization TEXT NOT NULL,
            category TEXT,
            description TEXT,
            eligibility TEXT,
            application_start TEXT,
            application_end TEXT,
            exam_date TEXT,
            official_link TEXT NOT NULL,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        )
        """
    )
    connection.execute(
        """
        INSERT INTO vacancies (
            title, organization, category, description, eligibility,
            application_start, application_end, exam_date, official_link,
            created_at, updated_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            "Old Clerk", "Old Board", "SSC", "Kept", "Graduate",
            "2026-01-01", "2026-01-31", "", "https://ssc.gov.in/old.pdf",
            "2026-01-01T00:00:00+00:00", "2026-01-01T00:00:00+00:00",
        ),
    )
    connection.commit()
    connection.close()

    vacancy.init_vacancy_db()
    item = vacancy.get_vacancy(1)

    assert item["title"] == "Old Clerk"
    assert item["official_link"] == "https://ssc.gov.in/old.pdf"
    assert item["eligibility"] == "Graduate"
    assert item["post_name"] == ""
    assert item["total_vacancies"] == ""
    assert item["trust_status"] == "unverified"
    assert item["criteria"] == []
    assert item["registration_board"] == ""


def test_structured_fields_validate_and_keep_urls_distinct(monkeypatch, tmp_path):
    _prepare(monkeypatch, tmp_path)
    vacancy_id = vacancy.create_vacancy(
        title="Clerk",
        organization="Board",
        official_link="https://ssc.gov.in/clerk",
        post_name="Lower Division Clerk",
        total_vacancies="12",
        qualification="Graduate",
        minimum_age="18",
        maximum_age="27",
        age_relaxation=[{"category": "OBC", "years": 3}],
        application_fee="100",
        notification_url="https://ssc.gov.in/notice.pdf",
        application_url="https://ssc.gov.in/apply",
        registration_board="ssc",
        source_id="ssc",
    )
    item = vacancy.get_vacancy(vacancy_id)
    assert item["post_name"] == "Lower Division Clerk"
    assert item["total_vacancies"] == "12"
    assert item["age_relaxation"] == [{"category": "OBC", "years": 3}]
    assert item["trust_status"] == "unverified"
    assert item["registration_board"] == "ssc"
    with pytest.raises(ValueError):
        vacancy.create_vacancy(
            title="Same",
            organization="Board",
            official_link="https://ssc.gov.in/clerk-2",
            notification_url="https://ssc.gov.in/same",
            application_url="https://ssc.gov.in/same",
        )
    with pytest.raises(ValueError):
        vacancy.create_vacancy(
            title="Bad date",
            organization="Board",
            official_link="https://ssc.gov.in/bad",
            application_end="2026-13-40",
        )
    with pytest.raises(ValueError):
        vacancy.create_vacancy(
            title="Bad source",
            organization="Board",
            official_link="https://example.gov.in/copy",
            source_id="not-official",
        )
    with pytest.raises(ValueError):
        vacancy.create_vacancy(
            title="Claimed",
            organization="Board",
            official_link="https://ssc.gov.in/claimed",
            trust_status="verified",
        )


def test_duplicate_and_revised_notices_keep_history(monkeypatch, tmp_path):
    _prepare(monkeypatch, tmp_path)
    original = {
        "title": "Notice A",
        "organization": "Board",
        "official_link": "https://ssc.gov.in/shared.pdf",
        "application_end": "2026-12-01",
        "notice_id": "notice-a",
        "registration_board": "ssc",
        "source_id": "ssc",
    }
    first = vacancy.save_notice_version(original, curated=True)
    again = vacancy.save_notice_version(original, curated=True)
    assert first["action"] == "added"
    assert again == {"id": first["id"], "action": "skipped"}

    revised = dict(original)
    revised["title"] = "Notice A revised"
    revised["application_end"] = "2026-12-20"
    second = vacancy.save_notice_version(revised, curated=True)
    old = vacancy.get_vacancy(first["id"])
    new = vacancy.get_vacancy(second["id"])
    assert second["action"] == "revised"
    assert old["title"] == "Notice A"
    assert old["application_end"] == "2026-12-01"
    assert new["supersedes_id"] == str(first["id"])
    assert new["title"] == "Notice A revised"

    other = dict(original)
    other["notice_id"] = "notice-b"
    other["title"] = "Different notice"
    third = vacancy.save_notice_version(other, curated=True)
    assert third["action"] == "added"
    assert vacancy.get_vacancy(first["id"])["title"] == "Notice A"
    assert vacancy.get_vacancy(third["id"])["official_link"] == original["official_link"]

    missing = vacancy.save_notice_version({
        "title": "No id one",
        "organization": "Board",
        "official_link": "https://ssc.gov.in/no-id",
    })
    missing_again = vacancy.save_notice_version({
        "title": "No id two",
        "organization": "Board",
        "official_link": "https://ssc.gov.in/no-id",
    })
    assert missing["id"] != missing_again["id"]
    assert vacancy.get_vacancy(missing["id"])["title"] == "No id one"


def test_verification_requires_an_enabled_source_and_matching_url(monkeypatch, tmp_path):
    _prepare(monkeypatch, tmp_path)
    vacancy_id = vacancy.create_vacancy(
        title="SSC looking title",
        organization="Board",
        official_link="https://ssc.gov.in/real.pdf",
        registration_board="none",
        source_id="ssc",
    )
    with pytest.raises(ValueError):
        vacancy.mark_vacancy_verified(vacancy_id, "ssc", "")
    with pytest.raises(ValueError):
        vacancy.mark_vacancy_verified(vacancy_id, "not-a-source", "checked the notice")
    copy_id = vacancy.create_vacancy(
        title="Copied",
        organization="Board",
        official_link="https://jobs.example/copy",
        source_id="unverified-copy",
    )
    with pytest.raises(ValueError):
        vacancy.mark_vacancy_verified(copy_id, "ssc", "third party copy")
    verified = vacancy.mark_vacancy_verified(vacancy_id, "ssc", "checked the saved notice URL")
    assert verified["trust_status"] == "verified"
    assert verified["registration_board"] == "none"
    assert verified["source_id"] == "ssc"
    context = trusted_board_context(vacancy=verified)
    assert context["state"] == "skip"
    assert trusted_board_context(vacancy={"title": "RRB", "registration_board": "ssc"})["board"] == "ssc"
    assert trusted_board_context(vacancy={"title": "SSC", "registration_board": "rrb"})["board"] == "rrb"


def test_registration_boards_stay_explicit(monkeypatch, tmp_path):
    from app.board_registration import clear_extra_boards, register_board_definition

    _prepare(monkeypatch, tmp_path)
    ssc_id = vacancy.create_vacancy(
        title="RRB looking title",
        organization="Staff Selection Commission",
        official_link="https://ssc.gov.in/exam",
        registration_board="ssc",
    )
    assert vacancy.get_vacancy(ssc_id)["registration_board"] == "ssc"
    with pytest.raises(ValueError):
        vacancy.create_vacancy(
            title="Future",
            organization="Board",
            official_link="https://example.test/future",
            registration_board="ibps",
        )
    definition = {
        "board": "ibps",
        "record_type": "ibps_registration",
        "account_name_hi": "पंजीकरण",
        "account_name_en": "Registration",
        "board_name_hi": "आईबीपीएस",
        "board_name_en": "IBPS",
    }
    try:
        register_board_definition(definition)
        saved = vacancy.create_vacancy(
            title="SSC looking title",
            organization="Example Board",
            official_link="https://example.test/future",
            registration_board="ibps",
        )
        assert vacancy.get_vacancy(saved)["registration_board"] == "ibps"
    finally:
        clear_extra_boards()
    with pytest.raises(ValueError):
        vacancy.create_vacancy(
            title="Future again",
            organization="Board",
            official_link="https://example.test/later",
            registration_board="ibps",
        )


def test_deadline_alerts_stay_in_app_and_tracker_keeps_the_link(monkeypatch, tmp_path):
    from app.testing_access import own_test_profiles, sign_in_test_client

    from app import profile

    database = _prepare(monkeypatch, tmp_path)
    app = _app(monkeypatch, tmp_path, database)
    profile.save_profile(
        {
            "name": "Hidden Person",
            "email": "hidden@example.com",
            "mobile": "9999999999",
        },
        1,
    )
    own_test_profiles(database, (1,), user_id=7)
    open_id = vacancy.create_vacancy(
        title="Open Clerk",
        organization="Board",
        official_link="https://ssc.gov.in/open",
        application_end="2099-01-01",
        registration_board="ssc",
    )
    closed_id = vacancy.create_vacancy(
        title="Closed Clerk",
        organization="Board",
        official_link="https://ssc.gov.in/closed",
        application_end="2020-01-01",
        registration_board="rrb",
    )
    client = sign_in_test_client(app.test_client(), 7)
    first = client.post(f"/api/vacancies/{open_id}/alerts", json={"profile_id": 1})
    second = client.post(f"/api/vacancies/{open_id}/alerts", json={"profile_id": 1})
    client.post(f"/api/vacancies/{closed_id}/alerts", json={"profile_id": 1})
    listed = client.get("/api/vacancy-alerts/1")
    body = listed.get_json()
    assert first.status_code == 201
    assert second.get_json()["alert"]["id"] == first.get_json()["alert"]["id"]
    assert len(body["alerts"]) == 2
    by_id = {item["vacancy_id"]: item for item in body["alerts"]}
    assert by_id[open_id]["alert_status"] == "active"
    assert by_id[open_id]["deadline"] == "2099-01-01"
    assert by_id[open_id]["vacancy_title"] == "Open Clerk"
    assert by_id[closed_id]["alert_status"] == "expired"
    encoded = json.dumps(body)
    assert "Hidden Person" not in encoded
    assert "hidden@example.com" not in encoded
    assert "9999999999" not in encoded

    created = client.post("/api/applications", json={
        "profile_id": 1,
        "title": "My form",
        "vacancy_id": open_id,
    })
    applications = client.get("/api/applications/1").get_json()["applications"]
    assert created.status_code == 201
    assert applications[0]["official_link"] == "https://ssc.gov.in/open"
    assert applications[0]["deadline"] == "2099-01-01"
    assert applications[0]["registration_board"] == "ssc"

    page = client.get("/applications").get_data(as_text=True)
    assert "Deadline alerts" in page
    assert "/api/vacancy-alerts/" in page
    assert "No applications saved yet." in page
    assert "POST" not in page
    assert "innerHTML" not in page
    assert assess_eligibility(
        {"eligibility": "Graduate"},
        {"graduation_degree": "Graduate"},
    )["status"] == "unknown"
