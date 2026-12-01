import sqlite3
from io import BytesIO

from flask import Flask

PNG = b"\x89PNG\r\n\x1a\n"
JPEG = b"\xff\xd8\xff"

from app import document_vault
from app import profile


def _table_columns(db_path):
    conn = sqlite3.connect(db_path)
    try:
        return {
            row[1] for row in conn.execute("PRAGMA table_info(documents)")
        }
    finally:
        conn.close()


def _document_client(monkeypatch, tmp_path, saved_profile_ids=()):
    db_path = tmp_path / "formbharat.db"
    monkeypatch.setattr(document_vault, "DB_PATH", str(db_path))
    monkeypatch.setattr(document_vault, "STORAGE_DIR", str(tmp_path / "documents"))
    monkeypatch.setattr(profile, "DB_PATH", db_path)
    monkeypatch.setattr(document_vault, "extract_text", lambda _path: "")

    for profile_id in saved_profile_ids:
        profile.save_profile({"name": f"User {profile_id}"}, profile_id)

    if saved_profile_ids:
        connection = sqlite3.connect(db_path)
        try:
            connection.executemany(
                "UPDATE profile SET owner_user_id = ? WHERE id = ?",
                [(101 if profile_id == 1 else 102, profile_id) for profile_id in saved_profile_ids],
            )
            connection.commit()
        finally:
            connection.close()

    app = Flask(__name__)
    app.config["TESTING"] = True
    app.secret_key = "document-test"
    document_vault.register_document_vault(app)
    from app.request_guard import attach_csrf
    client = attach_csrf(app.test_client())
    from app.testing_access import bind_test_session
    with client.session_transaction() as session:
        bind_test_session(session, 101)
    return client


def test_vault_registration_creates_documents_table_for_a_fresh_database(
    monkeypatch, tmp_path
):
    db_path = tmp_path / "formbharat.db"
    monkeypatch.setattr(document_vault, "DB_PATH", str(db_path))
    monkeypatch.setattr(document_vault, "STORAGE_DIR", str(tmp_path / "documents"))

    document_vault.register_document_vault(Flask(__name__))

    assert _table_columns(db_path) == {
        "id",
        "profile_id",
        "doc_type",
        "original_filename",
        "storage_path",
        "mime_type",
        "file_hash",
        "extracted_text",
        "extracted_data",
        "verified",
        "created_at",
        "updated_at",
        "document_version",
        "document_reference",
        "processing_status",
        "file_size",
        "capture_source",
        "user_reviewed",
        "reviewed_at",
        "reviewed_by_user_id",
        "review_profile_id",
        "review_file_hash",
        "review_content_hash",
        "review_statement",
    }


