import os
import sqlite3
from pathlib import Path

from flask import Flask

from app import accounts, application_tracker, document_encryption, document_vault, profile
from app.ownership import claim_status, profile_owner
from app.rendered_assist import assist_rendered_page, assist_verified_profile


PNG = b"\x89PNG\r\n\x1a\n"
PASSWORD = "correct-horse1"


def _key():
    return "11" * 32


def _isolate(monkeypatch, tmp_path):
    database = tmp_path / "formbharat.db"
    monkeypatch.setattr(profile, "DB_PATH", database)
    from app import verified_profile
    monkeypatch.setattr(verified_profile, "DB_PATH", database)
    monkeypatch.setattr(document_vault, "DB_PATH", str(database))
    monkeypatch.setattr(document_vault, "STORAGE_DIR", str(tmp_path / "documents"))
    monkeypatch.setattr(application_tracker, "DB_PATH", database)
    return database


def _account_client(monkeypatch, tmp_path):
    _isolate(monkeypatch, tmp_path)
    app = Flask(__name__)
    app.config["TESTING"] = True
    app.secret_key = "test-secret-key"
    accounts.register_account_routes(app)
    from app.profile_ui import register_profile_ui
    register_profile_ui(app)
    return app.test_client()


def _file_url(tmp_path):
    page = tmp_path / "form.html"
    page.write_text("<html></html>", encoding="utf-8")
    return page.resolve().as_uri()


class _Opener:
    def __init__(self, html):
        self.html = html

    def open(self, _url):
        return self.html


def test_register_does_not_claim_a_legacy_slot(monkeypatch, tmp_path):
    client = _account_client(monkeypatch, tmp_path)
    profile.save_profile({"name": "Existing User", "email": "old@example.com"}, 1)

    response = client.post("/api/account/register", json={
        "email": "new@example.com",
        "password": PASSWORD,
    })
    hidden = client.get("/api/profile/1")

    assert response.status_code == 200
    assert response.get_json()["claimed_slots"] == []
    assert profile_owner(1) is None
    assert hidden.status_code == 403
    assert "Existing User" not in hidden.get_data(as_text=True)


def test_new_account_opens_empty_slot_when_slot_one_is_legacy(monkeypatch, tmp_path):
    client = _account_client(monkeypatch, tmp_path)
    profile.save_profile({"name": "Legacy Owner", "mobile": "9000000001"}, 1)
    assert profile_owner(1) is None

    registered = client.post("/api/account/register", json={
        "email": "fresh@example.com",
        "password": PASSWORD,
        "full_name": "Fresh User",
        "mobile": "9000000002",
    })
    assert registered.status_code == 200

    page = client.get("/profile")
    assert page.status_code == 200
    body = page.get_data(as_text=True)
    assert "Legacy Owner" not in body
    assert "This profile belongs to another account" not in body
    assert profile_owner(1) is None
    assert profile_owner(2) is not None

    saved = client.post("/profile", data={
        "name": "Fresh User",
        "email": "fresh@example.com",
        "mobile": "9000000002",
        "country": "in",
        "csrf_token": "test",
    }, follow_redirects=True)
    # CSRF may block POST; Active Profile ownership must still stay on slot 2.
    assert profile_owner(2) is not None
    assert profile_owner(1) is None

    other = _account_client(monkeypatch, tmp_path)
    other.post("/api/account/register", json={
        "email": "other@example.com",
        "password": PASSWORD,
    })
    denied = other.get("/api/profile/2")
    assert denied.status_code == 403


def test_empty_slot_claim_requires_code_and_stays_private(monkeypatch, tmp_path):
    client = _account_client(monkeypatch, tmp_path)
    client.post("/api/account/register", json={
        "email": "owner@example.com",
        "password": PASSWORD,
    })
    monkeypatch.delenv("FORMBHARAT_SLOT_CLAIM_CODE", raising=False)

    unavailable = client.post("/api/profile/2/claim", json={
        "confirm_claim": True,
        "claim_code": "secret-code",
    })
    assert unavailable.status_code == 403
    assert claim_status(2) == "empty"

    monkeypatch.setenv("FORMBHARAT_SLOT_CLAIM_CODE", "secret-code")
    rejected = client.post("/api/profile/2/claim", json={
        "confirm_claim": False,
        "claim_code": "secret-code",
    })
    assert rejected.status_code == 403
    assert claim_status(2) == "empty"

    claimed = client.post("/api/profile/2/claim", json={
        "confirm_claim": True,
        "claim_code": "secret-code",
    })
    assert claimed.status_code == 200
    assert claim_status(2) == "owned"

    other = _account_client(monkeypatch, tmp_path)
    other.post("/api/account/register", json={
        "email": "other@example.com",
        "password": PASSWORD,
    })
    denied = other.get("/api/profile/2")
    assert denied.status_code == 403
    assert "owner@example.com" not in denied.get_data(as_text=True)


