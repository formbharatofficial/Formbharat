import io
import sqlite3
from io import BytesIO
from pathlib import Path

from flask import Flask
from PIL import Image

from app import document_vault, profile
from app.document_vault import REVIEW_LIMIT, REVIEW_STATEMENT
from app.form_attachments import (
    attachment_permission,
    plan_attachments,
    review_file_field,
    saved_documents,
)

PNG = b"\x89PNG\r\n\x1a\n"


def _png(color="white"):
    image = Image.new("RGB", (40, 40), color)
    buffer = io.BytesIO()
    image.save(buffer, format="PNG")
    return buffer.getvalue()


def _client(monkeypatch, tmp_path):
    database = tmp_path / "review.db"
    monkeypatch.setattr(document_vault, "DB_PATH", str(database))
    monkeypatch.setattr(document_vault, "STORAGE_DIR", str(tmp_path / "documents"))
    monkeypatch.setattr(profile, "DB_PATH", database)
    monkeypatch.setattr(document_vault, "extract_text", lambda _path: "")
    monkeypatch.delenv("FORMBHARAT_DOCUMENT_KEY", raising=False)
    monkeypatch.delenv("FORMBHARAT_REQUIRE_DOCUMENT_ENCRYPTION", raising=False)
    profile.save_profile({"name": "Owner"}, 1)
    profile.save_profile({"name": "Other"}, 2)
    connection = sqlite3.connect(database)
    connection.executemany(
        "UPDATE profile SET owner_user_id = ? WHERE id = ?",
        [(101, 1), (102, 2)],
    )
    connection.execute(
        """
        CREATE TABLE verified_profile (
            profile_id INTEGER PRIMARY KEY,
            data TEXT NOT NULL,
            verified INTEGER NOT NULL,
            verified_at TEXT
        )
        """
    )
    connection.execute(
        "INSERT INTO verified_profile (profile_id, data, verified) VALUES (1, '{}', 1)"
    )
    connection.commit()
    connection.close()
    app = Flask(__name__)
    app.config["TESTING"] = True
    app.secret_key = "document-review-test"
    document_vault.register_document_vault(app)
    document_vault.register_document_vault_ui(app)
    from app.request_guard import attach_csrf
    from app.testing_access import bind_test_session

    client = attach_csrf(app.test_client())
    with client.session_transaction() as session:
        bind_test_session(session, 101)
    return client, database


def _upload(client, content, name="face.png", doc_type="photo"):
    return client.post(
        "/api/documents/upload",
        data={
            "profile_id": "1",
            "doc_type": doc_type,
            "capture_source": "file",
            "file": (BytesIO(content), name),
        },
        content_type="multipart/form-data",
    )


def _confirm(client, document_id, profile_id=1, statement=REVIEW_STATEMENT):
    return client.post(
        f"/api/documents/{document_id}/review",
        json={
            "profile_id": profile_id,
            "confirm": True,
            "statement": statement,
        },
    )


def _photo_field():
    return {"id": "proof", "name": "proof", "type": "file", "label": "Photograph"}


def test_upload_and_ocr_stay_unreviewed(monkeypatch, tmp_path):
    client, _database = _client(monkeypatch, tmp_path)
    monkeypatch.setattr(document_vault, "extract_text", lambda _path: "Name Asha")

    uploaded = _upload(client, PNG + b"ocr-text")
    assert uploaded.status_code == 200
    listed = client.get("/api/documents/1").get_json()["documents"][0]

    assert listed["verified"] == 0
    assert listed["user_reviewed"] is False
    assert listed["government_verified"] is False
    assert listed["processing_status"] == "processed"
    assert "Asha" in listed["extracted_text"]
    page = client.get("/documents")
    assert page.status_code == 200
    body = page.get_data(as_text=True)
    assert REVIEW_STATEMENT in body
    assert REVIEW_LIMIT in body


def test_owner_confirmation_records_review_without_government_claim(monkeypatch, tmp_path):
    client, database = _client(monkeypatch, tmp_path)
    document_id = _upload(client, PNG + b"owned").get_json()["document_id"]

    refused = _confirm(client, document_id, statement="I confirm this is a government document.")
    assert refused.status_code == 400
    assert refused.get_json()["government_verified"] is False

    confirmed = _confirm(client, document_id)
    body = confirmed.get_json()
    assert confirmed.status_code == 200
    assert body["user_reviewed"] is True
    assert body["verified"] == 0
    assert body["government_verified"] is False
    assert body["official_verification"] is False
    assert body["review_meaning"] == "user_reviewed_not_government_verified"
    assert body["message"] == REVIEW_LIMIT
    assert body["reviewed_by_user_id"] == 101
    assert body["review_profile_id"] == 1
    assert body["review_statement"] == REVIEW_STATEMENT
    assert body["reviewed_at"]

    connection = sqlite3.connect(database)
    profile_flag = connection.execute(
        "SELECT verified FROM verified_profile WHERE profile_id = 1"
    ).fetchone()[0]
    connection.close()
    assert profile_flag == 1

    stored = saved_documents(1)[0]
    assert stored["verified"] is False
    assert stored["user_reviewed"] is True
    field = _photo_field()
    assert attachment_permission(field, stored, 1, consent=False)["reason"] == "consent_required"
    assert attachment_permission(field, stored, 1, consent=True)["allowed"] is True
    assert review_file_field(field, [stored], 1)["status"] == "offer"