def test_init_db_preserves_a_compatible_existing_database(
    monkeypatch, tmp_path
):
    db_path = tmp_path / "formbharat.db"
    monkeypatch.setattr(document_vault, "DB_PATH", str(db_path))
    document_vault.init_db()

    conn = sqlite3.connect(db_path)
    conn.execute(
        """
        INSERT INTO documents (
            profile_id, doc_type, original_filename, storage_path,
            mime_type, file_hash, extracted_text, extracted_data,
            verified, created_at, updated_at, document_reference
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            1, "identity", "aadhaar.png", "/tmp/aadhaar.png",
            "image/png", "hash", "OCR text", '{"name": "Asha"}',
            1, "2026-08-29T00:00:00", "2026-08-29T00:00:00",
            "DOC-COMPATIBLE",
        ),
    )
    conn.commit()
    conn.close()

    document_vault.init_db()

    conn = document_vault.get_db()
    try:
        row = conn.execute("SELECT * FROM documents").fetchone()
    finally:
        conn.close()

    assert row["profile_id"] == 1
    assert row["doc_type"] == "identity"
    assert row["original_filename"] == "aadhaar.png"
    assert row["extracted_data"] == '{"name": "Asha"}'
    assert row["verified"] == 1
    assert row["document_version"] == 1
    assert row["document_reference"] == "DOC-COMPATIBLE"


def test_init_db_adds_a_default_version_to_existing_documents(
    monkeypatch, tmp_path
):
    db_path = tmp_path / "formbharat.db"
    monkeypatch.setattr(document_vault, "DB_PATH", str(db_path))

    conn = sqlite3.connect(db_path)
    conn.execute(
        """
        CREATE TABLE documents (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            profile_id INTEGER,
            doc_type TEXT NOT NULL,
            original_filename TEXT NOT NULL,
            storage_path TEXT NOT NULL,
            mime_type TEXT,
            file_hash TEXT,
            extracted_text TEXT,
            extracted_data TEXT,
            verified INTEGER DEFAULT 0,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        )
        """
    )
    conn.execute(
        """
        INSERT INTO documents (
            profile_id, doc_type, original_filename, storage_path,
            created_at, updated_at
        ) VALUES (1, 'identity', 'existing.png', '/tmp/existing.png', 'then', 'now')
        """
    )
    conn.commit()
    conn.close()

    document_vault.init_db()

    conn = document_vault.get_db()
    try:
        row = conn.execute("SELECT * FROM documents").fetchone()
    finally:
        conn.close()

    assert row["original_filename"] == "existing.png"
    assert row["document_version"] == 1
    assert row["document_reference"].startswith("DOC-")


def test_document_metadata_can_be_stored_and_read(monkeypatch, tmp_path):
    db_path = tmp_path / "formbharat.db"
    monkeypatch.setattr(document_vault, "DB_PATH", str(db_path))
    document_vault.init_db()

    conn = document_vault.get_db()
    try:
        conn.execute(
            """
            INSERT INTO documents (
                profile_id, doc_type, original_filename, storage_path,
                mime_type, file_hash, extracted_text, extracted_data,
                verified, created_at, updated_at, document_reference
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                2, "education", "marksheet.pdf", "/tmp/marksheet.pdf",
                "application/pdf", "metadata-hash", "Extracted marks",
                '{"class": "10"}', 0,
                "2026-08-29T00:00:00", "2026-08-29T01:00:00",
                "DOC-METADATA",
            ),
        )
        conn.commit()
        row = conn.execute(
            """
            SELECT profile_id, doc_type, original_filename, mime_type,
                   file_hash, extracted_text, extracted_data, verified,
                   created_at, updated_at, document_reference
            FROM documents WHERE file_hash = ?
            """,
            ("metadata-hash",),
        ).fetchone()
    finally:
        conn.close()

    assert dict(row) == {
        "profile_id": 2,
        "doc_type": "education",
        "original_filename": "marksheet.pdf",
        "mime_type": "application/pdf",
        "file_hash": "metadata-hash",
        "extracted_text": "Extracted marks",
        "extracted_data": '{"class": "10"}',
        "verified": 0,
        "created_at": "2026-08-29T00:00:00",
        "updated_at": "2026-08-29T01:00:00",
        "document_reference": "DOC-METADATA",
    }


def test_upload_links_document_to_an_existing_profile(monkeypatch, tmp_path):
    client = _document_client(monkeypatch, tmp_path, saved_profile_ids=(1,))

    response = client.post(
        "/api/documents/upload",
        data={
            "profile_id": "1",
            "doc_type": "identity",
            "file": (BytesIO(PNG + b"document content"), "identity.png"),
        },
        content_type="multipart/form-data",
    )

    assert response.status_code == 200
    uploaded = response.get_json()
    document_id = uploaded["document_id"]
    assert uploaded["document_version"] == 1
    assert uploaded["document_reference"].startswith("DOC-")
    assert uploaded["document_reference"] != str(document_id)
    listed = client.get("/api/documents/1").get_json()
    assert listed["count"] == 1
    assert listed["documents"][0]["id"] == document_id
    assert listed["documents"][0]["profile_id"] == 1
    assert listed["documents"][0]["document_version"] == 1
    assert listed["documents"][0]["document_reference"] == uploaded["document_reference"]


