"""Migrate legacy plaintext sensitive rows to FBTEXT1 ciphertext.

Uses FORMBHARAT_DOCUMENT_KEY via document_encryption.protect_text. Already
prefixed values are left unchanged. Each pass is transactional: on failure the
connection rolls back and original cells stay as they were.

A lost or rotated key cannot decrypt rows sealed with a previous key. Keep the
key outside the repository. Database backups still contain personal data —
store them outside the checkout.
"""

from __future__ import annotations

import hashlib
import json
import os
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

from app.document_encryption import (
    DocumentStorageError,
    TEXT_PREFIX,
    encryption_status,
    is_protected_text,
    seal_legacy_text,
)
from app.profile import PROFILE_FIELDS
from app.runtime_config import REPO_ROOT, database_path


MIGRATION_NAME = "sensitive_text_fbtext1_v1"
_SECURE_BACKUP_DIR = REPO_ROOT.parent / "FormBharat_SECURE_BACKUPS"


def backup_directory():
    """Local folder outside the git checkout for timestamped DB copies."""
    return _SECURE_BACKUP_DIR


def create_database_backup(source=None):
    """Copy the SQLite file to a timestamped path. Returns the backup Path."""
    db = Path(source) if source is not None else Path(database_path())
    if not db.is_file():
        raise FileNotFoundError("database file is not present")
    destination_dir = backup_directory()
    destination_dir.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(destination_dir, 0o700)
    except OSError:
        pass
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
    destination = destination_dir / f"FormBharat_DB_BACKUP_{stamp}.db"
    # Snapshot a consistent DB even if writers are open.
    source_conn = sqlite3.connect(f"file:{db.as_posix()}?mode=ro", uri=True)
    try:
        backup_conn = sqlite3.connect(destination)
        try:
            source_conn.backup(backup_conn)
            backup_conn.commit()
        finally:
            backup_conn.close()
    finally:
        source_conn.close()
    try:
        os.chmod(destination, 0o600)
    except OSError:
        pass
    return destination.resolve()


def _table_exists(conn, name):
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
        (name,),
    ).fetchone()
    return row is not None


def _columns(conn, table):
    return {row[1] for row in conn.execute(f"PRAGMA table_info({table})")}


