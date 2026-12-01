import importlib.util
import sqlite3
from pathlib import Path

import app.vacancy as vacancy


def _load_app(monkeypatch, tmp_path, db=None):
    import app.application_tracker as tracker
    import app.document_vault as document_vault
    import app.verified_profile as verified_profile
    from app import profile

    database = tmp_path / "formbharat.db" if db is None else db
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
        "formbharat_main_for_vacancy_test",
        Path(__file__).resolve().parents[1] / "main.py",
    )
    main = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(main)
    return main.app


def test_vacancy_table_can_be_created(tmp_path, monkeypatch):
    db = tmp_path / "test.db"
    monkeypatch.setattr(vacancy, "DB_PATH", db)

    vacancy.init_vacancy_db()

    conn = sqlite3.connect(db)
    row = conn.execute(
        "SELECT name FROM sqlite_master "
        "WHERE type='table' AND name='vacancies'"
    ).fetchone()
    conn.close()

    assert row == ("vacancies",)


def test_create_and_get_vacancy(tmp_path, monkeypatch):
    db = tmp_path / "test.db"
    monkeypatch.setattr(vacancy, "DB_PATH", db)

    vacancy.init_vacancy_db()

    vacancy_id = vacancy.create_vacancy(
        title="Test Government Vacancy",
        organization="Test Organization",
        category="Government",
        eligibility="Graduate",
        application_start="2026-09-01",
        application_end="2026-09-30",
        official_link="https://example.gov.in/notice"
    )

    item = vacancy.get_vacancy(vacancy_id)

    assert item["title"] == "Test Government Vacancy"
    assert item["organization"] == "Test Organization"
    assert item["eligibility"] == "Graduate"
    assert item["official_link"] == "https://example.gov.in/notice"


def test_list_vacancies(tmp_path, monkeypatch):
    db = tmp_path / "test.db"
    monkeypatch.setattr(vacancy, "DB_PATH", db)

    vacancy.init_vacancy_db()

    vacancy.create_vacancy(
        "Vacancy One", "Org One", official_link="https://example.gov.in/one"
    )
    vacancy.create_vacancy(
        "Vacancy Two", "Org Two", official_link="https://example.gov.in/two"
    )

    items = vacancy.list_vacancies()

    assert len(items) == 2
    assert items[0]["title"] == "Vacancy Two"

def _signed(monkeypatch, tmp_path, db=None, user_id=21):
    app = _load_app(monkeypatch, tmp_path, db)
    from app.testing_access import sign_in_test_client
    return sign_in_test_client(app.test_client(), user_id)


def test_vacancy_api_create_list_and_get(monkeypatch, tmp_path):
    client = _signed(monkeypatch, tmp_path)
    vacancy_id = vacancy.create_vacancy(
        title="API Test Vacancy",
        organization="Test Organization",
        category="Government",
        eligibility="Graduate",
        application_start="2026-09-01",
        application_end="2026-09-30",
        official_link="https://example.gov.in/api-test",
    )

    response = client.get("/api/vacancies")
    assert response.status_code == 200
    data = response.get_json()
    assert data["success"] is True
    assert any(v["id"] == vacancy_id for v in data["vacancies"])

    response = client.get(f"/api/vacancies/{vacancy_id}")
    assert response.status_code == 200
    data = response.get_json()
    assert data["success"] is True
    assert data["vacancy"]["title"] == "API Test Vacancy"


def test_vacancy_api_validation_and_not_found(monkeypatch, tmp_path):
    client = _signed(monkeypatch, tmp_path)

    response = client.get("/api/vacancies/999999999")
    assert response.status_code == 404
    assert response.get_json()["success"] is False

    denied = client.post(
        "/api/vacancies",
        json={"title": "Missing Required Fields"},
    )
    assert denied.status_code == 403
    assert vacancy.list_vacancies() == []