def test_legacy_data_cannot_be_claimed(monkeypatch, tmp_path):
    _isolate(monkeypatch, tmp_path)
    profile.save_profile({"name": "Existing User"}, 1)
    app = Flask(__name__)
    app.secret_key = "test-secret"
    accounts.register_account_routes(app)
    client = app.test_client()
    client.post("/api/account/register", json={
        "email": "owner@example.com",
        "password": PASSWORD,
    })
    monkeypatch.setenv("FORMBHARAT_SLOT_CLAIM_CODE", "secret-code")

    response = client.post("/api/profile/1/claim", json={
        "confirm_claim": True,
        "claim_code": "secret-code",
    })

    assert response.status_code == 403
    assert response.get_json()["error"] == "Legacy profile data cannot be claimed."
    from app.ownership import profile_owner
    assert profile_owner(1) is None


def test_confirmed_adopt_attaches_only_that_legacy_profile(monkeypatch, tmp_path):
    client = _account_client(monkeypatch, tmp_path)
    profile.save_profile({"name": "Existing User"}, 1)
    client.post("/api/account/register", json={
        "email": "owner@example.com",
        "password": PASSWORD,
    })

    blocked = client.post("/account/adopt", data={"profile_id": "1"})
    assert blocked.status_code == 403
    assert profile_owner(1) is None

    adopted = client.post("/account/adopt", data={
        "profile_id": "1",
        "confirm_adopt": "yes",
    })
    assert adopted.status_code == 302
    assert profile_owner(1) is not None
    page = client.get("/profile")
    assert page.status_code == 200
    assert "Existing User" in page.get_data(as_text=True)

    other = _account_client(monkeypatch, tmp_path)
    other.post("/api/account/register", json={
        "email": "other@example.com",
        "password": PASSWORD,
    })
    stolen = other.post("/account/adopt", data={
        "profile_id": "1",
        "confirm_adopt": "yes",
    })
    assert stolen.status_code == 403
    # Other account gets its own blank slot — never the adopted legacy profile.
    own_page = other.get("/profile")
    assert own_page.status_code == 200
    assert "Existing User" not in own_page.get_data(as_text=True)
    hidden = other.get("/api/profile/1")
    assert hidden.status_code == 403
    assert "Existing User" not in hidden.get_data(as_text=True)
    assert profile_owner(1) != profile_owner(2)
    assert profile_owner(2) is not None


def test_missing_key_blocks_required_upload_and_legacy_file_stays(monkeypatch, tmp_path):
    storage = tmp_path / "documents"
    storage.mkdir()
    legacy = storage / "legacy.png"
    legacy.write_bytes(PNG + b"old")
    before = legacy.read_bytes()
    monkeypatch.delenv("FORMBHARAT_DOCUMENT_KEY", raising=False)
    monkeypatch.setenv("FORMBHARAT_REQUIRE_DOCUMENT_ENCRYPTION", "1")

    try:
        document_encryption.store_bytes(PNG + b"new")
        assert False, "upload should be rejected"
    except document_encryption.DocumentStorageError as error:
        assert "not available" in str(error)
        assert "KEY" not in str(error)

    assert legacy.read_bytes() == before
    assert document_encryption.read_bytes(legacy) == before