def test_uploading_a_replacement_preserves_the_previous_version(
    monkeypatch, tmp_path
):
    client = _document_client(monkeypatch, tmp_path, saved_profile_ids=(1,))

    first = client.post(
        "/api/documents/upload",
        data={
            "profile_id": "1",
            "doc_type": "identity",
            "file": (BytesIO(PNG + b"first document"), "identity-v1.png"),
        },
        content_type="multipart/form-data",
    ).get_json()
    second_response = client.post(
        "/api/documents/upload",
        data={
            "profile_id": "1",
            "doc_type": "identity",
            "file": (BytesIO(PNG + b"replacement document"), "identity-v2.png"),
        },
        content_type="multipart/form-data",
    )

    assert second_response.status_code == 200
    second = second_response.get_json()
    assert first["document_version"] == 1
    assert second["document_version"] == 2
    assert second["document_id"] != first["document_id"]
    assert first["document_reference"] != second["document_reference"]

    documents = client.get("/api/documents/1").get_json()["documents"]
    assert [document["document_version"] for document in documents] == [2, 1]
    assert documents[0]["original_filename"] == "identity-v2.png"
    assert documents[1]["original_filename"] == "identity-v1.png"
    assert documents[0]["file_hash"] != documents[1]["file_hash"]
    assert [document["document_reference"] for document in documents] == [
        second["document_reference"], first["document_reference"]
    ]


def test_upload_rejects_invalid_or_non_existing_profile_id(monkeypatch, tmp_path):
    client = _document_client(monkeypatch, tmp_path, saved_profile_ids=(1,))

    for profile_id in ("2", "6", "not-a-profile"):
        response = client.post(
            "/api/documents/upload",
            data={
                "profile_id": profile_id,
                "doc_type": "identity",
                "file": (BytesIO(PNG + b"document content"), "identity.png"),
            },
            content_type="multipart/form-data",
        )

        assert response.status_code == 400
        assert response.get_json() == {
            "success": False,
            "error": "profile_id must refer to an existing valid profile",
        }


def test_camera_upload_is_stored_separately_from_file_upload(monkeypatch, tmp_path):
    client = _document_client(monkeypatch, tmp_path, saved_profile_ids=(1,))

    response = client.post(
        "/api/documents/upload",
        data={
            "profile_id": "1",
            "doc_type": "aadhaar",
            "capture_source": "camera",
            "file": (BytesIO(JPEG + b"camera-bytes"), "aadhaar.jpg"),
        },
        content_type="multipart/form-data",
    )

    body = response.get_json()
    assert response.status_code == 200
    assert body["capture_source"] == "camera"
    stored = client.get("/api/documents/1").get_json()["documents"][0]
    assert stored["capture_source"] == "camera"


def test_invalid_capture_source_is_rejected(monkeypatch, tmp_path):
    client = _document_client(monkeypatch, tmp_path, saved_profile_ids=(1,))

    response = client.post(
        "/api/documents/upload",
        data={
            "profile_id": "1",
            "doc_type": "aadhaar",
            "capture_source": "scanner",
            "file": (BytesIO(JPEG + b"camera-bytes"), "aadhaar.jpg"),
        },
        content_type="multipart/form-data",
    )

    assert response.status_code == 400
    assert client.get("/api/documents/1").get_json()["count"] == 0


def test_preview_does_not_store_a_document(monkeypatch, tmp_path):
    client = _document_client(monkeypatch, tmp_path, saved_profile_ids=(1,))

    response = client.post(
        "/api/documents/preview",
        data={
            "profile_id": "1",
            "doc_type": "aadhaar",
            "capture_source": "camera",
            "file": (BytesIO(JPEG + b"preview-bytes"), "aadhaar.jpg"),
        },
        content_type="multipart/form-data",
    )

    body = response.get_json()
    assert response.status_code == 200
    assert body["stored"] is False
    assert body["preview"]["filename"] == "aadhaar.jpg"
    assert body["preview"]["capture_source"] == "camera"
    assert body["preview"]["file_size"] == len(JPEG + b"preview-bytes")
    listed = client.get("/api/documents/1").get_json()
    assert listed["count"] == 0


def test_unknown_document_type_is_rejected(monkeypatch, tmp_path):
    client = _document_client(monkeypatch, tmp_path, saved_profile_ids=(1,))

    response = client.post(
        "/api/documents/upload",
        data={
            "profile_id": "1",
            "doc_type": "passport",
            "file": (BytesIO(PNG + b"document content"), "passport.png"),
        },
        content_type="multipart/form-data",
    )

    assert response.status_code == 400
    assert response.get_json()["success"] is False