def test_vacancy_api_update_delete_filter_and_alert(tmp_path, monkeypatch):
    from app import profile

    db = tmp_path / "vacancy-api.db"
    monkeypatch.setattr(vacancy, "DB_PATH", db)
    monkeypatch.setattr(profile, "DB_PATH", db)
    vacancy.init_vacancy_db()
    profile.save_profile({"name": "Alert User"}, 1)

    app = _load_app(monkeypatch, tmp_path, db)
    from app.testing_access import own_test_profiles, sign_in_test_client
    own_test_profiles(db, (1,), user_id=12)
    client = sign_in_test_client(app.test_client(), 12)
    vacancy_id = vacancy.create_vacancy(
        title="API Open",
        organization="Org",
        category="Government",
        application_start="2020-01-01",
        application_end="2099-01-01",
        official_link="https://example.gov.in/api-open",
        source_name="Example Board",
    )
    assert vacancy.get_vacancy(vacancy_id)["source_name"] == "Example Board"
    assert vacancy.get_vacancy(vacancy_id)["status"] == "open"

    updated = client.put(
        f"/api/vacancies/{vacancy_id}",
        json={"eligibility": "Graduate"},
    )
    assert updated.status_code == 403
    assert vacancy.get_vacancy(vacancy_id)["eligibility"] == ""

    listed = client.get("/api/vacancies?category=Government&status=open")
    assert listed.status_code == 200
    assert any(item["id"] == vacancy_id for item in listed.get_json()["vacancies"])

    missing_alert = client.post(
        "/api/vacancies/999999999/alerts",
        json={"profile_id": 1},
    )
    assert missing_alert.status_code == 404

    invalid_profile = client.post(
        f"/api/vacancies/{vacancy_id}/alerts",
        json={"profile_id": 4},
    )
    assert invalid_profile.status_code == 400

    alert = client.post(
        f"/api/vacancies/{vacancy_id}/alerts",
        json={"profile_id": 1},
    )
    assert alert.status_code == 201
    duplicate = client.post(
        f"/api/vacancies/{vacancy_id}/alerts",
        json={"profile_id": 1},
    )
    assert duplicate.status_code == 201
    assert duplicate.get_json()["alert"]["id"] == alert.get_json()["alert"]["id"]

    alerts = client.get("/api/vacancy-alerts/1")
    assert alerts.status_code == 200
    assert len(alerts.get_json()["alerts"]) == 1

    deleted = client.delete(f"/api/vacancies/{vacancy_id}")
    assert deleted.status_code == 403
    assert client.get(f"/api/vacancies/{vacancy_id}").status_code == 200


def test_vacancy_update_filter_and_deadline_alert(tmp_path, monkeypatch):
    db = tmp_path / "test.db"
    monkeypatch.setattr(vacancy, "DB_PATH", db)
    vacancy.init_vacancy_db()

    open_id = vacancy.create_vacancy(
        title="Open Post",
        organization="Org",
        category="Government",
        application_start="2020-01-01",
        application_end="2099-01-01",
        official_link="https://example.gov.in/open",
    )
    closed_id = vacancy.create_vacancy(
        title="Closed Post",
        organization="Org",
        category="Private",
        application_start="2020-01-01",
        application_end="2020-02-01",
        official_link="https://example.gov.in/closed",
    )

    updated = vacancy.update_vacancy(open_id, eligibility="Graduate")
    assert updated["eligibility"] == "Graduate"
    assert updated["status"] == "open"
    assert vacancy.get_vacancy(closed_id)["status"] == "closed"

    government = vacancy.list_vacancies(category="Government")
    assert [item["id"] for item in government] == [open_id]

    alert = vacancy.create_vacancy_alert(1, open_id)
    assert alert["alert_type"] == "deadline"
    assert vacancy.list_vacancy_alerts(1)[0]["vacancy_id"] == open_id

    assert vacancy.delete_vacancy(closed_id) is True
    assert vacancy.get_vacancy(closed_id) is None

    again = vacancy.create_vacancy_alert(1, open_id)
    assert again["id"] == alert["id"]
    assert len(vacancy.list_vacancy_alerts(1)) == 1

    imported = vacancy.import_vacancy_record({
        "title": "Imported Post",
        "organization": "Org",
        "official_link": "https://example.gov.in/imported",
        "source_name": "Example Notice",
        "application_start": "2099-01-01",
        "application_end": "2099-02-01",
    })
    imported_item = vacancy.get_vacancy(imported)
    assert imported_item["source_name"] == "Example Notice"
    assert imported_item["status"] == "upcoming"

    class FixedSource:
        def discover(self):
            return [{
                "title": "Discovered Post",
                "organization": "Org",
                "official_link": "https://example.gov.in/discovered",
                "source_name": "Supplied List",
            }]

    try:
        vacancy.discover_vacancies(object())
        assert False
    except ValueError:
        pass

    discovered_ids = vacancy.discover_vacancies(FixedSource())
    discovered = vacancy.get_vacancy(discovered_ids[0])
    assert discovered["title"] == "Discovered Post"
    assert discovered["source_name"] == "Supplied List"
    assert discovered.get("officially_verified", False) is False

    try:
        vacancy.create_vacancy(
            "Bad Link", "Org", official_link="notaurl"
        )
        assert False
    except ValueError:
        pass


def test_get_vacancies_does_not_write(monkeypatch, tmp_path):
    db = tmp_path / "formbharat.db"
    app = _load_app(monkeypatch, tmp_path, db)
    vacancy.init_vacancy_db()
    vacancy_id = vacancy.create_vacancy(
        title="Read only",
        organization="Org",
        official_link="https://example.gov.in/read",
    )
    connection = sqlite3.connect(db)
    before = connection.execute(
        "SELECT id, title, updated_at FROM vacancies ORDER BY id"
    ).fetchall()
    connection.close()

    def must_not_publish():
        raise AssertionError("GET must not publish notices")

    import app.official_notices as notices
    monkeypatch.setattr(notices, "publish_official_notices", must_not_publish)
    response = app.test_client().get("/api/vacancies")

    connection = sqlite3.connect(db)
    after = connection.execute(
        "SELECT id, title, updated_at FROM vacancies ORDER BY id"
    ).fetchall()
    connection.close()
    body = response.get_json()
    assert response.status_code == 200
    assert body["success"] is True
    assert [item["id"] for item in body["vacancies"]] == [vacancy_id]
    assert before == after