def test_new_file_is_encrypted_and_ocr_temp_is_removed(monkeypatch, tmp_path):
    monkeypatch.setenv("FORMBHARAT_DOCUMENT_KEY", _key())
    stored = document_encryption.store_bytes(PNG + b"secret")
    path = tmp_path / "new.png"
    path.write_bytes(stored)
    seen = []

    def reader(ocr_path):
        seen.append(ocr_path)
        assert os.path.exists(ocr_path)
        assert Path(ocr_path).read_bytes() == PNG + b"secret"
        return "Name: Asha"

    assert stored.startswith(document_encryption.MAGIC)
    assert PNG not in stored
    assert document_encryption.read_for_ocr(path, reader) == "Name: Asha"
    assert seen and seen[0].lower().endswith(".png")
    assert not os.path.exists(seen[0])
    from app.document_ocr import readable_suffix
    assert readable_suffix(r"vault\.abc.file.png.upload") == ".png"
    protected = document_encryption.protect_text("Name: Asha")
    assert protected.startswith(document_encryption.TEXT_PREFIX)
    assert "Asha" not in protected
    assert document_encryption.reveal_text(protected) == "Name: Asha"
    assert document_encryption.reveal_text('{"name": "Asha"}') == '{"name": "Asha"}'


def test_required_encryption_hides_legacy_ocr_and_keeps_prefixed_text(monkeypatch):
    protected = None
    monkeypatch.setenv("FORMBHARAT_DOCUMENT_KEY", _key())
    monkeypatch.delenv("FORMBHARAT_REQUIRE_DOCUMENT_ENCRYPTION", raising=False)
    protected = document_encryption.protect_text("Readable OCR")

    monkeypatch.setenv("FORMBHARAT_REQUIRE_DOCUMENT_ENCRYPTION", "1")
    assert document_encryption.reveal_text(protected) == "Readable OCR"
    assert document_encryption.reveal_text("Legacy OCR secret") == ""
    assert document_encryption.reveal_text('{"pan_number": "ABCDE1234F"}') == ""
    assert not document_encryption.reveal_text("Legacy OCR secret").startswith(
        document_encryption.TEXT_PREFIX
    )

    monkeypatch.delenv("FORMBHARAT_DOCUMENT_KEY", raising=False)
    assert document_encryption.reveal_text(protected) == ""
    assert document_encryption.reveal_text("Legacy OCR secret") == ""
    try:
        document_encryption.protect_text("Name: Asha")
        assert False, "missing key should reject new text"
    except document_encryption.DocumentStorageError:
        pass

    monkeypatch.setenv("FORMBHARAT_DOCUMENT_KEY", "not-a-valid-document-key")
    assert document_encryption.reveal_text(protected) == ""
    assert document_encryption.reveal_text("Legacy OCR secret") == ""


def test_guardian_is_filled_only_from_a_verified_separate_value(monkeypatch, tmp_path):
    html = """
    <form>
      <label for="guardian_name">Guardian Name</label>
      <input id="guardian_name" name="guardian_name" type="text">
    </form>
    """
    same = assist_rendered_page(
        _Opener(html),
        _file_url(tmp_path),
        {"name": "Sunil Kumar", "guardian_name": "Sunil Kumar"},
    )
    separate = assist_rendered_page(
        _Opener(html),
        _file_url(tmp_path),
        {"name": "Sunil Kumar", "guardian_name": "Test Guardian"},
    )

    assert same["filled"] == []
    assert "Sunil Kumar" not in same["filled_html"]
    assert separate["filled"][0]["value"] == "Test Guardian"

    from app import verified_profile
    from flask import Flask, session
    database = tmp_path / "verified.db"
    monkeypatch.setattr(profile, "DB_PATH", database)
    monkeypatch.setattr(verified_profile, "DB_PATH", database)
    from app import document_vault
    monkeypatch.setattr(document_vault, "DB_PATH", str(database))
    monkeypatch.setattr(document_vault, "STORAGE_DIR", str(tmp_path / "documents"))
    profile.save_profile({}, 1)
    connection = sqlite3.connect(database)
    connection.execute("UPDATE profile SET owner_user_id = 11 WHERE id = 1")
    connection.commit()
    connection.close()
    app = Flask(__name__)
    app.secret_key = "guardian-test"
    request_context = app.test_request_context("/")
    request_context.push()
    from app.testing_access import bind_test_session
    bind_test_session(session, 11)
    verified_profile.save_verified_profile(
        {"name": "Sunil Kumar", "guardian_name": "Test Guardian"},
        profile_id=1,
        verified=False,
    )
    from app.test_payment_support import grant_paid
    unverified_id = grant_paid(monkeypatch, database, user_id=11)
    unverified = assist_verified_profile(
        _Opener(html), _file_url(tmp_path), 1,
        application_id=unverified_id, vacancy_id=1,
    )
    verified_profile.save_verified_profile(
        {"name": "Sunil Kumar", "guardian_name": "Test Guardian"},
        profile_id=1,
        verified=True,
    )
    verified_id = grant_paid(monkeypatch, database, user_id=11)
    verified = assist_verified_profile(
        _Opener(html), _file_url(tmp_path), 1,
        application_id=verified_id, vacancy_id=1,
    )
    request_context.pop()

    assert unverified["filled"] == []
    assert verified["filled"][0]["value"] == "Test Guardian"


