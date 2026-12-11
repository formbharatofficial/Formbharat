"""Reopen a started fill application when the previous Edge session is gone."""

from __future__ import annotations

import pytest
from flask import Flask, session

from app import fill_fee, vacancy
from app.fill_fee import FillFeeError, claim_agent_start, create_fee, get_application
from app.testing_access import bind_test_session


def _file_url(tmp_path):
    page = tmp_path / "form.html"
    page.write_text(
        """
        <form>
          <label for="full_name">Full Name</label>
          <input id="full_name" name="full_name" type="text">
        </form>
        """,
        encoding="utf-8",
    )
    return page.resolve().as_uri()


def _ready(monkeypatch, tmp_path):
    from app import profile

    database = tmp_path / "formbharat.db"
    monkeypatch.setattr(vacancy, "DB_PATH", database)
    monkeypatch.setattr(profile, "DB_PATH", database)
    monkeypatch.setattr(fill_fee, "_db_path", lambda: database)
    monkeypatch.delenv("FORMBHARAT_BYPASS_FILL_FEE", raising=False)
    monkeypatch.delenv("FORMBHARAT_ENV", raising=False)
    vacancy.init_vacancy_db()
    fill_fee.init_fill_fee_db()
    vacancy.create_vacancy(
        title="Reopen Notice",
        organization="SSC",
        official_link="https://example.test/form",
    )
    app = Flask(__name__)
    app.secret_key = "started-reopen-test"
    return app, database


class _FakeBrowser:
    def __init__(self):
        self.opens = 0
        self.reads = 0
        self.url = None
        self.html = """
        <form>
          <label for="full_name">Full Name</label>
          <input id="full_name" name="full_name" type="text">
        </form>
        """

    def open(self, requested):
        self.opens += 1
        self.url = requested
        return self.html

    def read_current(self):
        self.reads += 1
        return self.html

    def click(self, _target):
        raise AssertionError("navigation must stay with the user")


def test_continue_existing_reuses_started_application_without_new_fee(monkeypatch, tmp_path):
    app, _database = _ready(monkeypatch, tmp_path)
    monkeypatch.setenv("FORMBHARAT_BYPASS_FILL_FEE", "1")
    with app.test_request_context("/"):
        bind_test_session(session, 1)
        fee = create_fee(None, 1, "upi", form_key="licence")
        application_id = fee["application_id"]
        first = claim_agent_start(application_id, 1, form_key="licence")
        assert first["status"] == "started"
        with pytest.raises(FillFeeError, match="already started"):
            claim_agent_start(application_id, 1, form_key="licence")
        resumed = claim_agent_start(
            application_id, 1, form_key="licence", continue_existing=True
        )
        assert resumed["id"] == application_id
        assert resumed["status"] == "started"
        assert get_application(application_id)["status"] == "started"
        assert fill_fee.get_fee(fee["id"])["status"] == "unpaid"


def test_reread_without_browser_reopens_same_started_application(monkeypatch, tmp_path):
    from app import profile as profile_module
    from app import verified_profile
    from app.rendered_assist import run_local_assist
    from app.test_payment_support import grant_paid, signed_in

    monkeypatch.setattr(profile_module, "DB_PATH", tmp_path / "reopen.db")
    monkeypatch.setattr(verified_profile, "DB_PATH", tmp_path / "reopen.db")
    from app import document_vault

    monkeypatch.setattr(document_vault, "DB_PATH", str(tmp_path / "reopen.db"))
    monkeypatch.setattr(document_vault, "STORAGE_DIR", str(tmp_path / "documents"))
    verified_profile.save_verified_profile(
        {"name": "Sunil Kumar", "mobile": "9876543210"},
        profile_id=1,
        verified=True,
    )
    url = _file_url(tmp_path)
    factories = []

    def factory():
        browser = _FakeBrowser()
        factories.append(browser)
        return browser

    with signed_in(1):
        application_id = grant_paid(monkeypatch, tmp_path / "reopen.db")
        claim_agent_start(application_id, 1, vacancy_id=1)
        # Previous Edge session is gone.
        sessions = {}
        result = run_local_assist(
            {
                "action": "reread",
                "profile_id": 1,
                "application_id": application_id,
                "vacancy_id": 1,
                "url": url,
            },
            sessions,
            factory,
        )

    assert result.get("reopened") is True
    assert result.get("submitted") is False
    assert result.get("success") is True
    assert len(factories) == 1
    assert factories[0].opens == 1
    assert get_application(application_id)["status"] == "started"
    assert 1 in sessions


def test_open_with_continue_existing_opens_new_browser_for_started_app(
    monkeypatch, tmp_path
):
    from app import profile as profile_module
    from app import verified_profile
    from app.rendered_assist import run_local_assist
    from app.test_payment_support import grant_paid, signed_in

    monkeypatch.setattr(profile_module, "DB_PATH", tmp_path / "reopen.db")
    monkeypatch.setattr(verified_profile, "DB_PATH", tmp_path / "reopen.db")
    from app import document_vault

    monkeypatch.setattr(document_vault, "DB_PATH", str(tmp_path / "reopen.db"))
    monkeypatch.setattr(document_vault, "STORAGE_DIR", str(tmp_path / "documents"))
    verified_profile.save_verified_profile(
        {"name": "Sunil Kumar", "mobile": "9876543210"},
        profile_id=1,
        verified=True,
    )
    url = _file_url(tmp_path)
    factories = []

    def factory():
        browser = _FakeBrowser()
        factories.append(browser)
        return browser

    with signed_in(1):
        application_id = grant_paid(monkeypatch, tmp_path / "reopen.db")
        claim_agent_start(application_id, 1, vacancy_id=1)
        result = run_local_assist(
            {
                "action": "open",
                "profile_id": 1,
                "application_id": application_id,
                "vacancy_id": 1,
                "url": url,
                "continue_existing": True,
            },
            {},
            factory,
        )

    assert result.get("success") is True
    assert result.get("submitted") is False
    assert len(factories) == 1
    assert factories[0].opens == 1
    assert get_application(application_id)["id"] == application_id
    assert get_application(application_id)["status"] == "started"


def test_production_still_blocks_unpaid_reopen(monkeypatch, tmp_path):
    app, _database = _ready(monkeypatch, tmp_path)
    monkeypatch.setenv("FORMBHARAT_ENV", "production")
    monkeypatch.setenv("FORMBHARAT_BYPASS_FILL_FEE", "1")
    with app.test_request_context("/"):
        bind_test_session(session, 1)
        fee = create_fee(None, 1, "upi", form_key="licence")
        with pytest.raises(FillFeeError, match="verified payment"):
            claim_agent_start(fee["application_id"], 1, form_key="licence")
        with pytest.raises(FillFeeError, match="verified payment"):
            claim_agent_start(
                fee["application_id"],
                1,
                form_key="licence",
                continue_existing=True,
            )
