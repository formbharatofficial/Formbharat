import sqlite3

import pytest

from app.runtime_config import database_path, is_repository_database, repository_database


def test_pytest_cannot_open_the_repository_database():
    assert database_path() == repository_database()
    with pytest.raises(RuntimeError, match="repository database"):
        sqlite3.connect(repository_database())


def test_imported_paths_follow_an_explicit_temporary_database(monkeypatch, tmp_path):
    from app import application_tracker, document_vault, profile, vacancy

    database = tmp_path / "follow.db"
    monkeypatch.setenv("FORMBHARAT_DATABASE_PATH", str(database))

    for module in (application_tracker, document_vault, profile, vacancy):
        assert is_repository_database(module.DB_PATH) is False
        connection = sqlite3.connect(module.DB_PATH)
        try:
            connection.execute("CREATE TABLE IF NOT EXISTS isolation_probe (id INTEGER)")
            connection.commit()
        finally:
            connection.close()

    assert database.is_file()
    assert is_repository_database(database) is False


def test_an_explicit_temporary_database_can_be_opened(monkeypatch, tmp_path):
    database = tmp_path / "isolated.db"
    monkeypatch.setenv("FORMBHARAT_DATABASE_PATH", str(database))

    assert database_path() == database
    assert is_repository_database(database) is False
    connection = sqlite3.connect(database_path())
    try:
        connection.execute("CREATE TABLE isolation_check (id INTEGER)")
        connection.commit()
    finally:
        connection.close()