def _legacy_profile_database(tmp_path):
    """An old profile table: no guardian column, no owner column, no id limit."""
    database = tmp_path / "legacy.db"
    connection = sqlite3.connect(database)
    connection.execute(
        """
        CREATE TABLE profile (
            id INTEGER PRIMARY KEY,
            name TEXT NOT NULL DEFAULT '',
            father_name TEXT NOT NULL DEFAULT '',
            mother_name TEXT NOT NULL DEFAULT ''
        )
        """
    )
    connection.executemany(
        "INSERT INTO profile (id, name, father_name, mother_name) VALUES (?, ?, ?, ?)",
        [
            (1, "Asha Singh", "Ajit Singh", "Sunita Devi"),
            (2, "Ravi Kumar", "Mohan Lal", ""),
        ],
    )
    connection.commit()
    connection.close()
    return database


def _profile_rows(database):
    connection = sqlite3.connect(database)
    rows = connection.execute(
        """
        SELECT id, name, father_name, mother_name, guardian_name, email, country, owner_user_id
        FROM profile ORDER BY id
        """
    ).fetchall()
    connection.close()
    return rows


_MIGRATED_ROWS = [
    (1, "Asha Singh", "Ajit Singh", "Sunita Devi", "", "", "in", None),
    (2, "Ravi Kumar", "Mohan Lal", "", "", "", "in", None),
]


def test_synthetic_old_schema_migration_adds_defaults_and_keeps_rows(tmp_path, monkeypatch):
    database = _legacy_profile_database(tmp_path)
    monkeypatch.setattr(profile, "DB_PATH", database)

    profile.init_db()

    assert _profile_rows(database) == _MIGRATED_ROWS


def test_repeating_the_profile_migration_keeps_the_same_rows(tmp_path, monkeypatch):
    database = _legacy_profile_database(tmp_path)
    monkeypatch.setattr(profile, "DB_PATH", database)

    profile.init_db()
    profile.init_db()

    assert _profile_rows(database) == _MIGRATED_ROWS


def test_profile_migration_never_opens_the_real_database(tmp_path, monkeypatch):
    database = _legacy_profile_database(tmp_path)
    real = Path(__file__).resolve().parents[2] / "formbharat.db"
    opened = []
    original = sqlite3.connect

    def guard(path, *args, **kwargs):
        opened.append(os.path.abspath(str(path)))
        if os.path.abspath(str(path)) == os.path.abspath(real):
            raise AssertionError("the real database was opened")
        return original(path, *args, **kwargs)

    monkeypatch.setattr(sqlite3, "connect", guard)
    monkeypatch.setattr(profile, "DB_PATH", database)
    profile.init_db()

    assert opened
    assert opened == [os.path.abspath(database)] * len(opened)


def test_signed_in_profile_page_opens_a_blank_slot(monkeypatch, tmp_path):
    client = _account_client(monkeypatch, tmp_path)
    profile.save_profile({"name": "Existing User"}, 1)
    client.post("/api/account/register", json={
        "email": "new@example.com",
        "password": PASSWORD,
    })

    page = client.get("/profile")
    text = page.get_data(as_text=True)

    # Legacy slot 1 stays locked; signed-in account receives the next blank slot.
    assert page.status_code == 200
    assert "Existing User" not in text
    assert "This profile belongs to another account" not in text
    assert profile_owner(1) is None
    assert profile_owner(2) is not None
