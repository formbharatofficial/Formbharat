"""Test helper that pays through the real confirm path. It does not call Razorpay."""

import hashlib
import hmac
import sqlite3
from contextlib import contextmanager
from pathlib import Path

from flask import Flask, session

from app.fill_fee import (
    confirm_razorpay_payment,
    create_fee,
    remember_provider_order,
)


@contextmanager
def signed_in(user_id=1):
    app = Flask(__name__)
    app.secret_key = "payment-support-test"
    context = app.test_request_context("/")
    context.push()
    from app.testing_access import bind_test_session
    bind_test_session(session, user_id)
    try:
        yield
    finally:
        context.pop()


def grant_paid(monkeypatch, database, profile_id=1, vacancy_id=1, user_id=None):
    from app import fill_fee, vacancy

    monkeypatch.setattr(fill_fee, "_db_path", lambda: database)
    monkeypatch.setattr(vacancy, "DB_PATH", database)
    monkeypatch.setenv("FORMBHARAT_RAZORPAY_KEY_SECRET", "payment-support-secret")
    vacancy.init_vacancy_db()
    if vacancy.get_vacancy(vacancy_id) is None:
        vacancy.create_vacancy(
            title="Local Notice",
            organization="SSC",
            official_link="https://example.test/form",
        )
    from app import profile as profile_module

    owner = user_id or session.get("user_id")
    if Path(profile_module.DB_PATH).resolve() == Path(database).resolve():
        profile_module.init_db()
        connection = sqlite3.connect(database)
        try:
            connection.execute(
                """
                INSERT INTO profile (id, owner_user_id)
                VALUES (?, ?)
                ON CONFLICT(id) DO UPDATE SET owner_user_id = excluded.owner_user_id
                """,
                (profile_id, owner),
            )
            connection.commit()
        finally:
            connection.close()
    fee = create_fee(vacancy_id, profile_id, "upi")
    order_id = f"order_{fee['id']}"
    payment_id = f"pay_{fee['id']}"
    remember_provider_order(fee["id"], order_id)
    signature = hmac.new(
        b"payment-support-secret",
        f"{order_id}|{payment_id}".encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()
    confirmed = confirm_razorpay_payment(
        order_id,
        payment_id,
        signature,
        lookup=lambda _payment: {
            "id": payment_id,
            "order_id": order_id,
            "amount": 2000,
            "currency": "INR",
            "status": "captured",
        },
    )
    return confirmed["application_id"]