def test_anonymous_vacancy_writes_are_denied(monkeypatch, tmp_path):
    client = _load_app(monkeypatch, tmp_path).test_client()
    body = {
        "title": "Hidden",
        "organization": "Org",
        "official_link": "https://example.gov.in/hidden",
        "trust_status": "curated",
    }

    created = client.post("/api/vacancies", json=body)
    updated = client.put("/api/vacancies/1", json={"title": "Changed", "trust_status": "verified"})
    deleted = client.delete("/api/vacancies/1")
    listed = client.get("/api/vacancies")

    assert created.status_code == 401
    assert created.get_json()["error"] == "Login is required."
    assert updated.status_code == 401
    assert deleted.status_code == 401
    assert listed.status_code == 200


def test_signed_in_catalog_writes_are_denied(monkeypatch, tmp_path):
    client = _signed(monkeypatch, tmp_path)
    vacancy_id = vacancy.create_vacancy(
        title="Stored Notice",
        organization="Org",
        official_link="https://example.gov.in/stored",
    )
    created = client.post("/api/vacancies", json={
        "title": "Member Notice",
        "organization": "Org",
        "official_link": "https://example.gov.in/member",
        "trust_status": "curated",
        "verification_evidence": "client",
        "_allow_curated": True,
    })
    updated = client.put(f"/api/vacancies/{vacancy_id}", json={
        "title": "Changed",
        "trust_status": "verified",
        "_allow_curated": True,
    })
    deleted = client.delete(f"/api/vacancies/{vacancy_id}")
    kept = vacancy.get_vacancy(vacancy_id)

    assert created.status_code == 403
    assert updated.status_code == 403
    assert deleted.status_code == 403
    assert created.get_json()["error"] == "Catalog changes are not available to this account."
    assert kept["title"] == "Stored Notice"
    assert kept["trust_status"] == "unverified"
    assert len(vacancy.list_vacancies()) == 1


def test_anonymous_curated_import_is_denied(monkeypatch, tmp_path):
    app = _load_app(monkeypatch, tmp_path)
    imported = app.test_client().post("/api/vacancies/import-curated")
    listed = app.test_client().get("/api/vacancies")

    assert imported.status_code == 401
    assert imported.get_json()["error"] == "Login is required."
    assert vacancy.list_vacancies() == []
    assert listed.status_code == 200
    assert listed.get_json()["vacancies"] == []


def test_ordinary_account_cannot_import_curated(monkeypatch, tmp_path):
    client = _signed(monkeypatch, tmp_path)
    imported = client.post("/api/vacancies/import-curated")

    assert imported.status_code == 403
    assert imported.get_json()["error"] == "Catalog changes are not available to this account."
    assert vacancy.list_vacancies() == []


def test_curated_import_still_marks_the_local_catalog(monkeypatch, tmp_path):
    from app.official_notices import publish_official_notices

    app = _load_app(monkeypatch, tmp_path)
    changed = publish_official_notices()
    saved = vacancy.list_vacancies()
    listed = app.test_client().get("/api/vacancies")
    eligibility = app.test_client().get(
        f"/api/vacancies/{saved[0]['id']}/eligibility"
    )

    assert changed
    assert saved
    assert all(item["trust_status"] == "curated" for item in saved)
    assert listed.status_code == 200
    assert [item["id"] for item in listed.get_json()["vacancies"]] == [
        item["id"] for item in saved
    ]
    assert eligibility.status_code == 400
    assert eligibility.get_json()["error"] == "profile_id is required"


def test_ordinary_account_cannot_change_curated_entries(monkeypatch, tmp_path):
    from app.official_notices import publish_official_notices

    app = _load_app(monkeypatch, tmp_path)
    publish_official_notices()
    curated = next(
        item for item in vacancy.list_vacancies()
        if item["trust_status"] == "curated"
    )
    from app.testing_access import sign_in_test_client
    client = sign_in_test_client(app.test_client(), 21)
    updated = client.put(
        f"/api/vacancies/{curated['id']}",
        json={"title": "Tampered", "trust_status": "unverified"},
    )
    deleted = client.delete(f"/api/vacancies/{curated['id']}")
    kept = vacancy.get_vacancy(curated["id"])

    assert updated.status_code == 403
    assert deleted.status_code == 403
    assert kept["title"] == curated["title"]
    assert kept["trust_status"] == "curated"
