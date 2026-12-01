"""Profile and legacy sensitive-text encryption tests. No real PII."""

import json
import os
import sqlite3

import pytest
from flask import Flask

from app import (
    document_encryption,
    document_vault,
    profile,
    profile_document_verification,
    sensitive_data_migration,
    verified_profile,
)
from app.document_encryption import TEXT_PREFIX, DocumentStorageError


def _key():
    return "22" * 32


def _isolate(monkeypatch, tmp_path):
    database = tmp_path / "formbharat.db"
    monkeypatch.setattr(profile, "DB_PATH", database)
    monkeypatch.setattr(verified_profile, "DB_PATH", database)
    monkeypatch.setattr(document_vault, "DB_PATH", str(database))
    monkeypatch.setattr(document_vault, "STORAGE_DIR", str(tmp_path / "documents"))
    monkeypatch.setattr(
        profile_document_verification,
        "_db_path",
        lambda: str(database),
    )
    monkeypatch.setenv("FORMBHARAT_DATABASE_PATH", str(database))
    monkeypatch.delenv("FORMBHARAT_REQUIRE_DOCUMENT_ENCRYPTION", raising=False)
    return database


def test_profile_save_stores_ciphertext_and_get_reveals(monkeypatch, tmp_path):
    database = _isolate(monkeypatch, tmp_path)
    monkeypatch.setenv("FORMBHARAT_DOCUMENT_KEY", _key())

    payload = {
        "name": "Test Person Alpha",
        "email": "alpha@example.test",
        "mobile": "9111111111",
        "dob": "1991-02-03",
        "address": "12 Sample Lane",
        "father_name": "Father Alpha",
        "mother_name": "Mother Alpha",
        "country": "in",
    }
    profile.save_profile(payload, 1)
    opened = profile.get_profile(1)
    assert opened["name"] == "Test Person Alpha"
    assert opened["email"] == "alpha@example.test"
    assert opened["father_name"] == "Father Alpha"
    assert opened["country"] == "in"

    row = sqlite3.connect(database).execute(
        "SELECT name, email, mobile, dob, address, father_name, mother_name, country "
        "FROM profile WHERE id = 1"
    ).fetchone()
    assert row[0].startswith(TEXT_PREFIX)
    assert "Test Person Alpha" not in row[0]
    assert row[1].startswith(TEXT_PREFIX)
    assert "alpha@example.test" not in row[1]
    assert row[2].startswith(TEXT_PREFIX)
    assert row[3].startswith(TEXT_PREFIX)
    assert row[4].startswith(TEXT_PREFIX)
    assert row[5].startswith(TEXT_PREFIX)
    assert row[6].startswith(TEXT_PREFIX)
    assert row[7] == "in"


def test_verified_profile_blob_is_encrypted(monkeypatch, tmp_path):
    database = _isolate(monkeypatch, tmp_path)
    monkeypatch.setenv("FORMBHARAT_DOCUMENT_KEY", _key())
    verified_profile.save_verified_profile(
        {"name": "Verified Sample", "email": "verified@example.test"},
        1,
        verified=True,
    )
    assert verified_profile.get_verified_profile(1)["name"] == "Verified Sample"
    stored = sqlite3.connect(database).execute(
        "SELECT data FROM verified_profile WHERE profile_id = 1"
    ).fetchone()[0]
    assert stored.startswith(TEXT_PREFIX)
    assert "Verified Sample" not in stored


def test_required_encryption_rejects_profile_without_key(monkeypatch, tmp_path):
    _isolate(monkeypatch, tmp_path)
    monkeypatch.setenv("FORMBHARAT_REQUIRE_DOCUMENT_ENCRYPTION", "1")
    monkeypatch.delenv("FORMBHARAT_DOCUMENT_KEY", raising=False)
    with pytest.raises(DocumentStorageError):
        profile.save_profile({"name": "Should Not Save"}, 1)


def test_invalid_key_rejects_profile_write(monkeypatch, tmp_path):
    _isolate(monkeypatch, tmp_path)
    monkeypatch.setenv("FORMBHARAT_REQUIRE_DOCUMENT_ENCRYPTION", "1")
    monkeypatch.setenv("FORMBHARAT_DOCUMENT_KEY", "not-valid-key")
    with pytest.raises(DocumentStorageError):
        profile.save_profile({"name": "Should Not Save"}, 1)


