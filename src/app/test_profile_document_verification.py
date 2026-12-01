"""Profile–Document reconciliation: local compare, UI, lifecycle, fill gate."""

import json
import sqlite3

from flask import Flask

from app import document_vault, profile
from app.profile_document_verification import (
    STATUS_MATCH,
    STATUS_MISSING,
    STATUS_MISMATCH,
    STATUS_NOT_APPLICABLE,
    STATUS_UNREADABLE,
    filling_gate,
    latest_report,
    parse_date,
    reverify_profile_documents,
    values_equal,
    verify_profile_documents_now,
)
from app.testing_access import bind_test_session, own_test_profiles


ASHA = {
    "name": "Asha Singh",
    "email": "asha.recon@example.com",
    "mobile": "6000000101",
    "dob": "1998-05-12",
    "address": "12 Lake Road, Lucknow",
    "country": "in",
    "father_name": "Ajit Singh",
    "mother_name": "Meera Singh",
    "guardian_name": "",
    "category": "General",
    "gender": "Female",
}


def _isolate(monkeypatch, tmp_path):
    database = tmp_path / "formbharat.db"
    storage = tmp_path / "documents"
    storage.mkdir(exist_ok=True)
    monkeypatch.setenv("FORMBHARAT_DATABASE_PATH", str(database))
    monkeypatch.setenv("FORMBHARAT_STORAGE_DIR", str(storage))
    monkeypatch.setattr(profile, "DB_PATH", database)
    monkeypatch.setattr(document_vault, "DB_PATH", str(database))
    monkeypatch.setattr(document_vault, "STORAGE_DIR", str(storage))
    profile.init_db()
    document_vault.init_db()
    return database


