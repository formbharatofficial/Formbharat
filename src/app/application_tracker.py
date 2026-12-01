import re
import sqlite3
from datetime import datetime, timezone

from app.profile import MAX_PROFILES
from app.runtime_config import ConfiguredDatabase


DB_PATH = ConfiguredDatabase()

APPLICATION_STATUSES = (
    "draft",
    "in_progress",
    "submitted",
    "withdrawn",
)
_NUMBER = re.compile(r"^[A-Za-z0-9][A-Za-z0-9./-]{3,63}$")
_USER_CONFIRMATION = object()


def _connect():
    return sqlite3.connect(DB_PATH)


def _now():
    return datetime.now(timezone.utc).isoformat()


def _validate_profile_id(profile_id):
    if (
        isinstance(profile_id, bool)
        or not isinstance(profile_id, int)
        or not 1 <= profile_id <= MAX_PROFILES
    ):
        raise ValueError(
            f"profile_id must be an integer between 1 and {MAX_PROFILES}"
        )


def _validate_status(status):
    if status not in APPLICATION_STATUSES:
        allowed = ", ".join(APPLICATION_STATUSES)
        raise ValueError(f"status must be one of: {allowed}")


def _validate_vacancy_id(vacancy_id):
    if vacancy_id is None:
        return None
    if isinstance(vacancy_id, bool) or not isinstance(vacancy_id, int) or vacancy_id < 1:
        raise ValueError("vacancy_id must be a positive integer")
    return vacancy_id


def _migrate(conn):
    conn.execute("""
        CREATE TABLE IF NOT EXISTS applications (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            profile_id INTEGER NOT NULL,
            vacancy_id INTEGER,
            title TEXT NOT NULL,
            organization TEXT NOT NULL DEFAULT '',
            status TEXT NOT NULL,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        )
    """)
    columns = {row[1] for row in conn.execute("PRAGMA table_info(applications)")}
    for name, definition in (
        ("fee_id", "INTEGER"),
        ("user_id", "INTEGER"),
        ("application_number", "TEXT NOT NULL DEFAULT ''"),
        ("post_name", "TEXT NOT NULL DEFAULT ''"),
        ("official_status", "TEXT NOT NULL DEFAULT ''"),
    ):
        if name not in columns:
            conn.execute(f"ALTER TABLE applications ADD COLUMN {name} {definition}")
    conn.execute("""
        CREATE UNIQUE INDEX IF NOT EXISTS applications_one_paid_start
        ON applications(fee_id)
        WHERE fee_id IS NOT NULL
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS application_status_history (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            application_id INTEGER NOT NULL,
            status TEXT NOT NULL,
            note TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL
        )
    """)
    history_columns = {
        row[1] for row in conn.execute("PRAGMA table_info(application_status_history)")
    }
    for name, definition in (
        ("previous_status", "TEXT NOT NULL DEFAULT ''"),
        ("actor", "TEXT NOT NULL DEFAULT ''"),
        ("reason", "TEXT NOT NULL DEFAULT ''"),
    ):
        if name not in history_columns:
            conn.execute(
                f"ALTER TABLE application_status_history ADD COLUMN {name} {definition}"
            )
    conn.execute("""
        CREATE TABLE IF NOT EXISTS application_notices (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            profile_id INTEGER NOT NULL,
            application_id INTEGER NOT NULL,
            event TEXT NOT NULL,
            message TEXT NOT NULL,
            created_at TEXT NOT NULL,
            UNIQUE(profile_id, application_id, event)
        )
    """)


def init_application_tracker_db():
    conn = _connect()
    try:
        _migrate(conn)
        conn.commit()
    finally:
        conn.close()


