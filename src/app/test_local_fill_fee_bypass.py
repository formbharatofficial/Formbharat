"""Local-only ₹20 FormBharat service-fee gate bypass. No Razorpay network."""

from __future__ import annotations

from pathlib import Path

from flask import Flask, session

from app import fill_fee, vacancy
from app.fill_fee import (
    FillFeeError,
    claim_agent_start,
    create_fee,
    get_application,
    get_fee,
    has_paid_fee,
    local_fill_fee_bypass_enabled,
)
from app.runtime_config import production_configuration_errors
from app.testing_access import bind_test_session


def _app(monkeypatch, tmp_path):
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
        title="Bypass Notice",
        organization="SSC",
        official_link="https://example.test/form",
    )
    app = Flask(__name__)
    app.secret_key = "bypass-test"
    return app


def test_local_bypass_starts_fill_without_rupee_payment(monkeypatch, tmp_path):
    app = _app(monkeypatch, tmp_path)
    monkeypatch.setenv("FORMBHARAT_BYPASS_FILL_FEE", "1")
    assert local_fill_fee_bypass_enabled() is True
    with app.test_request_context("/"):
        bind_test_session(session, 1)
        fee = create_fee(1, 1, "upi")
        assert fee["status"] == "unpaid"
        assert has_paid_fee(1, 1) is True
        started = claim_agent_start(fee["application_id"], 1, vacancy_id=1)
        assert started["status"] == "started"
        stored = get_fee(fee["id"])
        assert stored["status"] == "unpaid"
        assert not stored.get("provider_payment_id")
        assert stored.get("agent_started_at")


def test_production_keeps_unpaid_users_blocked_even_with_flag(monkeypatch, tmp_path):
    app = _app(monkeypatch, tmp_path)
    monkeypatch.setenv("FORMBHARAT_ENV", "production")
    monkeypatch.setenv("FORMBHARAT_BYPASS_FILL_FEE", "1")
    assert local_fill_fee_bypass_enabled() is False
    assert any(
        "FORMBHARAT_BYPASS_FILL_FEE" in item for item in production_configuration_errors()
    )
    with app.test_request_context("/"):
        bind_test_session(session, 1)
        fee = create_fee(1, 1, "upi")
        assert has_paid_fee(1, 1) is False
        try:
            claim_agent_start(fee["application_id"], 1, vacancy_id=1)
        except FillFeeError as error:
            assert "verified payment" in str(error).lower()
        else:
            raise AssertionError("production unpaid start was allowed")
        assert get_fee(fee["id"])["status"] == "unpaid"
        assert get_application(fee["application_id"])["status"] == "created"


def test_paid_user_flow_still_works_without_bypass(monkeypatch, tmp_path):
    import hashlib
    import hmac

    from app.fill_fee import confirm_razorpay_payment, remember_provider_order

    app = _app(monkeypatch, tmp_path)
    monkeypatch.setenv("FORMBHARAT_RAZORPAY_KEY_SECRET", "bypass-paid-secret")
    monkeypatch.delenv("FORMBHARAT_BYPASS_FILL_FEE", raising=False)
    assert local_fill_fee_bypass_enabled() is False
    with app.test_request_context("/"):
        bind_test_session(session, 1)
        fee = create_fee(1, 1, "upi")
        remember_provider_order(fee["id"], "order_bypass_paid")
        payment_id = "pay_bypass_paid"
        signature = hmac.new(
            b"bypass-paid-secret",
            f"order_bypass_paid|{payment_id}".encode("utf-8"),
            hashlib.sha256,
        ).hexdigest()
        paid = confirm_razorpay_payment(
            "order_bypass_paid",
            payment_id,
            signature,
            lookup=lambda _pid: {
                "id": payment_id,
                "order_id": "order_bypass_paid",
                "amount": 2000,
                "currency": "INR",
                "status": "captured",
            },
        )
        assert paid["status"] == "paid"
        assert has_paid_fee(1, 1) is True
        started = claim_agent_start(paid["application_id"], 1, vacancy_id=1)
        assert started["status"] == "started"


def test_bypass_leaves_otp_captcha_submit_safety_intact():
    browser_src = Path(__file__).with_name("browser.py").read_text(encoding="utf-8")
    assert "__fbSafetyStop" in browser_src
    assert "Automation cannot submit" in browser_src
    assert "CAPTCHA" in browser_src or "captcha" in browser_src.lower()
    assert "OTP" in browser_src or "otp" in browser_src.lower()