def test_ocr_failure_is_stored_as_failed_processing(monkeypatch, tmp_path):
    db_path = tmp_path / "formbharat.db"
    monkeypatch.setattr(document_vault, "DB_PATH", str(db_path))
    monkeypatch.setattr(document_vault, "STORAGE_DIR", str(tmp_path / "documents"))
    monkeypatch.setattr(profile, "DB_PATH", db_path)

    def _fail(_path):
        raise RuntimeError("ocr unavailable")

    monkeypatch.setattr(document_vault, "extract_text", _fail)
    profile.save_profile({"name": "User 1"}, 1)
    app = Flask(__name__)
    app.config["TESTING"] = True
    app.secret_key = "document-ocr-test"
    document_vault.register_document_vault(app)
    from app.request_guard import attach_csrf
    client = attach_csrf(app.test_client())
    connection = sqlite3.connect(db_path)
    connection.execute("UPDATE profile SET owner_user_id = 101 WHERE id = 1")
    connection.commit()
    connection.close()
    from app.testing_access import bind_test_session
    with client.session_transaction() as session:
        bind_test_session(session, 101)

    response = client.post(
        "/api/documents/upload",
        data={
            "profile_id": "1",
            "doc_type": "aadhaar",
            "file": (BytesIO(PNG + b"aadhaar bytes"), "aadhaar.png"),
        },
        content_type="multipart/form-data",
    )

    body = response.get_json()
    assert response.status_code == 200
    assert body["processing_status"] == "failed"
    stored = client.get("/api/documents/1").get_json()["documents"][0]
    assert stored["processing_status"] == "failed"
    assert stored["verified"] == 0
    assert stored["file_size"] == len(PNG + b"aadhaar bytes")


def test_deleting_a_document_clears_verified_profile(monkeypatch, tmp_path):
    client = _document_client(monkeypatch, tmp_path, saved_profile_ids=(1,))
    db_path = tmp_path / "formbharat.db"
    conn = sqlite3.connect(db_path)
    conn.execute(
        """
        CREATE TABLE verified_profile (
            profile_id INTEGER PRIMARY KEY,
            data TEXT NOT NULL,
            verified INTEGER NOT NULL,
            verified_at TEXT
        )
        """
    )
    conn.execute(
        "INSERT INTO verified_profile (profile_id, data, verified) VALUES (1, '{}', 1)"
    )
    conn.commit()
    conn.close()

    uploaded = client.post(
        "/api/documents/upload",
        data={
            "profile_id": "1",
            "doc_type": "aadhaar",
            "file": (BytesIO(PNG + b"aadhaar bytes"), "aadhaar.png"),
        },
        content_type="multipart/form-data",
    ).get_json()

    deleted = client.delete(
        f"/api/documents/{uploaded['document_id']}?profile_id=1"
    )
    assert deleted.status_code == 200

    conn = sqlite3.connect(db_path)
    verified = conn.execute(
        "SELECT verified FROM verified_profile WHERE profile_id = 1"
    ).fetchone()[0]
    conn.close()
    assert verified == 0


def test_replacing_a_document_clears_verified_profile(monkeypatch, tmp_path):
    client = _document_client(monkeypatch, tmp_path, saved_profile_ids=(1,))
    db_path = tmp_path / "formbharat.db"
    conn = sqlite3.connect(db_path)
    conn.execute(
        """
        CREATE TABLE verified_profile (
            profile_id INTEGER PRIMARY KEY,
            data TEXT NOT NULL,
            verified INTEGER NOT NULL,
            verified_at TEXT
        )
        """
    )
    conn.execute(
        "INSERT INTO verified_profile (profile_id, data, verified) VALUES (1, '{}', 1)"
    )
    conn.commit()
    conn.close()

    client.post(
        "/api/documents/upload",
        data={
            "profile_id": "1",
            "doc_type": "aadhaar",
            "file": (BytesIO(PNG + b"first aadhaar"), "aadhaar-v1.png"),
        },
        content_type="multipart/form-data",
    )
    conn = sqlite3.connect(db_path)
    conn.execute("UPDATE verified_profile SET verified = 1 WHERE profile_id = 1")
    conn.commit()
    conn.close()

    second = client.post(
        "/api/documents/upload",
        data={
            "profile_id": "1",
            "doc_type": "aadhaar",
            "file": (BytesIO(PNG + b"second aadhaar"), "aadhaar-v2.png"),
        },
        content_type="multipart/form-data",
    )
    assert second.status_code == 200
    assert second.get_json()["document_version"] == 2

    conn = sqlite3.connect(db_path)
    verified = conn.execute(
        "SELECT verified FROM verified_profile WHERE profile_id = 1"
    ).fetchone()[0]
    conn.close()
    assert verified == 0


