"""Learner / other-fill Razorpay test checkout. Mocked transport only."""

from __future__ import annotations

import hashlib
import hmac
import importlib.util
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

from bs4 import BeautifulSoup
from flask import Flask, session

from app import apply_ui, fill_fee, profile, vacancy
from app.fill_fee import (
    FEE_PAISE,
    FillFeeError,
    claim_agent_start,
    confirm_razorpay_payment,
    create_fee,
    create_test_order,
    has_paid_fee,
)
from app.profile import save_profile
from app.testing_access import bind_test_session, own_test_profiles, sign_in_test_client


def _order(payload, suffix="1"):
    return {
        "id": f"order_test_{suffix}",
        "amount": payload["amount"],
        "currency": payload["currency"],
        "notes": payload["notes"],
    }


def _sign(secret, order_id, payment_id):
    return hmac.new(
        secret.encode("utf-8"),
        f"{order_id}|{payment_id}".encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()


def _ready_profile(db_path):
    save_profile({
        "name": "Ready User",
        "email": "ready@example.com",
        "mobile": "9000000011",
        "dob": "1990-01-01",
        "address": "Lucknow",
        "state": "Uttar Pradesh",
        "father_name": "Father User",
    })
    stamp = datetime.now(timezone.utc).isoformat()
    conn = sqlite3.connect(db_path)
    for doc_type, ref in (("photo", "DOC-PHOTO"), ("signature", "DOC-SIGN")):
        conn.execute(
            """
            INSERT INTO documents (
                profile_id, doc_type, original_filename, storage_path,
                created_at, updated_at, document_reference
            ) VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (1, doc_type, doc_type + ".jpg", doc_type + ".jpg", stamp, stamp, ref),
        )
    conn.commit()
    conn.close()


def _client(monkeypatch, tmp_path, key="rzp_test_learner", secret="learner-secret"):
    from app import application_tracker, document_vault, verified_profile

    db = tmp_path / "formbharat.db"
    storage = tmp_path / "documents"
    monkeypatch.setenv("FORMBHARAT_DATABASE_PATH", str(db))
    monkeypatch.setenv("FORMBHARAT_STORAGE_DIR", str(storage))
    monkeypatch.setenv("FORMBHARAT_RAZORPAY_KEY_ID", key)
    monkeypatch.setenv("FORMBHARAT_RAZORPAY_KEY_SECRET", secret)
    monkeypatch.delenv("FORMBHARAT_RAZORPAY_LOCAL_CHECKOUT", raising=False)
    monkeypatch.setattr(vacancy, "DB_PATH", db)
    monkeypatch.setattr(application_tracker, "DB_PATH", db)
    monkeypatch.setattr(profile, "DB_PATH", db)
    monkeypatch.setattr(verified_profile, "DB_PATH", db)
    monkeypatch.setattr(document_vault, "DB_PATH", str(db))
    monkeypatch.setattr(document_vault, "STORAGE_DIR", str(storage))
    monkeypatch.setattr(fill_fee, "_db_path", lambda: db)
    vacancy.init_vacancy_db()
    fill_fee.init_fill_fee_db()
    document_vault.init_db()
    profile.init_db()
    own_test_profiles(db, profile_ids=(1,), user_id=1)
    _ready_profile(db)

    spec = importlib.util.spec_from_file_location(
        "formbharat_other_fill_pay_main",
        Path(__file__).resolve().parents[1] / "main.py",
    )
    loaded = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(loaded)
    loaded.app.config["TESTING"] = True
    loaded.app.secret_key = "other-fill-pay-test"
    return sign_in_test_client(loaded.app.test_client(), 1), secret


def _learner_ready(client):
    page = client.get("/other-fill/licence/check?service=learner").get_data(as_text=True)
    token = BeautifulSoup(page, "html.parser").find("input", {"name": "csrf_token"})["value"]
    chosen = client.post(
        "/other-fill/licence/check?service=learner",
        data={
            "csrf_token": token,
            "learner_state": "Uttar Pradesh",
            "learner_district": "Lucknow",
            "learner_vehicle": "lmv",
            "learner_auth": "aadhaar",
        },
    )
    assert chosen.status_code == 200
    return chosen.get_data(as_text=True)


def test_learner_test_order_is_2000_inr(monkeypatch, tmp_path):
    db = tmp_path / "amt.db"
    monkeypatch.setenv("FORMBHARAT_RAZORPAY_KEY_ID", "rzp_test_amt")
    monkeypatch.setenv("FORMBHARAT_RAZORPAY_KEY_SECRET", "amt-secret")
    monkeypatch.setattr(fill_fee, "_db_path", lambda: db)
    monkeypatch.setattr(profile, "DB_PATH", db)
    fill_fee.init_fill_fee_db()
    profile.init_db()
    own_test_profiles(db, profile_ids=(1,), user_id=1)
    seen = []

    def transport(payload):
        seen.append(dict(payload))
        return _order(payload, "amt")

    app = Flask(__name__)
    app.secret_key = "amt"
    with app.test_request_context("/"):
        bind_test_session(session, 1)
        fee = create_fee(None, 1, "upi", form_key="licence")
        ordered = create_test_order(fee["id"], transport=transport)
    assert seen[0]["amount"] == 2000
    assert seen[0]["currency"] == "INR"
    assert ordered["amount_paise"] == FEE_PAISE
    assert ordered["provider_order_id"] == "order_test_amt"


def test_learner_pay_page_renders_razorpay_checkout(monkeypatch, tmp_path):
    client, _secret = _client(monkeypatch, tmp_path)
    monkeypatch.setattr(fill_fee, "order_transport", lambda payload: _order(payload, "page"))
    _learner_ready(client)
    pay = client.get("/other-fill/licence/pay?service=learner")
    assert pay.status_code == 200
    page = pay.get_data(as_text=True)
    assert "टेस्ट चेकआउट खोलें" in page
    assert "learner-secret" not in page
    token = BeautifulSoup(page, "html.parser").find("input", {"name": "csrf_token"})["value"]
    created = client.post(
        "/other-fill/licence/checkout?service=learner",
        data={"csrf_token": token},
        follow_redirects=True,
    )
    ready = created.get_data(as_text=True)
    assert 'data-amount="2000"' in ready
    assert 'data-currency="INR"' in ready
    assert "checkout.razorpay.com" in ready
    assert "Razorpay Test Checkout" in ready


def test_learner_live_keys_refuse_checkout_script(monkeypatch, tmp_path):
    client, _secret = _client(monkeypatch, tmp_path, key="rzp_live_blocked", secret="live-secret")
    _learner_ready(client)
    page = client.get("/other-fill/licence/pay?service=learner").get_data(as_text=True)
    assert "Live Razorpay is refused" in page
    assert "checkout.razorpay.com" not in page
    assert "live-secret" not in page


def test_confirm_paths_with_mocked_lookup(monkeypatch, tmp_path):
    db = tmp_path / "confirm.db"
    monkeypatch.setenv("FORMBHARAT_RAZORPAY_KEY_ID", "rzp_test_confirm")
    monkeypatch.setenv("FORMBHARAT_RAZORPAY_KEY_SECRET", "confirm-secret")
    monkeypatch.setattr(fill_fee, "_db_path", lambda: db)
    monkeypatch.setattr(profile, "DB_PATH", db)
    fill_fee.init_fill_fee_db()
    profile.init_db()
    own_test_profiles(db, profile_ids=(1,), user_id=1)
    secret = "confirm-secret"

    app = Flask(__name__)
    app.secret_key = "confirm"
    with app.test_request_context("/"):
        bind_test_session(session, 1)
        fee = create_fee(None, 1, "upi", form_key="licence")
        ordered = create_test_order(fee["id"], transport=lambda payload: _order(payload, "confirm"))
        order_id = ordered["provider_order_id"]
        payment_id = "pay_confirm1"
        ok = confirm_razorpay_payment(
            order_id,
            payment_id,
            _sign(secret, order_id, payment_id),
            lookup=lambda _pid: {
                "id": payment_id,
                "order_id": order_id,
                "amount": 2000,
                "currency": "INR",
                "status": "captured",
            },
        )
        assert ok["status"] == "paid"
        assert has_paid_fee(0, 1, "licence") is True
        started = claim_agent_start(ok["application_id"], 1, form_key="licence")
        assert started["status"] == "started"

        fee2 = create_fee(None, 1, "upi", form_key="pan")
        ordered2 = create_test_order(fee2["id"], transport=lambda p: _order(p, "bad"))
        try:
            confirm_razorpay_payment(
                ordered2["provider_order_id"],
                "pay_bad",
                "0" * 64,
                lookup=lambda _pid: {
                    "id": "pay_bad",
                    "order_id": ordered2["provider_order_id"],
                    "amount": 2000,
                    "currency": "INR",
                    "status": "captured",
                },
            )
        except FillFeeError:
            pass
        else:
            raise AssertionError("bad signature accepted")

        fee3 = create_fee(None, 1, "upi", form_key="voter")
        ordered3 = create_test_order(fee3["id"], transport=lambda p: _order(p, "amt"))
        try:
            confirm_razorpay_payment(
                ordered3["provider_order_id"],
                "pay_amt",
                _sign(secret, ordered3["provider_order_id"], "pay_amt"),
                lookup=lambda _pid: {
                    "id": "pay_amt",
                    "order_id": ordered3["provider_order_id"],
                    "amount": 1500,
                    "currency": "INR",
                    "status": "captured",
                },
            )
        except FillFeeError:
            pass
        else:
            raise AssertionError("wrong amount accepted")

        fee4 = create_fee(None, 1, "upi", form_key="aadhaar")
        ordered4 = create_test_order(fee4["id"], transport=lambda p: _order(p, "cur"))
        try:
            confirm_razorpay_payment(
                ordered4["provider_order_id"],
                "pay_cur",
                _sign(secret, ordered4["provider_order_id"], "pay_cur"),
                lookup=lambda _pid: {
                    "id": "pay_cur",
                    "order_id": ordered4["provider_order_id"],
                    "amount": 2000,
                    "currency": "USD",
                    "status": "captured",
                },
            )
        except FillFeeError:
            pass
        else:
            raise AssertionError("wrong currency accepted")

        fee5 = create_fee(None, 1, "upi", form_key="ration")
        ordered5 = create_test_order(fee5["id"], transport=lambda p: _order(p, "fail"))
        try:
            confirm_razorpay_payment(
                ordered5["provider_order_id"],
                "pay_fail",
                _sign(secret, ordered5["provider_order_id"], "pay_fail"),
                lookup=lambda _pid: {
                    "id": "pay_fail",
                    "order_id": ordered5["provider_order_id"],
                    "amount": 2000,
                    "currency": "INR",
                    "status": "failed",
                },
            )
        except FillFeeError:
            pass
        else:
            raise AssertionError("failed payment accepted")

        fee6 = create_fee(None, 1, "upi", form_key="shram")
        ordered6 = create_test_order(fee6["id"], transport=lambda p: _order(p, "dup"))
        try:
            confirm_razorpay_payment(
                ordered6["provider_order_id"],
                payment_id,
                _sign(secret, ordered6["provider_order_id"], payment_id),
                lookup=lambda _pid: {
                    "id": payment_id,
                    "order_id": ordered6["provider_order_id"],
                    "amount": 2000,
                    "currency": "INR",
                    "status": "captured",
                },
            )
        except FillFeeError:
            pass
        else:
            raise AssertionError("duplicate payment id accepted")


def test_unpaid_learner_fill_stays_blocked(monkeypatch, tmp_path):
    client, _secret = _client(monkeypatch, tmp_path)
    _learner_ready(client)
    pay_page = client.get("/other-fill/licence/pay?service=learner").get_data(as_text=True)
    token = BeautifulSoup(pay_page, "html.parser").find("input", {"name": "csrf_token"})["value"]
    app_id = BeautifulSoup(pay_page, "html.parser").find("input", {"name": "application_id"})["value"]
    seen = {}

    def fake_site_fill(*_args, **_kwargs):
        seen["called"] = True
        return {
            "filled_count": 0,
            "skipped_count": 0,
            "verified_profile": True,
            "review": {"proposed": []},
            "attachments": [],
        }

    monkeypatch.setattr(apply_ui, "_site_fill", fake_site_fill)
    filled = client.post(
        "/other-fill/licence/fill",
        data={"csrf_token": token, "service": "learner", "application_id": app_id},
    )
    assert filled.status_code == 400
    assert seen == {}


def test_verified_payment_reaches_assist_flow(monkeypatch, tmp_path):
    client, secret = _client(monkeypatch, tmp_path)
    monkeypatch.setattr(fill_fee, "order_transport", lambda payload: _order(payload, "assist"))
    _learner_ready(client)
    token = BeautifulSoup(
        client.get("/other-fill/licence/pay?service=learner").get_data(as_text=True),
        "html.parser",
    ).find("input", {"name": "csrf_token"})["value"]
    client.post("/other-fill/licence/checkout?service=learner", data={"csrf_token": token})
    pay_page = client.get("/other-fill/licence/pay?service=learner").get_data(as_text=True)
    order_el = BeautifulSoup(pay_page, "html.parser").find(id="formbharat-order")
    order_id = order_el["data-order"]
    application_id = order_el["data-application"]
    payment_id = "pay_assist1"
    monkeypatch.setattr(
        apply_ui,
        "payment_lookup",
        lambda _pid: {
            "id": payment_id,
            "order_id": order_id,
            "amount": 2000,
            "currency": "INR",
            "status": "captured",
        },
    )
    verify = client.post(
        "/api/fill-fee/razorpay",
        json={
            "razorpay_order_id": order_id,
            "razorpay_payment_id": payment_id,
            "razorpay_signature": _sign(secret, order_id, payment_id),
        },
        headers={"X-FormBharat-Token": token},
    )
    assert verify.status_code == 200
    assert verify.get_json()["status"] == "paid"
    seen = {}

    def fake_site_fill(slot, url, again=False, learner_choice=None, **extra):
        seen["slot"] = slot
        seen["learner_choice"] = learner_choice
        seen["application_id"] = extra.get("application_id")
        seen["form_key"] = extra.get("form_key")
        return {
            "filled_count": 1,
            "skipped_count": 0,
            "verified_profile": True,
            "review": {"proposed": []},
            "attachments": [],
        }

    monkeypatch.setattr(apply_ui, "_site_fill", fake_site_fill)
    token2 = BeautifulSoup(
        client.get("/other-fill/licence/pay?service=learner").get_data(as_text=True),
        "html.parser",
    ).find("input", {"name": "csrf_token"})["value"]
    filled = client.post(
        "/other-fill/licence/fill",
        data={
            "csrf_token": token2,
            "service": "learner",
            "application_id": application_id,
        },
    )
    assert filled.status_code == 200
    assert seen["form_key"] == "licence"
    assert str(seen["application_id"]) == str(application_id)
    assert seen["learner_choice"]["state"] == "Uttar Pradesh"


def test_cancel_event_does_not_mark_paid(monkeypatch, tmp_path):
    client, _secret = _client(monkeypatch, tmp_path)
    monkeypatch.setattr(fill_fee, "order_transport", lambda payload: _order(payload, "cancel"))
    _learner_ready(client)
    token = BeautifulSoup(
        client.get("/other-fill/licence/pay?service=learner").get_data(as_text=True),
        "html.parser",
    ).find("input", {"name": "csrf_token"})["value"]
    client.post("/other-fill/licence/checkout?service=learner", data={"csrf_token": token})
    token = BeautifulSoup(
        client.get("/other-fill/licence/pay?service=learner").get_data(as_text=True),
        "html.parser",
    ).find("input", {"name": "csrf_token"})["value"]
    client.post(
        "/other-fill/licence/checkout-event?service=learner",
        data={"csrf_token": token, "event": "cancel"},
    )
    assert has_paid_fee(0, 1, "licence") is False


def test_order_creation_failure_shows_visible_error(monkeypatch, tmp_path):
    client, _secret = _client(monkeypatch, tmp_path)

    def boom(_payload):
        raise FillFeeError("Razorpay order could not be created (HTTP 401).")

    monkeypatch.setattr(fill_fee, "order_transport", boom)
    _learner_ready(client)
    token = BeautifulSoup(
        client.get("/other-fill/licence/pay?service=learner").get_data(as_text=True),
        "html.parser",
    ).find("input", {"name": "csrf_token"})["value"]
    failed = client.post(
        "/other-fill/licence/checkout?service=learner",
        data={"csrf_token": token},
        follow_redirects=True,
    )
    page = failed.get_data(as_text=True)
    assert failed.status_code == 200
    assert "formbharat-checkout-error" in page
    assert "HTTP 401" in page
    assert "checkout.razorpay.com" not in page
    assert "Razorpay Test Checkout" not in page
    assert "learner-secret" not in page


def test_long_secret_is_accepted_and_can_reach_ready_checkout(monkeypatch, tmp_path):
    long_secret = "x" * 112
    client, _secret = _client(
        monkeypatch,
        tmp_path,
        key="rzp_test_okkey12",
        secret=long_secret,
    )
    report = fill_fee.razorpay_config_report()
    assert report["ok"] is True
    assert "secret_length" not in report["issues"]
    assert long_secret not in str(report)
    monkeypatch.setattr(fill_fee, "order_transport", lambda payload: _order(payload, "long"))
    _learner_ready(client)
    token = BeautifulSoup(
        client.get("/other-fill/licence/pay?service=learner").get_data(as_text=True),
        "html.parser",
    ).find("input", {"name": "csrf_token"})["value"]
    ready = client.post(
        "/other-fill/licence/checkout?service=learner",
        data={"csrf_token": token},
        follow_redirects=True,
    ).get_data(as_text=True)
    assert "checkout.razorpay.com" in ready
    assert "Razorpay Test Checkout" in ready
    assert "order_test_long" in ready
    assert long_secret not in ready


def test_empty_secret_refuses_checkout_without_ready_script(monkeypatch, tmp_path):
    client, _secret = _client(monkeypatch, tmp_path, key="rzp_test_okkey12", secret="")
    report = fill_fee.razorpay_config_report()
    assert report["ok"] is False
    assert report["mode"] == "missing"
    _learner_ready(client)
    page = client.get("/other-fill/licence/pay?service=learner").get_data(as_text=True)
    assert "Razorpay test checkout is not configured" in page
    assert "checkout.razorpay.com" not in page


def test_wrong_key_id_refuses_checkout_script(monkeypatch, tmp_path):
    client, _secret = _client(
        monkeypatch,
        tmp_path,
        key="bad_key_not_razorpay",
        secret="valid-looking-secret",
    )
    report = fill_fee.razorpay_config_report()
    assert report["ok"] is False
    assert "key_id_prefix" in report["issues"]
    _learner_ready(client)
    page = client.get("/other-fill/licence/pay?service=learner").get_data(as_text=True)
    assert "Live Razorpay is refused" in page or "not configured" in page
    assert "checkout.razorpay.com" not in page
    assert "valid-looking-secret" not in page


def test_successful_test_order_renders_checkout_js_only_when_ready(monkeypatch, tmp_path):
    client, secret = _client(monkeypatch, tmp_path)
    monkeypatch.setattr(fill_fee, "order_transport", lambda payload: _order(payload, "ready"))
    _learner_ready(client)
    before = client.get("/other-fill/licence/pay?service=learner").get_data(as_text=True)
    assert "checkout.razorpay.com" not in before
    token = BeautifulSoup(before, "html.parser").find("input", {"name": "csrf_token"})["value"]
    after = client.post(
        "/other-fill/licence/checkout?service=learner",
        data={"csrf_token": token},
        follow_redirects=True,
    ).get_data(as_text=True)
    assert "checkout.razorpay.com" in after
    assert "Razorpay Test Checkout" in after
    assert 'data-amount="2000"' in after
    assert "order_test_ready" in after
    assert secret not in after
    assert "formbharat-checkout-error" not in after