def _insert_document(
    database,
    *,
    profile_id=1,
    doc_type="aadhaar",
    extracted=None,
    filename="aadhaar.png",
    processing="processed",
    reference=None,
):
    now = "2026-01-01T00:00:00"
    payload = json.dumps(extracted or {}, ensure_ascii=False)
    reference = reference or f"DOC-{doc_type}-{profile_id}-{filename}"
    connection = sqlite3.connect(database)
    try:
        connection.execute(
            """
            INSERT INTO documents (
                profile_id, doc_type, original_filename, storage_path,
                mime_type, file_hash, extracted_text, extracted_data,
                verified, created_at, updated_at, document_version,
                document_reference, processing_status, file_size, capture_source
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                profile_id,
                doc_type,
                filename,
                str(filename),
                "image/png",
                filename,
                "",
                payload,
                0,
                now,
                now,
                1,
                reference,
                processing,
                12,
                "file",
            ),
        )
        connection.commit()
        return connection.execute("SELECT last_insert_rowid()").fetchone()[0]
    finally:
        connection.close()


def _client(monkeypatch, tmp_path, user_id=101):
    database = _isolate(monkeypatch, tmp_path)
    profile.save_profile(ASHA, 1)
    own_test_profiles(database, (1,), user_id)
    app = Flask(__name__)
    app.config["TESTING"] = True
    app.secret_key = "profile-recon-test"
    from app.profile_ui import register_profile_ui
    from app.document_vault import register_document_vault, register_document_vault_ui
    from app.request_guard import attach_csrf

    register_profile_ui(app)
    register_document_vault(app)
    register_document_vault_ui(app)
    client = attach_csrf(app.test_client())
    with client.session_transaction() as session:
        bind_test_session(session, user_id)
    return client, database


def test_matching_profile_and_aadhaar(monkeypatch, tmp_path):
    database = _isolate(monkeypatch, tmp_path)
    profile.save_profile(ASHA, 1)
    _insert_document(
        database,
        extracted={
            "name": "ASHA SINGH",
            "dob": "12/05/1998",
            "address": "12 Lake Road Lucknow",
        },
    )

    report = verify_profile_documents_now(1, force=True)
    statuses = {item["field_key"]: item["status"] for item in report["checks"]}
    assert statuses["name"] == STATUS_MATCH
    assert statuses["dob"] == STATUS_MATCH
    assert report["conflicts"] == 0
    assert report["blocked"] is False
    assert filling_gate(1) is None


def test_name_mismatch_is_critical(monkeypatch, tmp_path):
    database = _isolate(monkeypatch, tmp_path)
    profile.save_profile(ASHA, 1)
    _insert_document(
        database,
        extracted={"name": "Asha Kumari Singh", "dob": "12/05/1998"},
    )

    report = verify_profile_documents_now(1, force=True)
    name = next(item for item in report["checks"] if item["field_key"] == "name")
    assert name["status"] == STATUS_MISMATCH
    assert name["critical"] is True
    assert name["profile_value"] == "Asha Singh"
    assert name["document_value"] == "Asha Kumari Singh"
    assert report["blocked"] is True
    assert filling_gate(1) is not None


def test_shared_words_do_not_make_different_names_equal():
    assert values_equal("name", "Asha Singh", "Asha Kumari Singh") is False
    assert values_equal("name", "Raj", "Rajesh Kumar") is False
    assert values_equal("name", "Asha Singh", "asha  singh.") is True


def test_dob_mismatch(monkeypatch, tmp_path):
    database = _isolate(monkeypatch, tmp_path)
    profile.save_profile(ASHA, 1)
    _insert_document(database, extracted={"name": "Asha Singh", "dob": "12/05/1999"})

    report = verify_profile_documents_now(1, force=True)
    dob = next(item for item in report["checks"] if item["field_key"] == "dob")
    assert dob["status"] == STATUS_MISMATCH
    assert dob["critical"] is True


def test_father_and_mother_mismatch(monkeypatch, tmp_path):
    database = _isolate(monkeypatch, tmp_path)
    profile.save_profile(ASHA, 1)
    _insert_document(
        database,
        doc_type="10th",
        filename="tenth.pdf",
        extracted={
            "name": "Asha Singh",
            "dob": "12-05-1998",
            "father_name": "Ramesh Singh",
            "mother_name": "Kavita Singh",
        },
    )

    report = verify_profile_documents_now(1, force=True)
    statuses = {item["field_key"]: item["status"] for item in report["checks"]}
    assert statuses["father_name"] == STATUS_MISMATCH
    assert statuses["mother_name"] == STATUS_MISMATCH
    assert report["blocked"] is True


def test_applicant_is_not_confused_with_father(monkeypatch, tmp_path):
    database = _isolate(monkeypatch, tmp_path)
    profile.save_profile(ASHA, 1)
    _insert_document(
        database,
        doc_type="10th",
        filename="tenth.pdf",
        extracted={
            "name": "Asha Singh",
            "father_name": "Ajit Singh",
            "mother_name": "Meera Singh",
        },
    )

    report = verify_profile_documents_now(1, force=True)
    by_field = {item["field_key"]: item for item in report["checks"]}
    assert by_field["name"]["document_value"] == "Asha Singh"
    assert by_field["father_name"]["document_value"] == "Ajit Singh"
    assert by_field["name"]["status"] == STATUS_MATCH
    assert filling_gate(1) is None


def test_address_mismatch_is_not_a_fill_block(monkeypatch, tmp_path):
    database = _isolate(monkeypatch, tmp_path)
    profile.save_profile(ASHA, 1)
    _insert_document(
        database,
        extracted={
            "name": "Asha Singh",
            "dob": "1998-05-12",
            "address": "99 Other Street, Kanpur",
        },
    )

    report = verify_profile_documents_now(1, force=True)
    address = next(item for item in report["checks"] if item["field_key"] == "address")
    assert address["status"] == STATUS_MISMATCH
    assert address["critical"] is False
    assert report["conflicts"] >= 1
    assert filling_gate(1) is None


def test_pan_does_not_compare_address_or_parents(monkeypatch, tmp_path):
    database = _isolate(monkeypatch, tmp_path)
    profile.save_profile(ASHA, 1)
    _insert_document(
        database,
        doc_type="pan",
        filename="pan.png",
        extracted={"name": "Asha Singh", "address": "Wrong Address", "father_name": "Someone"},
    )

    report = verify_profile_documents_now(1, force=True)
    fields = {item["field_key"] for item in report["checks"]}
    assert fields == {"name"}
    assert report["blocked"] is False


def test_photo_is_not_applicable(monkeypatch, tmp_path):
    database = _isolate(monkeypatch, tmp_path)
    profile.save_profile(ASHA, 1)
    _insert_document(
        database,
        doc_type="photo",
        filename="face.png",
        extracted={"name": "Someone Else"},
    )

    report = verify_profile_documents_now(1, force=True)
    assert report["checks"][0]["status"] == STATUS_NOT_APPLICABLE
    assert filling_gate(1) is None


def test_missing_extracted_value_is_not_mismatch(monkeypatch, tmp_path):
    database = _isolate(monkeypatch, tmp_path)
    profile.save_profile(ASHA, 1)
    _insert_document(database, extracted={"name": "Asha Singh"})

    report = verify_profile_documents_now(1, force=True)
    dob = next(item for item in report["checks"] if item["field_key"] == "dob")
    assert dob["status"] == STATUS_MISSING
    assert report["blocked"] is False


def test_low_confidence_ocr_is_unreadable(monkeypatch, tmp_path):
    database = _isolate(monkeypatch, tmp_path)
    profile.save_profile(ASHA, 1)
    _insert_document(
        database,
        extracted={
            "name": "Asha Kumari Singh",
            "ocr_confidence": "low",
        },
    )

    report = verify_profile_documents_now(1, force=True)
    name = next(item for item in report["checks"] if item["field_key"] == "name")
    assert name["status"] == STATUS_UNREADABLE
    assert filling_gate(1) is None


def test_unreadable_failed_processing(monkeypatch, tmp_path):
    database = _isolate(monkeypatch, tmp_path)
    profile.save_profile(ASHA, 1)
    _insert_document(
        database,
        extracted={"name": "Asha Kumari Singh"},
        processing="failed",
    )

    report = verify_profile_documents_now(1, force=True)
    name = next(item for item in report["checks"] if item["field_key"] == "name")
    assert name["status"] == STATUS_UNREADABLE
    assert filling_gate(1) is None


def test_date_and_punctuation_normalization():
    assert parse_date("12/05/1998") == parse_date("1998-05-12")
    assert parse_date("12-05-1998") == parse_date("1998-05-12")
    assert values_equal("dob", "1998-05-12", "12/05/1998") is True
    assert values_equal("address", "12 Lake Road, Lucknow", "12 lake road lucknow") is True
    assert values_equal("category", "OBC", "o.b.c") is True
    assert values_equal("gender", "Female", "F") is True


def test_profile_update_triggers_reverification(monkeypatch, tmp_path):
    database = _isolate(monkeypatch, tmp_path)
    profile.save_profile(ASHA, 1)
    _insert_document(
        database,
        extracted={"name": "Asha Kumari Singh", "dob": "12/05/1998"},
    )
    assert filling_gate(1) is not None

    updated = dict(ASHA)
    updated["name"] = "Asha Kumari Singh"
    profile.save_profile(updated, 1)

    report = latest_report(1)
    name = next(item for item in report["checks"] if item["field_key"] == "name")
    assert name["status"] == STATUS_MATCH
    assert filling_gate(1) is None


def test_document_upload_triggers_reverification(monkeypatch, tmp_path):
    from io import BytesIO

    PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 20
    client, database = _client(monkeypatch, tmp_path)
    monkeypatch.setattr(document_vault, "extract_text", lambda _path: "Name: Asha Kumari Singh\nDOB: 12/05/1998")

    uploaded = client.post(
        "/api/documents/upload",
        data={
            "profile_id": "1",
            "doc_type": "aadhaar",
            "capture_source": "file",
            "file": (BytesIO(PNG), "aadhaar.png"),
        },
        content_type="multipart/form-data",
    )
    assert uploaded.status_code == 200
    report = latest_report(1)
    name = next(item for item in report["checks"] if item["field_key"] == "name")
    assert name["status"] == STATUS_MISMATCH
    assert filling_gate(1) is not None
    assert database.exists()


def test_document_replacement_uses_latest_version(monkeypatch, tmp_path):
    database = _isolate(monkeypatch, tmp_path)
    profile.save_profile(ASHA, 1)
    _insert_document(
        database,
        extracted={"name": "Wrong Name"},
        filename="old.png",
        reference="DOC-OLD",
    )
    _insert_document(
        database,
        extracted={"name": "Asha Singh", "dob": "1998-05-12"},
        filename="new.png",
        reference="DOC-NEW",
    )

    report = verify_profile_documents_now(1, force=True)
    names = [item for item in report["checks"] if item["field_key"] == "name"]
    assert len(names) == 1
    assert names[0]["document_name"] == "new.png"
    assert names[0]["status"] == STATUS_MATCH
    assert filling_gate(1) is None


def test_document_deletion_clears_conflict(monkeypatch, tmp_path):
    from io import BytesIO

    PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 20
    client, _database = _client(monkeypatch, tmp_path)
    monkeypatch.setattr(document_vault, "extract_text", lambda _path: "Name: Wrong Person")
    uploaded = client.post(
        "/api/documents/upload",
        data={
            "profile_id": "1",
            "doc_type": "aadhaar",
            "capture_source": "file",
            "file": (BytesIO(PNG), "aadhaar.png"),
        },
        content_type="multipart/form-data",
    ).get_json()
    assert filling_gate(1) is not None

    deleted = client.delete(
        f"/api/documents/{uploaded['document_id']}?profile_id=1"
    )
    assert deleted.status_code == 200
    assert filling_gate(1) is None


def test_user_correction_resolves_mismatch(monkeypatch, tmp_path):
    client, database = _client(monkeypatch, tmp_path)
    _insert_document(database, extracted={"name": "Asha Kumari Singh"})
    reverify_profile_documents(1)
    page = client.get("/profile").get_data(as_text=True)
    assert "PROFILE VERIFICATION" in page
    assert "Asha Kumari Singh" in page
    assert "Edit Profile" in page
    assert "Replace Document" in page
    assert "Re-run Verification" in page

    saved = client.post(
        "/profile",
        data={**ASHA, "name": "Asha Kumari Singh", "csrf_token": "x"},
        follow_redirects=True,
    )
    html = saved.get_data(as_text=True)
    name = next(item for item in latest_report(1)["checks"] if item["field_key"] == "name")
    assert name["status"] == STATUS_MATCH
    assert "Asha Kumari Singh" in html


def test_multiple_conflicting_documents(monkeypatch, tmp_path):
    database = _isolate(monkeypatch, tmp_path)
    profile.save_profile(ASHA, 1)
    _insert_document(
        database,
        extracted={"name": "Asha Kumari Singh"},
        filename="aadhaar.png",
        reference="DOC-A",
    )
    _insert_document(
        database,
        doc_type="10th",
        filename="tenth.pdf",
        reference="DOC-B",
        extracted={"name": "Asha Devi", "father_name": "Other Father"},
    )

    report = verify_profile_documents_now(1, force=True)
    names = [item for item in report["checks"] if item["field_key"] == "name"]
    assert len(names) == 2
    assert report["conflicts"] >= 2
    assert report["critical_count"] >= 2


def test_hidden_profile_documents_are_isolated(monkeypatch, tmp_path):
    database = _isolate(monkeypatch, tmp_path)
    profile.save_profile(ASHA, 1)
    hidden = dict(ASHA)
    hidden["name"] = "Hidden User"
    profile.save_profile(hidden, 2)
    _insert_document(
        database,
        profile_id=2,
        extracted={"name": "Hidden User", "dob": "1990-01-01"},
        filename="hidden.png",
        reference="DOC-HIDDEN",
    )
    _insert_document(
        database,
        profile_id=1,
        extracted={"name": "Asha Singh", "dob": "1998-05-12"},
        filename="active.png",
        reference="DOC-ACTIVE",
    )

    report = verify_profile_documents_now(1, force=True)
    names = [item["document_name"] for item in report["checks"]]
    assert "hidden.png" not in names
    assert "active.png" in names
    assert "Hidden User" not in json.dumps(report)
    remaining = sqlite3.connect(database).execute(
        "SELECT id, name FROM profile ORDER BY id"
    ).fetchall()
    assert remaining == [(1, "Asha Singh"), (2, "Hidden User")]


def test_profile_dashboard_shows_only_active_profile(monkeypatch, tmp_path):
    client, database = _client(monkeypatch, tmp_path)
    hidden = dict(ASHA)
    hidden["name"] = "Hidden User"
    profile.save_profile(hidden, 2)
    page = client.get("/profile").get_data(as_text=True)
    assert "Asha Singh" in page
    assert "Hidden User" not in page
    assert "Profile Switcher" not in page
    assert "Select Profile" not in page
    assert "Active Profile only" in page
    rows = sqlite3.connect(database).execute("SELECT COUNT(*) FROM profile").fetchone()[0]
    assert rows == 2


def test_verification_api_uses_active_profile_only(monkeypatch, tmp_path):
    client, database = _client(monkeypatch, tmp_path)
    _insert_document(database, extracted={"name": "Asha Kumari Singh"})
    hidden = dict(ASHA)
    hidden["name"] = "Hidden User"
    profile.save_profile(hidden, 2)
    _insert_document(
        database,
        profile_id=2,
        extracted={"name": "Hidden User"},
        filename="hidden.png",
        reference="DOC-H",
    )
    body = client.get("/api/profile/verification").get_json()
    assert body["success"] is True
    assert body["profile_id"] == 1
    assert "Hidden User" not in json.dumps(body)


def test_assisted_filling_blocked_and_allowed_after_resolution(monkeypatch, tmp_path):
    database = _isolate(monkeypatch, tmp_path)
    profile.save_profile(ASHA, 1)
    _insert_document(database, extracted={"name": "Asha Kumari Singh"})

    from app.rendered_assist import assist_verified_profile

    class Closed:
        opened = False

        def open(self, _url):
            self.opened = True
            raise AssertionError("conflicting data must not open a form")

        def apply_ai_guide(self, *args, **kwargs):
            raise AssertionError("conflicting data must not reach Gemini")

    blocked = assist_verified_profile(Closed(), "http://127.0.0.1/form", 1)
    assert blocked["blocked"] is True
    assert blocked["reason"] == "profile_document_mismatch"
    assert blocked["submitted"] is False
    assert blocked["filled_count"] == 0
    assert Closed.opened is False

    updated = dict(ASHA)
    updated["name"] = "Asha Kumari Singh"
    profile.save_profile(updated, 1)
    assert filling_gate(1) is None


def test_direct_browser_route_cannot_bypass_gate(monkeypatch, tmp_path):
    database = _isolate(monkeypatch, tmp_path)
    profile.save_profile(ASHA, 1)
    _insert_document(database, extracted={"name": "Asha Kumari Singh"})

    from app.browser import BrowserSession

    filled = []

    def pretend_fill(self, *args, **kwargs):
        filled.append(True)
        return "<html>filled</html>"

    monkeypatch.setattr(BrowserSession, "_apply_universal_workflow", pretend_fill)
    session = BrowserSession()

    class FakePage:
        url = "http://127.0.0.1/form"

        def content(self):
            return "<html>open</html>"

        def evaluate(self, *_args, **_kwargs):
            return ""

        def is_closed(self):
            return False

    session._page = FakePage()
    html = session.apply_ai_guide(ASHA, profile_id=1, proposer=lambda _prompt: {"available": False})
    assert filled == []
    assert session._handoff_required is True
    assert session._pause_reason == "profile_document_mismatch"
    assert "open" in html
    assert getattr(session, "_verification_block", {}).get("blocked") is True


def test_new_user_can_create_first_profile(monkeypatch, tmp_path):
    database = _isolate(monkeypatch, tmp_path)
    app = Flask(__name__)
    app.config["TESTING"] = True
    app.secret_key = "profile-recon-new"
    from app.profile_ui import register_profile_ui
    from app.document_vault import register_document_vault, register_document_vault_ui
    from app.request_guard import attach_csrf

    register_profile_ui(app)
    register_document_vault(app)
    register_document_vault_ui(app)
    client = attach_csrf(app.test_client())
    with client.session_transaction() as session:
        bind_test_session(session, 202)
    page = client.get("/profile")
    assert page.status_code == 200
    html = page.get_data(as_text=True)
    assert "My Profile" in html
    assert "Hidden User" not in html
    saved = client.post("/profile", data={**ASHA, "csrf_token": "x"}, follow_redirects=True)
    assert saved.status_code == 200
    assert profile.get_profile(1)["name"] == "Asha Singh"
    remaining = sqlite3.connect(database).execute(
        "SELECT id FROM profile ORDER BY id"
    ).fetchall()
    assert remaining == [(1,)]


def test_stale_results_are_replaced_after_source_change(monkeypatch, tmp_path):
    database = _isolate(monkeypatch, tmp_path)
    profile.save_profile(ASHA, 1)
    _insert_document(database, extracted={"name": "Asha Singh", "dob": "1998-05-12"})
    first = verify_profile_documents_now(1, force=True)
    assert first["blocked"] is False
    connection = sqlite3.connect(database)
    connection.execute(
        "UPDATE documents SET extracted_data = ? WHERE profile_id = 1",
        (json.dumps({"name": "Other Person"}),),
    )
    connection.commit()
    connection.close()
    second = verify_profile_documents_now(1, force=False)
    name = next(item for item in second["checks"] if item["field_key"] == "name")
    assert name["status"] == STATUS_MISMATCH
    assert second["blocked"] is True