def test_document_file_stays_with_its_profile(monkeypatch, tmp_path):
    client = _document_client(monkeypatch, tmp_path, saved_profile_ids=(1, 2))
    uploaded = client.post(
        "/api/documents/upload",
        data={
            "profile_id": "1",
            "doc_type": "identity",
            "file": (BytesIO(PNG + b"owned"), "owned.png"),
        },
        content_type="multipart/form-data",
    )
    document_id = uploaded.get_json()["document_id"]

    foreign = client.get(f"/api/documents/file/{document_id}?profile_id=2")
    owned = client.get(f"/api/documents/file/{document_id}?profile_id=1")
    other_response = client.get("/api/documents/2")

    assert uploaded.status_code == 200
    assert foreign.status_code == 403
    assert owned.status_code == 200
    assert other_response.status_code == 403


def test_new_ocr_is_stored_with_prefix_and_legacy_ocr_stays_hidden(
    monkeypatch, tmp_path
):
    from app.document_encryption import TEXT_PREFIX, protect_text
    from app.testing_access import bind_test_session

    monkeypatch.setenv("FORMBHARAT_DOCUMENT_KEY", "11" * 32)
    monkeypatch.setenv("FORMBHARAT_REQUIRE_DOCUMENT_ENCRYPTION", "1")
    client = _document_client(monkeypatch, tmp_path, saved_profile_ids=(1, 2))
    monkeypatch.setattr(document_vault, "extract_text", lambda _path: "Fresh OCR line")

    uploaded = client.post(
        "/api/documents/upload",
        data={
            "profile_id": "1",
            "doc_type": "identity",
            "file": (BytesIO(PNG + b"fresh-ocr"), "identity.png"),
        },
        content_type="multipart/form-data",
    )
    assert uploaded.status_code == 200

    db_path = tmp_path / "formbharat.db"
    connection = sqlite3.connect(db_path)
    connection.execute(
        """
        INSERT INTO documents (
            profile_id, doc_type, original_filename, storage_path,
            mime_type, file_hash, extracted_text, extracted_data,
            verified, created_at, updated_at, document_reference
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            1, "other", "legacy.png", "/tmp/legacy.png",
            "image/png", "legacy-hash", "Legacy OCR secret",
            '{"name": "Legacy OCR secret"}',
            0, "2026-08-01T00:00:00", "2026-08-01T00:00:00",
            "DOC-LEGACY",
        ),
    )
    connection.execute(
        """
        INSERT INTO documents (
            profile_id, doc_type, original_filename, storage_path,
            mime_type, file_hash, extracted_text, extracted_data,
            verified, created_at, updated_at, document_reference
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            1, "pan", "kept.png", "/tmp/kept.png",
            "image/png", "kept-hash", protect_text("Kept OCR line"),
            protect_text('{"name": "Kept"}'),
            0, "2026-08-02T00:00:00", "2026-08-02T00:00:00",
            "DOC-KEPT",
        ),
    )
    connection.commit()
    fresh = connection.execute(
        """
        SELECT extracted_text, extracted_data FROM documents
        WHERE original_filename = ?
        """,
        ("identity.png",),
    ).fetchone()
    legacy = connection.execute(
        "SELECT extracted_text FROM documents WHERE document_reference = ?",
        ("DOC-LEGACY",),
    ).fetchone()
    connection.close()

    assert fresh[0].startswith(TEXT_PREFIX)
    assert fresh[1].startswith(TEXT_PREFIX)
    assert "Fresh OCR line" not in fresh[0]
    assert legacy[0] == "Legacy OCR secret"

    listed = client.get("/api/documents/1")
    payload = listed.get_data(as_text=True)
    assert listed.status_code == 200
    assert "Fresh OCR line" in payload
    assert "Kept OCR line" in payload
    assert "Legacy OCR secret" not in payload

    with client.session_transaction() as session:
        bind_test_session(session, 102)
    denied = client.get("/api/documents/1")
    denied_body = denied.get_data(as_text=True)
    assert denied.status_code == 403
    assert "Fresh OCR line" not in denied_body
    assert "Kept OCR line" not in denied_body
    assert "Legacy OCR secret" not in denied_body