def _row_to_application(row):
    if row is None:
        return None
    return {
        "id": row[0],
        "profile_id": row[1],
        "vacancy_id": row[2],
        "title": row[3],
        "organization": row[4],
        "status": row[5],
        "created_at": row[6],
        "updated_at": row[7],
        "fee_id": row[8] if len(row) > 8 else None,
        "user_id": row[9] if len(row) > 9 else None,
        "application_number": row[10] if len(row) > 10 else "",
        "post_name": row[11] if len(row) > 11 else "",
        "official_status": row[12] if len(row) > 12 else "",
        "submitted": row[5] == "submitted",
    }


def _row_to_history(row):
    return {
        "id": row[0],
        "application_id": row[1],
        "status": row[2],
        "note": row[3],
        "created_at": row[4],
        "previous_status": row[5] if len(row) > 5 else "",
        "actor": row[6] if len(row) > 6 else "",
        "reason": row[7] if len(row) > 7 else "",
    }


_APPLICATION_COLUMNS = """
    id, profile_id, vacancy_id, title, organization, status,
    created_at, updated_at, fee_id, user_id, application_number,
    post_name, official_status
"""


def create_application(
    profile_id,
    title,
    organization="",
    vacancy_id=None,
    status="draft",
    note="",
):
    _validate_profile_id(profile_id)
    _validate_status(status)
    if status == "submitted":
        raise ValueError("submitted status requires explicit confirmation")
    vacancy_id = _validate_vacancy_id(vacancy_id)
    clean_title = str(title or "").strip()
    if not clean_title:
        raise ValueError("title is required")

    now = _now()
    conn = _connect()
    try:
        cursor = conn.execute(
            """
            INSERT INTO applications (
                profile_id, vacancy_id, title, organization, status,
                created_at, updated_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                profile_id,
                vacancy_id,
                clean_title,
                str(organization or "").strip(),
                status,
                now,
                now,
            ),
        )
        application_id = cursor.lastrowid
        conn.execute(
            """
            INSERT INTO application_status_history (
                application_id, status, note, created_at
            )
            VALUES (?, ?, ?, ?)
            """,
            (application_id, status, str(note or "").strip(), now),
        )
        conn.commit()
    finally:
        conn.close()
    return get_application(application_id)


def get_application(application_id):
    conn = _connect()
    try:
        row = conn.execute(
            """
            SELECT id, profile_id, vacancy_id, title, organization, status,
                   created_at, updated_at, fee_id, user_id, application_number,
                   post_name, official_status
            FROM applications
            WHERE id = ?
            """,
            (application_id,),
        ).fetchone()
    finally:
        conn.close()
    return _row_to_application(row)


def list_applications(profile_id, status=None):
    _validate_profile_id(profile_id)
    if status is not None:
        _validate_status(status)

    conn = _connect()
    try:
        if status is None:
            rows = conn.execute(
                """
                SELECT id, profile_id, vacancy_id, title, organization, status,
                       created_at, updated_at, fee_id, user_id, application_number,
                       post_name, official_status
                FROM applications
                WHERE profile_id = ?
                ORDER BY id DESC
                """,
                (profile_id,),
            ).fetchall()
        else:
            rows = conn.execute(
                """
                SELECT id, profile_id, vacancy_id, title, organization, status,
                       created_at, updated_at, fee_id, user_id, application_number,
                       post_name, official_status
                FROM applications
                WHERE profile_id = ? AND status = ?
                ORDER BY id DESC
                """,
                (profile_id, status),
            ).fetchall()
    finally:
        conn.close()
    return [_row_to_application(row) for row in rows]


def _transition_allowed(current, status, actor):
    if status == "submitted" and actor != "user":
        raise ValueError("assisted filling cannot mark an application submitted")
    if current == "submitted" and status != "submitted":
        raise ValueError("a submitted application cannot change status")
    if current == "withdrawn" and status != "withdrawn":
        raise ValueError("a withdrawn application cannot change status")


def update_application_status(
    application_id,
    status,
    note="",
    actor="user",
    reason="",
    *,
    confirmation=None,
):
    _validate_status(status)
    current = get_application(application_id)
    if current is None:
        return None
    if status == "submitted" and confirmation is not _USER_CONFIRMATION:
        if actor != "user":
            raise ValueError("assisted filling cannot mark an application submitted")
        raise ValueError("submitted status requires explicit confirmation")
    if current["status"] == status:
        return current
    _transition_allowed(current["status"], status, actor)

    now = _now()
    conn = _connect()
    try:
        conn.execute(
            """
            UPDATE applications
            SET status = ?, updated_at = ?
            WHERE id = ?
            """,
            (status, now, application_id),
        )
        conn.execute(
            """
            INSERT INTO application_status_history (
                application_id, status, note, created_at,
                previous_status, actor, reason
            )
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                application_id,
                status,
                str(note or "").strip(),
                now,
                current["status"],
                actor,
                str(reason or note or "").strip(),
            ),
        )
        if status in {"in_progress", "submitted"}:
            conn.execute(
                """
                INSERT OR IGNORE INTO application_notices (
                    profile_id, application_id, event, message, created_at
                )
                VALUES (?, ?, ?, ?, ?)
                """,
                (
                    current["profile_id"],
                    application_id,
                    status,
                    "Application status is now " + status,
                    now,
                ),
            )
        conn.commit()
    finally:
        conn.close()
    return get_application(application_id)