def test_another_user_cannot_confirm_someone_elses_document(monkeypatch, tmp_path):
    client, _database = _client(monkeypatch, tmp_path)
    document_id = _upload(client, PNG + b"private").get_json()["document_id"]
    from app.testing_access import bind_test_session

    with client.session_transaction() as session:
        bind_test_session(session, 102)

    denied = _confirm(client, document_id, profile_id=1)
    assert denied.status_code == 403
    with client.session_transaction() as session:
        bind_test_session(session, 101)
    listed = client.get("/api/documents/1").get_json()["documents"][0]
    assert listed["user_reviewed"] is False
    assert listed["verified"] == 0


def test_replacement_and_content_change_clear_review(monkeypatch, tmp_path):
    client, database = _client(monkeypatch, tmp_path)
    first = _upload(client, PNG + b"version-one").get_json()["document_id"]
    assert _confirm(client, first).status_code == 200

    second = _upload(client, PNG + b"version-two", name="face-2.png").get_json()
    assert second["document_version"] == 2
    rows = client.get("/api/documents/1").get_json()["documents"]
    by_id = {row["id"]: row for row in rows}
    assert by_id[first]["user_reviewed"] is False
    assert by_id[second["document_id"]]["user_reviewed"] is False

    assert _confirm(client, second["document_id"]).status_code == 200
    connection = sqlite3.connect(database)
    connection.execute(
        "UPDATE documents SET extracted_data = ? WHERE id = ?",
        ('{"name":"changed"}', second["document_id"]),
    )
    connection.commit()
    connection.close()
    changed = client.get("/api/documents/1").get_json()["documents"]
    reviewed = [row for row in changed if row["id"] == second["document_id"]][0]
    assert reviewed["user_reviewed"] is False
    assert reviewed["reviewed_at"] is None
    assert reviewed["verified"] == 0

    assert _confirm(client, second["document_id"]).status_code == 200
    revoked = client.post(
        f"/api/documents/{second['document_id']}/review/revoke",
        json={"profile_id": 1},
    )
    assert revoked.status_code == 200
    assert revoked.get_json()["user_reviewed"] is False
    assert revoked.get_json()["government_verified"] is False


def test_attachment_stays_consent_gated_and_unsafe_files_stay_blocked(monkeypatch, tmp_path):
    field = _photo_field()
    reviewed = {
        "id": 4,
        "profile_id": 1,
        "doc_type": "photo",
        "filename": "face.png",
        "verified": False,
        "user_reviewed": True,
        "data": _png(),
    }
    unreviewed = dict(reviewed, id=5, user_reviewed=False)
    foreign = dict(reviewed, profile_id=2)
    signature = dict(reviewed, doc_type="signature", filename="sign.png")
    broken = dict(reviewed, id=6, filename="broken.png", data=b"not-an-image")

    assert review_file_field(field, [unreviewed], 1)["status"] == "unverified"
    assert attachment_permission(field, unreviewed, 1, consent=True)["reason"] == "unverified"
    assert attachment_permission(field, foreign, 1, consent=True)["reason"] == "wrong_owner"
    assert attachment_permission(field, signature, 1, consent=True)["reason"] == "type_mismatch"
    assert attachment_permission(field, reviewed, 1, consent=False)["reason"] == "consent_required"

    from app.form_workflow import WorkflowSession

    session = WorkflowSession()
    waiting = plan_attachments(
        [field], [reviewed], tmp_path / "waiting", profile_id=1,
        page_url="http://127.0.0.1/form", consents=session.attachment_consents,
    )
    assert waiting[0]["status"] != "ready"
    assert list((tmp_path / "waiting").rglob("*.jpg")) == []

    session.grant_attachment("http://127.0.0.1/form", field, reviewed["id"], 1)
    ready = plan_attachments(
        [field], [reviewed], tmp_path / "ready", profile_id=1,
        page_url="http://127.0.0.1/form", consents=session.attachment_consents,
    )
    assert ready[0]["status"] == "ready"
    assert ready[0]["permission"] == "verified_owned_and_consented"

    session.grant_attachment("http://127.0.0.1/form", field, broken["id"], 1)
    blocked = plan_attachments(
        [field], [broken], tmp_path / "broken", profile_id=1,
        page_url="http://127.0.0.1/form", consents=session.attachment_consents,
    )
    assert blocked[0]["status"] == "needs_user"
    assert list((tmp_path / "broken").rglob("*.jpg")) == []

    client, _database = _client(monkeypatch, tmp_path)
    rejected = _upload(client, b"not-a-png", name="face.png")
    assert rejected.status_code == 400
    assert document_vault.file_contents_match("face.png", b"not-a-png") is False