def test_anonymous_document_reads_are_rejected(monkeypatch, tmp_path):
    client = _document_client(monkeypatch, tmp_path, saved_profile_ids=(1,))
    anonymous = client.application.test_client()
    assert anonymous.get("/api/documents/1").status_code == 403


def _stored_files(tmp_path):
    root = tmp_path / "documents"
    return [path for path in root.rglob("*") if path.is_file()]


def test_duplicate_upload_keeps_the_original_encrypted_file(monkeypatch, tmp_path):
    monkeypatch.setenv("FORMBHARAT_DOCUMENT_KEY", "22" * 32)
    monkeypatch.setenv("FORMBHARAT_REQUIRE_DOCUMENT_ENCRYPTION", "1")
    client = _document_client(monkeypatch, tmp_path, saved_profile_ids=(1, 2))
    payload = PNG + b"same-bytes"
    first = client.post(
        "/api/documents/upload",
        data={
            "profile_id": "1",
            "doc_type": "other",
            "file": (BytesIO(payload), "original.png"),
        },
        content_type="multipart/form-data",
    )
    assert first.status_code == 200
    created = first.get_json()
    assert created["message"] == "Document uploaded successfully"
    stored = _stored_files(tmp_path)
    assert len(stored) == 1
    original_bytes = stored[0].read_bytes()
    assert original_bytes.startswith(b"FBDOC1")

    duplicate = client.post(
        "/api/documents/upload",
        data={
            "profile_id": "1",
            "doc_type": "other",
            "file": (BytesIO(payload), "copy.png"),
        },
        content_type="multipart/form-data",
    )
    assert duplicate.status_code == 200
    again = duplicate.get_json()
    assert again["message"] == "Document already exists"
    assert again["document_id"] == created["document_id"]
    assert again["document_reference"] == created["document_reference"]
    assert stored[0].read_bytes() == original_bytes
    assert _stored_files(tmp_path) == stored

    listed = client.get("/api/documents/1").get_json()
    assert listed["count"] == 1
    assert listed["documents"][0]["id"] == created["document_id"]
    downloaded = client.get(
        f"/api/documents/file/{created['document_id']}?profile_id=1"
    )
    assert downloaded.status_code == 200
    assert downloaded.data == payload
    assert client.get(
        f"/api/documents/file/{created['document_id']}?profile_id=2"
    ).status_code == 403
    assert client.get("/api/documents/2").status_code == 403


def test_failed_upload_leaves_no_orphan_and_keeps_the_saved_file(monkeypatch, tmp_path):
    monkeypatch.setenv("FORMBHARAT_DOCUMENT_KEY", "22" * 32)
    monkeypatch.setenv("FORMBHARAT_REQUIRE_DOCUMENT_ENCRYPTION", "1")
    client = _document_client(monkeypatch, tmp_path, saved_profile_ids=(1,))
    saved = PNG + b"kept"
    first = client.post(
        "/api/documents/upload",
        data={
            "profile_id": "1",
            "doc_type": "other",
            "file": (BytesIO(saved), "kept.png"),
        },
        content_type="multipart/form-data",
    )
    assert first.status_code == 200
    document_id = first.get_json()["document_id"]
    original = _stored_files(tmp_path)[0].read_bytes()

    def fail(_conn):
        raise RuntimeError("reference failed")

    monkeypatch.setattr(document_vault, "_generate_document_reference", fail)
    failed = client.post(
        "/api/documents/upload",
        data={
            "profile_id": "1",
            "doc_type": "other",
            "file": (BytesIO(PNG + b"orphan"), "orphan.png"),
        },
        content_type="multipart/form-data",
    )
    assert failed.status_code == 500
    remaining = _stored_files(tmp_path)
    assert len(remaining) == 1
    assert remaining[0].read_bytes() == original
    assert not any(path.name.endswith(".upload") for path in remaining)
    downloaded = client.get(f"/api/documents/file/{document_id}?profile_id=1")
    assert downloaded.status_code == 200
    assert downloaded.data == saved
