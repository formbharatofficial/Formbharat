"""Helpers for isolated tests that exercise authenticated profile APIs."""

import secrets
import sqlite3
from pathlib import Path


def own_test_profiles(database, profile_ids=(1,), user_id=1):
    from app import profile

    for profile_id in profile_ids:
        if not profile.profile_exists(profile_id):
            profile.save_profile({}, profile_id)
    connection = sqlite3.connect(database)
    try:
        connection.executemany(
            "UPDATE profile SET owner_user_id = ? WHERE id = ?",
            [(user_id, profile_id) for profile_id in profile_ids],
        )
        connection.commit()
    finally:
        connection.close()


def bind_test_session(session, user_id):
    """Issue one revocable server session for an isolated test.

    Production requests never call this. It refuses the repository
    database so a test cannot write a session there.
    """
    from app import profile
    from app.accounts import _store_session, init_accounts
    from app.runtime_config import REPO_ROOT

    target = Path(profile.DB_PATH).resolve()
    if target == (REPO_ROOT / "formbharat.db").resolve():
        raise RuntimeError(
            "Test sessions cannot be stored in the repository database."
        )
    init_accounts()
    raw = secrets.token_urlsafe(32)
    _store_session(int(user_id), raw)
    session["user_id"] = int(user_id)
    session["auth_token"] = raw
    return raw


def sign_in_test_client(client, user_id=1):
    client.application.secret_key = client.application.secret_key or "isolated-test-session"
    with client.session_transaction() as session:
        bind_test_session(session, user_id)
    return client