def _stored_path(database, document_id):
    connection = sqlite3.connect(database)
    try:
        row = connection.execute(
            "SELECT storage_path, file_hash FROM documents WHERE id = ?",
            (document_id,),
        ).fetchone()
    finally:
        connection.close()
    return row


def _reviewed_row(client, document_id):
    rows = client.get("/api/documents/1").get_json()["documents"]
    return [row for row in rows if row["id"] == document_id][0]


def test_changed_file_bytes_invalidate_review_and_block_attachment(monkeypatch, tmp_path):
    client, database = _client(monkeypatch, tmp_path)
    original = _png()
    document_id = _upload(client, original, name="face.png").get_json()["document_id"]
    assert _confirm(client, document_id).status_code == 200
    path, file_hash = _stored_path(database, document_id)
    replacement = _png("black")
    assert replacement != original
    Path(path).write_bytes(replacement)
    connection = sqlite3.connect(database)
    kept_hash = connection.execute(
        "SELECT file_hash FROM documents WHERE id = ?",
        (document_id,),
    ).fetchone()[0]
    connection.close()
    assert kept_hash == file_hash

    listed = _reviewed_row(client, document_id)
    assert listed["user_reviewed"] is False
    assert listed["verified"] == 0

    from app.form_workflow import WorkflowSession

    field = _photo_field()
    saved = saved_documents(1)
    assert saved[0]["user_reviewed"] is False
    session = WorkflowSession()
    session.grant_attachment("http://127.0.0.1/form", field, document_id, 1)
    planned = plan_attachments(
        [field], saved, tmp_path / "tampered", profile_id=1,
        page_url="http://127.0.0.1/form", consents=session.attachment_consents,
    )
    assert planned[0]["status"] != "ready"
    assert list((tmp_path / "tampered").rglob("*.jpg")) == []
    stale = {
        "id": document_id,
        "profile_id": 1,
        "doc_type": "photo",
        "filename": "face.png",
        "verified": False,
        "user_reviewed": True,
        "file_hash": file_hash,
        "data": replacement,
    }
    session.grant_attachment("http://127.0.0.1/form", field, document_id, 1)
    copied = plan_attachments(
        [field], [stale], tmp_path / "stale", profile_id=1,
        page_url="http://127.0.0.1/form", consents=session.attachment_consents,
    )
    assert copied[0]["status"] != "ready"
    assert copied[0]["reason"] == "the stored file no longer matches the reviewed document"
    assert list((tmp_path / "stale").rglob("*.jpg")) == []


def test_changed_extracted_data_invalidates_review(monkeypatch, tmp_path):
    client, database = _client(monkeypatch, tmp_path)
    document_id = _upload(client, _png(), name="face.png").get_json()["document_id"]
    assert _confirm(client, document_id).status_code == 200
    connection = sqlite3.connect(database)
    connection.execute(
        "UPDATE documents SET extracted_data = ? WHERE id = ?",
        ('{"name":"Someone Else"}', document_id),
    )
    connection.commit()
    connection.close()
    listed = _reviewed_row(client, document_id)
    assert listed["user_reviewed"] is False
    assert listed["extracted_data"] == '{"name":"Someone Else"}'


def test_extracted_text_is_not_shown_in_the_review(monkeypatch, tmp_path):
    client, database = _client(monkeypatch, tmp_path)
    monkeypatch.setattr(document_vault, "extract_text", lambda _path: "Hidden OCR line")
    document_id = _upload(client, _png(), name="face.png").get_json()["document_id"]
    assert _confirm(client, document_id).status_code == 200
    page = document_vault.DOCUMENT_VAULT_PAGE
    assert "item.extracted_text" not in page
    assert "extracted information matches the document I uploaded" in page
    connection = sqlite3.connect(database)
    connection.execute(
        "UPDATE documents SET extracted_text = ? WHERE id = ?",
        ("A different OCR line", document_id),
    )
    connection.commit()
    connection.close()
    listed = _reviewed_row(client, document_id)
    assert listed["extracted_text"] == "A different OCR line"
    assert listed["user_reviewed"] is True


def test_unchanged_reviewed_file_attaches_only_with_consent(monkeypatch, tmp_path):
    client, _database = _client(monkeypatch, tmp_path)
    document_id = _upload(client, _png(), name="face.png").get_json()["document_id"]
    assert _confirm(client, document_id).status_code == 200
    from app.form_workflow import WorkflowSession

    field = _photo_field()
    saved = saved_documents(1)
    assert saved[0]["user_reviewed"] is True
    assert saved[0]["verified"] is False
    session = WorkflowSession()
    waiting = plan_attachments(
        [field], saved, tmp_path / "waiting", profile_id=1,
        page_url="http://127.0.0.1/form", consents=session.attachment_consents,
    )
    assert waiting[0]["status"] != "ready"
    session.grant_attachment("http://127.0.0.1/form", field, document_id, 1)
    ready = plan_attachments(
        [field], saved, tmp_path / "ready", profile_id=1,
        page_url="http://127.0.0.1/form", consents=session.attachment_consents,
    )
    assert ready[0]["status"] == "ready"
    assert Path(ready[0]["path"]).read_bytes().startswith(b"\xff\xd8\xff")
