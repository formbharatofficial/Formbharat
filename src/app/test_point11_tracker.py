import pytest

import app.application_tracker as tracker
import app.vacancy as vacancy
from app.application_tracker import (
    confirm_user_submission,
    note_assisted_progress,
    official_sync_status,
    save_application_number,
)
from app.fill_fee import FillFeeError, claim_agent_start


def _use(tmp_path, monkeypatch):
    database = tmp_path / "applications.db"
    monkeypatch.setattr(tracker, "DB_PATH", database)
    tracker.init_application_tracker_db()
    return database


def test_assisted_start_creates_one_bound_record(monkeypatch, tmp_path):
    from flask import Flask, session
    from app import fill_fee
    from app.fill_fee import confirm_razorpay_payment, create_fee, remember_provider_order
    import hashlib
    import hmac

    database = tmp_path / "applications.db"
    from app import profile
    monkeypatch.setattr(tracker, "DB_PATH", database)
    monkeypatch.setattr(vacancy, "DB_PATH", database)
    monkeypatch.setattr(profile, "DB_PATH", database)
    monkeypatch.setattr(fill_fee, "_db_path", lambda: database)
    monkeypatch.setenv("FORMBHARAT_RAZORPAY_KEY_SECRET", "super-secret")
    vacancy.init_vacancy_db()
    saved = vacancy.create_vacancy(
        title="Junior Engineer",
        organization="SSC",
        official_link="https://ssc.gov.in/je",
        post_name="Junior Engineer",
    )
    fill_fee.init_fill_fee_db()
    app = Flask(__name__)
    app.secret_key = "point11"
    signature = hmac.new(
        b"super-secret",
        b"order_11|pay_11",
        hashlib.sha256,
    ).hexdigest()
    from app.testing_access import bind_test_session
    with app.test_request_context("/"):
        bind_test_session(session, 7)
        fee = create_fee(saved, 1, "upi")
        remember_provider_order(fee["id"], "order_11")
        confirm_razorpay_payment(
            "order_11",
            "pay_11",
            signature,
            lookup=lambda _payment: {
                "id": "pay_11",
                "order_id": "order_11",
                "amount": 2000,
                "currency": "INR",
                "status": "captured",
            },
        )
        started = claim_agent_start(fee["application_id"], 1, vacancy_id=saved)
        try:
            claim_agent_start(fee["application_id"], 1, vacancy_id=saved)
        except FillFeeError:
            pass
        else:
            raise AssertionError("agent start was not exactly once")
    rows = tracker.list_applications(1)
    assert len(rows) == 1
    item = rows[0]
    assert item["user_id"] == 7
    assert item["profile_id"] == 1
    assert item["vacancy_id"] == saved
    assert item["fee_id"] == fee["id"]
    assert item["post_name"] == "Junior Engineer"
    assert item["status"] == "in_progress"
    assert item["submitted"] is False
    assert item["official_status"] == ""
    history = tracker.list_application_history(item["id"])
    assert [entry["status"] for entry in history] == ["draft", "in_progress"]
    assert history[1]["actor"] == "assisted"
    assert history[1]["previous_status"] == "draft"
    again = note_assisted_progress(item["id"], "review page")
    assert again["status"] == "in_progress"
    assert len(tracker.list_application_history(item["id"])) == 2
    try:
        note_assisted_progress(item["id"], "submitted")
    except ValueError as error:
        assert "cannot mark" in str(error)
    else:
        raise AssertionError("assisted progress marked submitted")
    held = confirm_user_submission(item["id"], confirmed=False)
    assert held["status"] == "in_progress"
    confirmed = confirm_user_submission(item["id"], confirmed=True)
    assert confirmed["status"] == "submitted"
    history_after = tracker.list_application_history(item["id"])
    again_confirmed = confirm_user_submission(item["id"], confirmed=True)
    assert again_confirmed["status"] == "submitted"
    assert len(tracker.list_application_history(item["id"])) == len(history_after)
    assert len(tracker.list_application_notices(1)) == 2
    assert official_sync_status()["available"] is False
    assert confirmed["official_status"] == ""


def test_application_number_permission_and_profile_isolation(tmp_path, monkeypatch):
    _use(tmp_path, monkeypatch)
    own = tracker.create_application(1, "Own form", vacancy_id=3)
    tracker.create_application(2, "Other form", vacancy_id=4)
    try:
        save_application_number(own["id"], "SSC1001", permission=False)
    except ValueError as error:
        assert "permission" in str(error)
    else:
        raise AssertionError("number saved without permission")
    saved = save_application_number(own["id"], "SSC1001", permission=True)
    same = save_application_number(own["id"], "SSC1001", permission=True)
    assert saved["application_number"] == "SSC1001"
    assert len(tracker.list_application_history(own["id"])) == 2
    assert len(tracker.list_application_history(same["id"])) == 2
    try:
        save_application_number(own["id"], "SSC1002", permission=True)
    except ValueError as error:
        assert "already saved" in str(error)
    else:
        raise AssertionError("number was overwritten")
    corrected = save_application_number(own["id"], "SSC1002", permission=True, correct=True)
    assert corrected["application_number"] == "SSC1002"
    assert tracker.list_applications(2)[0]["application_number"] == ""