def _ensure_meta(conn):
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS formbharat_migrations (
            name TEXT PRIMARY KEY,
            applied_at TEXT NOT NULL,
            details TEXT NOT NULL DEFAULT '{}'
        )
        """
    )


def migration_already_recorded(conn):
    _ensure_meta(conn)
    row = conn.execute(
        "SELECT 1 FROM formbharat_migrations WHERE name = ?",
        (MIGRATION_NAME,),
    ).fetchone()
    return row is not None


def _record_migration(conn, details):
    _ensure_meta(conn)
    conn.execute(
        """
        INSERT INTO formbharat_migrations (name, applied_at, details)
        VALUES (?, ?, ?)
        ON CONFLICT(name) DO UPDATE SET
            applied_at = excluded.applied_at,
            details = excluded.details
        """,
        (
            MIGRATION_NAME,
            datetime.now(timezone.utc).isoformat(),
            details,
        ),
    )


def _pending_profile_cells(conn):
    if not _table_exists(conn, "profile"):
        return []
    present = [field for field in PROFILE_FIELDS if field in _columns(conn, "profile")]
    if not present:
        return []
    rows = conn.execute(
        f"SELECT id, {', '.join(present)} FROM profile"
    ).fetchall()
    pending = []
    for row in rows:
        profile_id = row[0]
        for index, field in enumerate(present):
            value = row[index + 1]
            if value is None or value == "":
                continue
            text = str(value)
            if field == "country" and text in {"", "in"}:
                continue
            if is_protected_text(text):
                continue
            pending.append((profile_id, field, text))
    return pending


def _pending_verified(conn):
    if not _table_exists(conn, "verified_profile"):
        return []
    rows = conn.execute("SELECT profile_id, data FROM verified_profile").fetchall()
    pending = []
    for profile_id, data in rows:
        text = "" if data is None else str(data)
        if text in {"", "{}"} or is_protected_text(text):
            continue
        pending.append((profile_id, text))
    return pending


def _pending_field_checks(conn):
    if not _table_exists(conn, "profile_document_field_checks"):
        return []
    cols = _columns(conn, "profile_document_field_checks")
    if "profile_value" not in cols or "document_value" not in cols:
        return []
    rows = conn.execute(
        "SELECT id, profile_value, document_value FROM profile_document_field_checks"
    ).fetchall()
    pending = []
    for row_id, profile_value, document_value in rows:
        for column, value in (
            ("profile_value", profile_value),
            ("document_value", document_value),
        ):
            text = "" if value is None else str(value)
            if text == "" or is_protected_text(text):
                continue
            pending.append((row_id, column, text))
    return pending


def _pending_documents(conn):
    if not _table_exists(conn, "documents"):
        return []
    cols = _columns(conn, "documents")
    needed = {"extracted_text", "extracted_data"}
    if not needed.issubset(cols):
        return []
    select = [
        "id",
        "extracted_text",
        "extracted_data",
        "file_hash" if "file_hash" in cols else "'' AS file_hash",
        "user_reviewed" if "user_reviewed" in cols else "0 AS user_reviewed",
        "review_content_hash" if "review_content_hash" in cols else "NULL AS review_content_hash",
    ]
    rows = conn.execute(
        f"SELECT {', '.join(select)} FROM documents"
    ).fetchall()
    pending = []
    for row in rows:
        doc_id = row[0]
        for column, value in (
            ("extracted_text", row[1]),
            ("extracted_data", row[2]),
        ):
            text = "" if value is None else str(value)
            if text == "" or is_protected_text(text):
                continue
            pending.append(
                {
                    "id": doc_id,
                    "column": column,
                    "value": text,
                    "file_hash": row[3],
                    "user_reviewed": row[4],
                    "review_content_hash": row[5],
                }
            )
    return pending


def count_pending(conn=None):
    """Return how many plaintext sensitive cells still need sealing."""
    owns = conn is None
    if owns:
        conn = sqlite3.connect(database_path())
    try:
        return (
            len(_pending_profile_cells(conn))
            + len(_pending_verified(conn))
            + len(_pending_field_checks(conn))
            + len(_pending_documents(conn))
        )
    finally:
        if owns:
            conn.close()


def _review_basis(file_hash, extracted_stored):
    payload = f"{file_hash or ''}\n{extracted_stored or ''}".encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def migrate_connection(conn):
    """Seal pending plaintext cells inside an open transaction.

    Returns a details dict. Raises DocumentStorageError when a key cannot seal.
    """
    status = encryption_status()
    if not status.get("enabled"):
        raise DocumentStorageError(
            "Document encryption key is not available. Sensitive migration did not run."
        )

    profile_pending = _pending_profile_cells(conn)
    verified_pending = _pending_verified(conn)
    checks_pending = _pending_field_checks(conn)
    documents_pending = _pending_documents(conn)

    sealed_profile = 0
    for profile_id, field, text in profile_pending:
        sealed, changed = seal_legacy_text(text)
        if changed:
            conn.execute(
                f"UPDATE profile SET {field} = ? WHERE id = ? AND {field} = ?",
                (sealed, profile_id, text),
            )
            sealed_profile += 1

    sealed_verified = 0
    for profile_id, text in verified_pending:
        sealed, changed = seal_legacy_text(text)
        if changed:
            conn.execute(
                "UPDATE verified_profile SET data = ? WHERE profile_id = ? AND data = ?",
                (sealed, profile_id, text),
            )
            sealed_verified += 1

    sealed_checks = 0
    for row_id, column, text in checks_pending:
        sealed, changed = seal_legacy_text(text)
        if changed:
            conn.execute(
                f"UPDATE profile_document_field_checks SET {column} = ? "
                f"WHERE id = ? AND {column} = ?",
                (sealed, row_id, text),
            )
            sealed_checks += 1

    sealed_documents = 0
    # Group document column updates so review hash can follow extracted_data.
    by_id = {}
    for item in documents_pending:
        by_id.setdefault(item["id"], []).append(item)

    cols = _columns(conn, "documents") if _table_exists(conn, "documents") else set()
    for doc_id, items in by_id.items():
        updates = {}
        file_hash = items[0]["file_hash"]
        user_reviewed = items[0]["user_reviewed"]
        for item in items:
            sealed, changed = seal_legacy_text(item["value"])
            if not changed:
                continue
            conn.execute(
                f"UPDATE documents SET {item['column']} = ? "
                f"WHERE id = ? AND {item['column']} = ?",
                (sealed, doc_id, item["value"]),
            )
            updates[item["column"]] = sealed
            sealed_documents += 1
        if (
            user_reviewed
            and "extracted_data" in updates
            and "review_content_hash" in cols
        ):
            new_basis = _review_basis(file_hash, updates["extracted_data"])
            conn.execute(
                "UPDATE documents SET review_content_hash = ? WHERE id = ?",
                (new_basis, doc_id),
            )

    details = {
        "profile_cells": sealed_profile,
        "verified_rows": sealed_verified,
        "field_check_cells": sealed_checks,
        "document_cells": sealed_documents,
        "prefix": TEXT_PREFIX,
    }
    remaining = count_pending(conn)
    if remaining == 0:
        _record_migration(conn, json.dumps(details, ensure_ascii=False))
    return details


def migrate_sensitive_data(*, create_backup=True, source=None):
    """Backup (optional) then migrate. Safe to call repeatedly.

    Returns {"backup": path|None, "details": {...}, "skipped": bool, "reason": str}.
    """
    db = Path(source) if source is not None else Path(database_path())
    if not db.is_file():
        return {
            "backup": None,
            "details": {},
            "skipped": True,
            "reason": "database_missing",
        }

    status = encryption_status()
    if not status.get("enabled"):
        return {
            "backup": None,
            "details": {},
            "skipped": True,
            "reason": "encryption_unavailable",
        }

    conn = sqlite3.connect(db)
    try:
        pending = count_pending(conn)
        if pending == 0:
            if not migration_already_recorded(conn):
                _record_migration(
                    conn,
                    json.dumps({"profile_cells": 0, "note": "nothing_pending"}),
                )
                conn.commit()
            return {
                "backup": None,
                "details": {"pending": 0},
                "skipped": True,
                "reason": "nothing_pending",
            }
    finally:
        conn.close()

    backup_path = None
    if create_backup:
        backup_path = create_database_backup(db)

    conn = sqlite3.connect(db)
    try:
        conn.execute("BEGIN IMMEDIATE")
        details = migrate_connection(conn)
        conn.commit()
        return {
            "backup": str(backup_path) if backup_path else None,
            "details": details,
            "skipped": False,
            "reason": "migrated",
        }
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def run_startup_migration():
    """Called from app startup. Never prints PII or key material."""
    if os.environ.get("FORMBHARAT_PYTEST") == "1":
        return {"skipped": True, "reason": "pytest"}
    if os.environ.get("PYTEST_CURRENT_TEST"):
        return {"skipped": True, "reason": "pytest"}
    try:
        result = migrate_sensitive_data(create_backup=True)
    except DocumentStorageError:
        return {"skipped": True, "reason": "encryption_unavailable"}
    except Exception:
        return {"skipped": True, "reason": "migration_failed"}
    return result
