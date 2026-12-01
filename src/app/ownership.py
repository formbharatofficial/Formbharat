"""Profile-slot ownership.

A new account does not receive a filled slot. Opening My Profile gives
that account an already-owned slot, or the first blank slot. A slot that
already has profile, document, or application data stays locked unless the
user explicitly adopts it. The manual claim code is only for an explicitly
confirmed empty-slot claim and is not stored in the repository.
"""

import os
import secrets
import sqlite3

from app.profile import (
    MAX_PROFILES,
    PROFILE_FIELDS,
    _validate_profile_id,
    init_db,
)


def _db_path():
    from app import profile
    return profile.DB_PATH


class SlotAccessError(PermissionError):
    """The current session cannot use this profile slot."""


def current_user_id():
    try:
        from flask import has_request_context, session
    except ImportError:
        return None
    if not has_request_context():
        return None
    user_id = session.get("user_id")
    if isinstance(user_id, bool) or not isinstance(user_id, int) or user_id < 1:
        return None
    token = session.get("auth_token")
    if not isinstance(token, str) or not token.strip():
        return None
    from app.accounts import session_is_active
    if not session_is_active(user_id, token):
        return None
    return user_id


def profile_owner(profile_id):
    _validate_profile_id(profile_id)
    init_db()
    connection = sqlite3.connect(_db_path())
    try:
        row = connection.execute(
            "SELECT owner_user_id FROM profile WHERE id = ?",
            (profile_id,),
        ).fetchone()
    finally:
        connection.close()
    if row is None or row[0] is None:
        return None
    return int(row[0])


def assert_slot_access(profile_id):
    _validate_profile_id(profile_id)
    owner = profile_owner(profile_id)
    user_id = current_user_id()
    if user_id is None:
        from flask import has_request_context
        if not has_request_context() and owner is None:
            return
        raise SlotAccessError("Login is required to access a profile slot.")
    if owner != user_id:
        raise SlotAccessError(
            "This profile slot is not available to this account."
        )


def guard_response(profile_id):
    from flask import jsonify

    try:
        assert_slot_access(profile_id)
    except SlotAccessError as error:
        return jsonify({"success": False, "error": str(error)}), 403
    return None


def _rows_for_profile(db_path, table, profile_id):
    if not db_path or not os.path.exists(db_path):
        return False
    connection = sqlite3.connect(db_path)
    try:
        found = connection.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?",
            (table,),
        ).fetchone()
        if found is None:
            return False
        columns = {
            row[1] for row in connection.execute(f"PRAGMA table_info({table})")
        }
        if "profile_id" not in columns:
            return False
        row = connection.execute(
            f"SELECT 1 FROM {table} WHERE profile_id = ?",
            (profile_id,),
        ).fetchone()
        return row is not None
    finally:
        connection.close()


def slot_has_private_data(profile_id):
    """True when a slot already holds profile, document, or application data."""
    _validate_profile_id(profile_id)
    init_db()
    connection = sqlite3.connect(_db_path())
    connection.row_factory = sqlite3.Row
    try:
        row = connection.execute(
            f"SELECT {', '.join(PROFILE_FIELDS)} FROM profile WHERE id = ?",
            (profile_id,),
        ).fetchone()
    finally:
        connection.close()
    if row is not None:
        from app.profile_crypto import reveal_profile_value

        for field in PROFILE_FIELDS:
            value = reveal_profile_value(field, row[field]).strip()
            if field == "country" and value in {"", "in"}:
                continue
            if value:
                return True
    from app.application_tracker import DB_PATH as application_db
    from app.document_vault import DB_PATH as document_db

    return (
        _rows_for_profile(document_db, "documents", profile_id)
        or _rows_for_profile(application_db, "applications", profile_id)
    )


def slots_owned_by(user_id):
    """Return profile ids owned by this account, lowest id first."""
    if isinstance(user_id, bool) or not isinstance(user_id, int) or user_id < 1:
        return []
    init_db()
    connection = sqlite3.connect(_db_path())
    try:
        rows = connection.execute(
            """
            SELECT id FROM profile
            WHERE owner_user_id = ?
            ORDER BY id
            """,
            (user_id,),
        ).fetchall()
    finally:
        connection.close()
    owned = []
    for row in rows:
        try:
            profile_id = int(row[0])
        except (TypeError, ValueError):
            continue
        if 1 <= profile_id <= MAX_PROFILES:
            owned.append(profile_id)
    return owned