def confirm_user_submission(application_id, confirmed=False):
    """Mark submitted only when the user explicitly confirms their own submission."""
    current = get_application(application_id)
    if current is None:
        return None
    if confirmed is not True:
        return current
    if current["status"] == "submitted":
        return current
    return update_application_status(
        application_id,
        "submitted",
        note="User confirmed their own submission",
        actor="user",
        reason="user confirmed submission",
        confirmation=_USER_CONFIRMATION,
    )


def note_assisted_progress(application_id, event):
    """Record filling progress. This never marks the application submitted."""
    if str(event or "").strip().casefold() in {"submitted", "submit", "final submit"}:
        raise ValueError("assisted filling cannot mark an application submitted")
    current = get_application(application_id)
    if current is None:
        return None
    if current["status"] == "submitted":
        return current
    if current["status"] == "in_progress":
        return current
    return update_application_status(
        application_id,
        "in_progress",
        note=str(event or "Assisted filling progressed").strip(),
        actor="assisted",
        reason=str(event or "assisted progress").strip(),
    )


def save_application_number(application_id, number, permission=False, correct=False):
    """Store a number only with explicit permission. It is not officially verified."""
    if permission is not True:
        raise ValueError("application number requires permission")
    cleaned = " ".join(str(number or "").split())
    if not _NUMBER.fullmatch(cleaned):
        raise ValueError("application number is not valid")
    current = get_application(application_id)
    if current is None:
        return None
    if current.get("application_number") == cleaned:
        return current
    if current.get("application_number") and correct is not True:
        raise ValueError("application number is already saved")
    now = _now()
    reason = "application number corrected" if current.get("application_number") else "application number saved"
    conn = _connect()
    try:
        conn.execute(
            """
            UPDATE applications
            SET application_number = ?, updated_at = ?
            WHERE id = ?
            """,
            (cleaned, now, application_id),
        )
        conn.execute(
            """
            INSERT INTO application_status_history (
                application_id, status, note, created_at,
                previous_status, actor, reason
            )
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                application_id,
                current["status"],
                reason,
                now,
                current["status"],
                "user",
                reason,
            ),
        )
        conn.commit()
    finally:
        conn.close()
    return get_application(application_id)


def ensure_assisted_record(connection, user_id, profile_id, vacancy_id, fee_id, title="", organization="", post_name=""):
    """Open one tracker row for a paid assisted start. A repeat returns the same row."""
    _validate_profile_id(int(profile_id))
    fee_id = int(fee_id)
    vacancy_value = _validate_vacancy_id(vacancy_id)
    _migrate(connection)
    existing = connection.execute(
        "SELECT id, status FROM applications WHERE fee_id = ?",
        (fee_id,),
    ).fetchone()
    if existing is not None:
        return existing[0]
    found = connection.execute(
        "SELECT name FROM sqlite_master WHERE type = 'table' AND name = 'vacancies'"
    ).fetchone()
    if found is not None and vacancy_value is not None:
        vacancy = None
        try:
            vacancy = connection.execute(
                "SELECT title, organization, post_name FROM vacancies WHERE id = ?",
                (vacancy_value,),
            ).fetchone()
        except sqlite3.OperationalError:
            try:
                vacancy = connection.execute(
                    "SELECT title, organization FROM vacancies WHERE id = ?",
                    (vacancy_value,),
                ).fetchone()
            except sqlite3.OperationalError:
                vacancy = None
        if vacancy is not None:
            title = title or vacancy[0]
            organization = organization or vacancy[1]
            if len(vacancy) > 2:
                post_name = post_name or vacancy[2]
    clean_title = str(title or "").strip() or "Assisted application"
    now = _now()
    try:
        cursor = connection.execute(
            """
            INSERT INTO applications (
                profile_id, vacancy_id, title, organization, status,
                created_at, updated_at, fee_id, user_id, post_name, official_status
            )
            VALUES (?, ?, ?, ?, 'draft', ?, ?, ?, ?, ?, '')
            """,
            (
                int(profile_id),
                vacancy_value,
                clean_title,
                str(organization or "").strip(),
                now,
                now,
                fee_id,
                int(user_id) if user_id is not None else None,
                str(post_name or "").strip(),
            ),
        )
    except sqlite3.IntegrityError:
        raced = connection.execute(
            "SELECT id FROM applications WHERE fee_id = ?",
            (fee_id,),
        ).fetchone()
        if raced is not None:
            return raced[0]
        raise
    application_id = cursor.lastrowid
    connection.execute(
        """
        INSERT INTO application_status_history (
            application_id, status, note, created_at, previous_status, actor, reason
        )
        VALUES (?, 'draft', ?, ?, '', 'system', 'paid assisted filling opened')
        """,
        (application_id, "Application record opened", now),
    )
    connection.execute(
        """
        UPDATE applications SET status = 'in_progress', updated_at = ? WHERE id = ?
        """,
        (now, application_id),
    )
    connection.execute(
        """
        INSERT INTO application_status_history (
            application_id, status, note, created_at, previous_status, actor, reason
        )
        VALUES (?, 'in_progress', ?, ?, 'draft', 'assisted', 'assisted filling started')
        """,
        (application_id, "Assisted filling started", now),
    )
    connection.execute(
        """
        INSERT OR IGNORE INTO application_notices (
            profile_id, application_id, event, message, created_at
        )
        VALUES (?, ?, 'in_progress', 'Assisted filling started', ?)
        """,
        (int(profile_id), application_id, now),
    )
    return application_id


def list_application_notices(profile_id):
    _validate_profile_id(profile_id)
    conn = _connect()
    try:
        _migrate(conn)
        rows = conn.execute(
            """
            SELECT id, profile_id, application_id, event, message, created_at
            FROM application_notices
            WHERE profile_id = ?
            ORDER BY id ASC
            """,
            (profile_id,),
        ).fetchall()
    finally:
        conn.close()
    return [
        {
            "id": row[0],
            "profile_id": row[1],
            "application_id": row[2],
            "event": row[3],
            "message": row[4],
            "created_at": row[5],
        }
        for row in rows
    ]


def official_sync_status():
    """No recruitment portal has an authorized status interface in this app."""
    return {
        "available": False,
        "official_status": "",
        "reason": "No authorized recruitment status interface is configured.",
    }


def list_application_history(application_id):
    conn = _connect()
    try:
        rows = conn.execute(
            """
            SELECT id, application_id, status, note, created_at,
                   previous_status, actor, reason
            FROM application_status_history
            WHERE application_id = ?
            ORDER BY id ASC
            """,
            (application_id,),
        ).fetchall()
    finally:
        conn.close()
    return [_row_to_history(row) for row in rows]