def test_legacy_profile_and_ocr_migration(monkeypatch, tmp_path):
    database = _isolate(monkeypatch, tmp_path)
    monkeypatch.setenv("FORMBHARAT_DOCUMENT_KEY", _key())
    monkeypatch.setattr(
        sensitive_data_migration,
        "backup_directory",
        lambda: tmp_path / "secure_backups",
    )

    profile.init_db()
    document_vault.init_db()
    verified_profile.init_verified_profile_db()
    conn = sqlite3.connect(database)
    conn.execute(
        "INSERT INTO profile (id, name, email, country) VALUES (1, ?, ?, 'in')",
        ("Legacy Name", "legacy@example.test"),
    )
    conn.execute(
        """
        INSERT INTO verified_profile (profile_id, data, verified)
        VALUES (1, ?, 1)
        """,
        (json.dumps({"name": "Legacy Name", "email": "legacy@example.test"}),),
    )
    conn.execute(
        """
        INSERT INTO documents (
            profile_id, doc_type, original_filename, storage_path,
            file_size, mime_type, file_hash, extracted_text, extracted_data,
            created_at, updated_at, document_reference
        ) VALUES (
            1, 'other', 'x.pdf', 'x.pdf', 1, 'application/pdf', 'hash',
            'OCR line Legacy Name', '{"name":"Legacy Name"}',
            '2020-01-01', '2020-01-01', 'DOC-TESTLEGACY1'
        )
        """
    )
    conn.commit()
    conn.close()

    result = sensitive_data_migration.migrate_sensitive_data(
        create_backup=True, source=database
    )
    assert result["skipped"] is False
    assert result["backup"]
    assert os.path.isfile(result["backup"])

    assert profile.get_profile(1)["name"] == "Legacy Name"
    assert verified_profile.get_verified_profile(1)["name"] == "Legacy Name"
    ocr = sqlite3.connect(database).execute(
        "SELECT extracted_text, extracted_data FROM documents LIMIT 1"
    ).fetchone()
    assert ocr[0].startswith(TEXT_PREFIX)
    assert ocr[1].startswith(TEXT_PREFIX)
    assert document_encryption.reveal_text(ocr[0]) == "OCR line Legacy Name"
    assert "Legacy Name" in document_encryption.reveal_text(ocr[1])

    row = sqlite3.connect(database).execute(
        "SELECT name, email FROM profile WHERE id = 1"
    ).fetchone()
    assert row[0].startswith(TEXT_PREFIX)
    assert "Legacy Name" not in row[0]

    again = sensitive_data_migration.migrate_sensitive_data(
        create_backup=False, source=database
    )
    assert again["skipped"] is True


def test_field_checks_store_encrypted_values(monkeypatch, tmp_path):
    database = _isolate(monkeypatch, tmp_path)
    monkeypatch.setenv("FORMBHARAT_DOCUMENT_KEY", _key())
    profile_document_verification.init_verification_db()
    report = {
        "profile_id": 1,
        "owner_user_id": 1,
        "overall": "matched",
        "overall_en": "ok",
        "overall_hi": "ok",
        "matched": 1,
        "conflicts": 0,
        "review": 0,
        "critical_count": 0,
        "document_count": 1,
        "blocked": False,
        "checks": [
            {
                "document_id": 1,
                "document_type": "aadhaar",
                "document_name": "card.pdf",
                "field_key": "name",
                "status": "matched",
                "profile_value": "Field Check Person",
                "document_value": "Field Check Person",
                "reason_en": "match",
                "reason_hi": "match",
                "critical": False,
                "provenance": "ocr",
            }
        ],
    }
    profile_document_verification._persist(report, "fp-test")
    stored = sqlite3.connect(database).execute(
        "SELECT profile_value, document_value FROM profile_document_field_checks"
    ).fetchone()
    assert stored[0].startswith(TEXT_PREFIX)
    assert "Field Check Person" not in stored[0]
    assert stored[1].startswith(TEXT_PREFIX)
    cached = profile_document_verification._cached(1, "fp-test")
    assert cached["checks"][0]["profile_value"] == "Field Check Person"


def test_cross_account_profile_remains_forbidden(monkeypatch, tmp_path):
    from app.ownership import profile_owner
    from app.test_account_guardian_encryption import _account_client

    monkeypatch.setenv("FORMBHARAT_DOCUMENT_KEY", _key())
    monkeypatch.setenv("FORMBHARAT_SLOT_CLAIM_CODE", "claim-test-code")
    client = _account_client(monkeypatch, tmp_path)

    assert client.post(
        "/api/account/register",
        json={
            "email": "owner-a@example.test",
            "password": "correct-horse1",
            "full_name": "Owner A",
        },
    ).status_code == 200
    claimed = client.post(
        "/api/profile/1/claim",
        json={"claim_code": "claim-test-code", "confirm_claim": True},
    )
    assert claimed.status_code == 200
    assert profile_owner(1) is not None
    profile.save_profile({"name": "Owner A Private"}, 1)

    other = _account_client(monkeypatch, tmp_path)
    assert other.post(
        "/api/account/register",
        json={
            "email": "owner-b@example.test",
            "password": "correct-horse1",
            "full_name": "Owner B",
        },
    ).status_code == 200
    denied = other.get("/api/profile/1")
    assert denied.status_code == 403
    assert "Owner A Private" not in denied.get_data(as_text=True)