def _first_empty_slot():
    """First slot with no owner and no private data, or None."""
    for profile_id in range(1, MAX_PROFILES + 1):
        if profile_owner(profile_id) is not None:
            continue
        if slot_has_private_data(profile_id):
            continue
        return profile_id
    return None


def _attach_empty_slot(profile_id, user_id):
    """Own one empty slot. Never overwrites another account's owner_user_id."""
    _validate_profile_id(profile_id)
    init_db()
    connection = sqlite3.connect(_db_path())
    try:
        connection.execute(
            """
            INSERT INTO profile (id, owner_user_id)
            VALUES (?, ?)
            ON CONFLICT(id) DO UPDATE SET owner_user_id = excluded.owner_user_id
            WHERE profile.owner_user_id IS NULL
            """,
            (profile_id, user_id),
        )
        connection.commit()
    finally:
        connection.close()


def owned_slot_for_session():
    """Active profile for this login: an owned slot, else the first blank slot.

    Legacy/filled slots without this account's owner stay locked. They are not
    reassigned here — Account adopt/claim remains the only attach path.
    """
    user_id = current_user_id()
    if user_id is None:
        raise SlotAccessError("Login is required.")
    owned = slots_owned_by(user_id)
    if owned:
        return owned[0]
    profile_id = _first_empty_slot()
    if profile_id is None:
        raise SlotAccessError("This profile belongs to another account.")
    if slot_has_private_data(profile_id) or profile_owner(profile_id) is not None:
        raise SlotAccessError("This profile belongs to another account.")
    _attach_empty_slot(profile_id, user_id)
    if profile_owner(profile_id) != user_id:
        owned = slots_owned_by(user_id)
        if owned:
            return owned[0]
        raise SlotAccessError("This profile belongs to another account.")
    return profile_id


def claim_status(profile_id):
    """Return a status word only. Slot contents are not included."""
    _validate_profile_id(profile_id)
    if profile_owner(profile_id) is not None:
        return "owned"
    if slot_has_private_data(profile_id):
        return "legacy_locked"
    return "empty"


def claim_empty_slot(profile_id, claim_code, confirm):
    _validate_profile_id(profile_id)
    user_id = current_user_id()
    if user_id is None:
        raise SlotAccessError("Login is required before a slot can be claimed.")
    if confirm is not True:
        raise SlotAccessError("Claim must be explicitly confirmed.")
    expected = os.environ.get("FORMBHARAT_SLOT_CLAIM_CODE", "").strip()
    supplied = "" if claim_code is None else str(claim_code)
    if not expected:
        raise SlotAccessError("Slot claim is not available.")
    if len(supplied) != len(expected) or not secrets.compare_digest(supplied, expected):
        raise SlotAccessError("Slot claim was rejected.")
    if profile_owner(profile_id) is not None:
        raise SlotAccessError("This profile slot is not available to this account.")
    if slot_has_private_data(profile_id):
        raise SlotAccessError("Legacy profile data cannot be claimed.")

    init_db()
    connection = sqlite3.connect(_db_path())
    try:
        connection.execute(
            """
            INSERT INTO profile (id, owner_user_id)
            VALUES (?, ?)
            ON CONFLICT(id) DO UPDATE SET owner_user_id = excluded.owner_user_id
            """,
            (profile_id, user_id),
        )
        connection.commit()
    finally:
        connection.close()
    return {"profile_id": profile_id, "claimed": True}


def adopt_legacy_slot(profile_id, confirm=False):
    """Attach an unowned slot that already has data, only after confirmation."""
    _validate_profile_id(profile_id)
    user_id = current_user_id()
    if user_id is None:
        raise SlotAccessError("Sign in before attaching an old profile.")
    if confirm is not True:
        raise SlotAccessError("Confirm that this old profile is yours.")
    if profile_owner(profile_id) is not None:
        raise SlotAccessError("That profile already belongs to an account.")
    if not slot_has_private_data(profile_id):
        raise SlotAccessError("That slot has no saved profile to attach.")
    init_db()
    connection = sqlite3.connect(_db_path())
    try:
        connection.execute(
            """
            INSERT INTO profile (id, owner_user_id)
            VALUES (?, ?)
            ON CONFLICT(id) DO UPDATE SET owner_user_id = excluded.owner_user_id
            WHERE profile.owner_user_id IS NULL
            """,
            (profile_id, user_id),
        )
        connection.commit()
    finally:
        connection.close()
    if profile_owner(profile_id) != user_id:
        raise SlotAccessError("That profile could not be attached.")
    return profile_id