def test_invalid_transition_is_rejected(tmp_path, monkeypatch):
    _use(tmp_path, monkeypatch)
    item = tracker.create_application(1, "Exam")
    tracker.update_application_status(item["id"], "in_progress", actor="assisted", reason="started")
    try:
        tracker.update_application_status(item["id"], "submitted", actor="assisted")
    except ValueError as error:
        assert "cannot mark" in str(error)
    else:
        raise AssertionError("assisted actor marked submitted")
    with pytest.raises(ValueError, match="explicit confirmation"):
        tracker.update_application_status(item["id"], "submitted", actor="user")
    with pytest.raises(ValueError, match="cannot mark"):
        tracker.update_application_status(item["id"], "submitted", actor="system")
    submitted = tracker.confirm_user_submission(item["id"], confirmed=True)
    try:
        tracker.update_application_status(item["id"], "draft")
    except ValueError as error:
        assert "cannot change" in str(error)
    else:
        raise AssertionError("submitted application moved backward")
    try:
        tracker.update_application_status(submitted["id"], "in_progress", actor="assisted")
    except ValueError as error:
        assert "cannot" in str(error)
    else:
        raise AssertionError("assisted actor changed a submitted application")
    assert tracker.get_application(item["id"])["status"] == "submitted"


def test_unpaid_open_does_not_create_a_tracker_row(monkeypatch, tmp_path):
    import sqlite3
    from flask import Flask, session
    from app import fill_fee
    from app.fill_fee import create_fee

    database = tmp_path / "applications.db"
    from app import profile
    monkeypatch.setattr(tracker, "DB_PATH", database)
    monkeypatch.setattr(vacancy, "DB_PATH", database)
    monkeypatch.setattr(profile, "DB_PATH", database)
    monkeypatch.setattr(fill_fee, "_db_path", lambda: database)
    vacancy.init_vacancy_db()
    saved = vacancy.create_vacancy(
        title="Clerk",
        organization="RRB",
        official_link="https://rrbapply.gov.in/clerk",
    )
    fill_fee.init_fill_fee_db()
    app = Flask(__name__)
    app.secret_key = "point11"
    from app.testing_access import bind_test_session
    with app.test_request_context("/"):
        bind_test_session(session, 7)
        create_fee(saved, 1, "upi")
    connection = sqlite3.connect(database)
    try:
        found = connection.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table' AND name = 'applications'"
        ).fetchone()
    finally:
        connection.close()
    assert found is None


def test_tracker_page_and_owner_confirmation(tmp_path, monkeypatch):
    import importlib.util
    import sqlite3
    from pathlib import Path
    from app import document_vault, profile, verified_profile

    database = tmp_path / "applications.db"
    storage = tmp_path / "documents"
    monkeypatch.setenv("FORMBHARAT_DATABASE_PATH", str(database))
    monkeypatch.setenv("FORMBHARAT_STORAGE_DIR", str(storage))
    monkeypatch.setattr(tracker, "DB_PATH", database)
    monkeypatch.setattr(vacancy, "DB_PATH", database)
    monkeypatch.setattr(profile, "DB_PATH", database)
    monkeypatch.setattr(verified_profile, "DB_PATH", database)
    monkeypatch.setattr(document_vault, "DB_PATH", str(database))
    monkeypatch.setattr(document_vault, "STORAGE_DIR", str(storage))
    profile.save_profile({"name": "Owner"}, 1)
    profile.save_profile({"name": "Other"}, 2)
    vacancy.init_vacancy_db()
    saved = vacancy.create_vacancy(
        title="Constable",
        organization="SSC",
        official_link="https://ssc.gov.in/constable",
        post_name="Constable",
        application_end="2026-12-01",
    )
    connection = sqlite3.connect(database)
    try:
        connection.execute("UPDATE profile SET owner_user_id = 7 WHERE id = 1")
        connection.execute("UPDATE profile SET owner_user_id = 8 WHERE id = 2")
        connection.commit()
    finally:
        connection.close()
    spec = importlib.util.spec_from_file_location(
        "formbharat_main_for_point11",
        Path(__file__).resolve().parents[1] / "main.py",
    )
    main = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(main)
    client = main.app.test_client()
    from app.testing_access import bind_test_session
    with client.session_transaction() as session:
        bind_test_session(session, 7)
    page = client.get("/applications").get_data(as_text=True)
    assert "No applications saved yet." in page
    assert "I personally submitted this form" in page
    assert "I allow this application number to be saved" in page
    assert "Status notices" in page
    assert "POST" not in page
    assert "innerHTML" not in page
    created = client.post("/api/applications", json={
        "profile_id": 1,
        "title": "Constable",
        "vacancy_id": saved,
    })
    item = created.get_json()["application"]
    assert created.status_code == 201
    assert item["status"] == "draft"
    assert item["submitted"] is False
    bare = client.put(
        f"/api/applications/1/{item['id']}",
        json={"status": "submitted"},
    )
    assert bare.status_code == 400
    assert "personally submitted" in bare.get_json()["error"]
    assert client.get(f"/api/applications/1/{item['id']}").get_json()["application"]["status"] == "draft"
    denied = client.put(
        f"/api/applications/2/{item['id']}",
        json={"confirm_submission": True},
    )
    assert denied.status_code == 403
    confirmed = client.put(
        f"/api/applications/1/{item['id']}",
        json={"confirm_submission": True},
    )
    body = confirmed.get_json()["application"]
    assert confirmed.status_code == 200
    assert body["status"] == "submitted"
    assert body["post_name"] == "Constable"
    assert body["deadline"] == "2026-12-01"
    assert body["official_status"] == ""
    assert body["official_link"] == "https://ssc.gov.in/constable"
    notices = client.get("/api/applications/1/notices").get_json()
    assert notices["official_sync"]["available"] is False
    assert notices["notices"][0]["event"] == "submitted"
    assert client.get("/api/applications/2/notices").status_code == 403
    with client.session_transaction() as session:
        bind_test_session(session, 8)
    other = client.get("/api/applications/1/notices")
    assert other.status_code == 403
    hidden = client.get(f"/api/applications/1/{item['id']}")
    assert hidden.status_code == 403
