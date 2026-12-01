"""Choose one saved registration number from trusted board context.

The model does not choose the board, the record, or the number. A resolved
value is returned only to the caller. It is not written into a browser action.
"""

import sqlite3

from app.board_registration import (
    CONSENT_VERSION,
    _CONSENT_TEXT,
    BoardRegistrationError,
    board_config,
    init_board_registration_db,
)
from app.document_encryption import TEXT_PREFIX, encryption_status, reveal_text
from app.ownership import current_user_id, profile_owner
from app.profile import MAX_PROFILES
from app.runtime_config import database_path


_PROTECTED = (
    "otp", "captcha", "password", "passcode", "cvv", "upi",
    "payment", "pay now", "pay fee",
)
_MODEL_KEYS = ("board", "registration_board", "board_id", "record_type", "selected_board")


def _empty(reason, board="", record_type=""):
    return {
        "status": "not_resolved",
        "reason": reason,
        "board": board,
        "record_type": record_type,
        "record_id": None,
        "registration_value": "",
    }


def public_resolution(result):
    """Drop the registration value before a plan or action list can see it."""
    source = result if isinstance(result, dict) else {}
    status = source.get("status")
    record_id = source.get("record_id")
    return {
        "status": status if status in {"resolved", "not_resolved"} else "not_resolved",
        "reason": str(source.get("reason") or "invalid_decision"),
        "board": str(source.get("board") or ""),
        "record_type": str(source.get("record_type") or ""),
        "record_id": record_id if isinstance(record_id, int) and record_id > 0 else None,
    }


def _registration_label(text):
    folded = str(text or "").casefold()
    if any(word in folded for word in _PROTECTED + ("one time password", "one-time password")):
        return False
    return any(cue in folded for cue in (
        "registration", "पंजीकरण", "otr", "candidate account", "candidate id",
        "उम्मीदवार", "अभ्यर्थी",
    ))


def _decision_ok(decision, field_label, page_text):
    if not isinstance(decision, dict):
        return "invalid_decision"
    if decision.get("concept") != "registration_number" or decision.get("fill") is not False:
        return "invalid_decision"
    if any(str(decision.get(key) or "").strip() for key in _MODEL_KEYS):
        return "model_board"
    blob = " ".join(str(decision.get(key) or "") for key in ("evidence", "concept", "page_purpose"))
    field_text = f"{field_label} {blob}".casefold()
    if any(word in field_text for word in _PROTECTED):
        return "protected"
    if str(decision.get("confidence") or "").strip().lower() != "high":
        return "low_confidence"
    purpose = str(decision.get("page_purpose") or "").strip().lower()
    visible = f"{field_label} {page_text}".casefold()
    if purpose == "new_registration" or any(cue in visible for cue in (
        "new registration", "register now", "create account", "create an account", "नया पंजीकरण",
    )):
        return "new_registration"
    if not _registration_label(field_label):
        return "invalid_decision"
    if purpose not in {"existing_number", "login"}:
        return "unknown_purpose"
    evidence = " ".join(str(decision.get("evidence") or "").split())
    if not evidence:
        return "missing_evidence"
    haystack = f"{field_label} {page_text}".casefold()
    if evidence.casefold() not in haystack:
        return "unrelated_evidence"
    return ""


def _rows(profile_id, board):
    init_board_registration_db()
    connection = sqlite3.connect(database_path())
    connection.row_factory = sqlite3.Row
    try:
        return connection.execute(
            """
            SELECT id, profile_id, owner_user_id, board, record_type,
                   registration_number, consent_version, consent_text, consent_at
            FROM board_registration_records
            WHERE profile_id = ? AND board = ?
            """,
            (profile_id, board),
        ).fetchall()
    finally:
        connection.close()


def resolve_registration(source):
    """Return one owned number, or a reason and an empty value."""
    if not isinstance(source, dict):
        return _empty("missing_board")
    context = source.get("board_context")
    if not isinstance(context, dict) or context.get("state") != "board" or context.get("trusted") is not True:
        return _empty("missing_board")
    board = str(context.get("board") or "").strip().lower()
    record_type = str(context.get("record_type") or "").strip().lower()
    try:
        defined = board_config(board)
    except BoardRegistrationError:
        return _empty("unknown_board")
    if defined.get("record_type") != record_type or not record_type:
        return _empty("record_type_mismatch", board, defined.get("record_type") or "")
    problem = _decision_ok(
        source.get("decision"),
        str(source.get("field_label") or ""),
        str(source.get("page_text") or ""),
    )
    if problem:
        return _empty(problem, board, record_type)
    profile_id = source.get("profile_id")
    owner_user_id = source.get("owner_user_id")
    if isinstance(profile_id, bool) or not isinstance(profile_id, int) or not 1 <= profile_id <= MAX_PROFILES:
        return _empty("wrong_profile", board, record_type)
    if isinstance(owner_user_id, bool) or not isinstance(owner_user_id, int) or owner_user_id < 1:
        return _empty("wrong_owner", board, record_type)
    session_owner = current_user_id()
    if session_owner is not None and session_owner != owner_user_id:
        return _empty("wrong_owner", board, record_type)
    try:
        slot_owner = profile_owner(profile_id)
    except (TypeError, ValueError, sqlite3.Error):
        return _empty("wrong_profile", board, record_type)
    if slot_owner != owner_user_id:
        return _empty("wrong_profile", board, record_type)
    try:
        found = _rows(profile_id, board)
    except sqlite3.Error:
        return _empty("unavailable", board, record_type)
    owned = [row for row in found if row["owner_user_id"] == owner_user_id]
    if found and not owned:
        return _empty("wrong_owner", board, record_type)
    exact = [row for row in owned if str(row["record_type"] or "") == record_type]
    if owned and not exact:
        return _empty("wrong_record_type", board, record_type)
    if not exact:
        return _empty("missing_record", board, record_type)
    if len(exact) != 1:
        return _empty("ambiguous", board, record_type)
    row = exact[0]
    stored = row["registration_number"] if isinstance(row["registration_number"], str) else ""
    if not stored.startswith(TEXT_PREFIX):
        return _empty("legacy_plaintext", board, record_type)
    consent = str(row["consent_text"] or "")
    if (
        str(row["consent_version"] or "") != CONSENT_VERSION
        or not str(row["consent_at"] or "").strip()
        or consent not in _CONSENT_TEXT.values()
    ):
        return _empty("missing_consent", board, record_type)
    if not encryption_status().get("enabled"):
        return _empty("missing_key", board, record_type)
    revealed = reveal_text(stored)
    if not revealed:
        return _empty("decryption_failed", board, record_type)
    return {
        "status": "resolved",
        "reason": "ok",
        "board": board,
        "record_type": record_type,
        "record_id": int(row["id"]),
        "registration_value": revealed,
    }
