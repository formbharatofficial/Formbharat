"""Point 7 checkout. Fake transport only. No Razorpay network."""

from flask import Flask, session

from app.testing_access import bind_test_session

from app import fill_fee, vacancy
from app.fill_fee import (
    FEE_PAISE,
    FillFeeError,
    checkout_mode,
    checkout_public,
    create_fee,
    create_test_order,
    payment_state,
    record_checkout_event,
)


def _app(monkeypatch, tmp_path, key="rzp_test_local", secret="local-test-secret"):
    from app import profile
    database = tmp_path / "formbharat.db"
    monkeypatch.setattr(vacancy, "DB_PATH", database)
    monkeypatch.setattr(profile, "DB_PATH", database)
    monkeypatch.setattr(fill_fee, "_db_path", lambda: database)
    monkeypatch.setenv("FORMBHARAT_RAZORPAY_KEY_ID", key)
    monkeypatch.setenv("FORMBHARAT_RAZORPAY_KEY_SECRET", secret)
    monkeypatch.delenv("FORMBHARAT_RAZORPAY_LOCAL_CHECKOUT", raising=False)
    vacancy.init_vacancy_db()
    fill_fee.init_fill_fee_db()
    vacancy.create_vacancy(
        title="Local Notice",
        organization="SSC",
        official_link="https://example.test/form",
    )
    app = Flask(__name__)
    app.secret_key = "checkout-test"
    return app


def _order(payload, suffix="1"):
    return {
        "id": f"order_test_{suffix}",
        "amount": payload["amount"],
        "currency": payload["currency"],
        "notes": payload["notes"],
    }


def test_test_order_is_2000_inr_and_reused_on_refresh(monkeypatch, tmp_path):
    app = _app(monkeypatch, tmp_path)
    seen = []

    def transport(payload):
        seen.append(dict(payload))
        return _order(payload, "1")

    with app.test_request_context("/"):
        bind_test_session(session, 1)
        fee = create_fee(1, 1, "upi")
        first = create_test_order(fee["id"], transport=transport)
        second = create_test_order(fee["id"], transport=transport)
    assert seen[0]["amount"] == 2000
    assert seen[0]["currency"] == "INR"
    assert seen[0]["notes"]["user_id"] == "1"
    assert seen[0]["notes"]["application_id"] == str(fee["application_id"])
    assert len(seen) == 1
    assert first["provider_order_id"] == second["provider_order_id"] == "order_test_1"
    assert first["status"] == "pending"
    assert payment_state(first)["state"] == "pending"


def test_wrong_amount_currency_and_network_failure_do_not_store_an_order(monkeypatch, tmp_path):
    app = _app(monkeypatch, tmp_path)
    with app.test_request_context("/"):
        bind_test_session(session, 1)
        fee = create_fee(1, 1, "upi")
        for body in (
            {"id": "order_bad", "amount": 100, "currency": "INR"},
            {"id": "order_bad", "amount": FEE_PAISE, "currency": "USD"},
        ):
            try:
                create_test_order(fee["id"], transport=lambda _payload, body=body: body)
            except FillFeeError:
                pass
            else:
                raise AssertionError("bad order was stored")
        try:
            create_test_order(fee["id"], transport=lambda _payload: (_ for _ in ()).throw(TimeoutError()))
        except FillFeeError:
            pass
        else:
            raise AssertionError("network failure stored an order")
        stored = fill_fee.get_fee(fee["id"])
    assert stored["provider_order_id"] == ""
    assert stored["status"] == "unpaid"


def test_missing_and_live_credentials_are_refused(monkeypatch, tmp_path):
    app = _app(monkeypatch, tmp_path, key="", secret="")
    assert checkout_mode() == "missing"
    monkeypatch.setenv("FORMBHARAT_RAZORPAY_KEY_ID", "rzp_live_secret")
    monkeypatch.setenv("FORMBHARAT_RAZORPAY_KEY_SECRET", "live-secret")
    assert checkout_mode() == "refused"
    public = checkout_public(None)
    assert public["key_id"] == ""
    assert public["mode"] == "refused"
    with app.test_request_context("/"):
        bind_test_session(session, 1)
        fee = create_fee(1, 1, "upi")
        try:
            create_test_order(fee["id"], transport=lambda payload: _order(payload))
        except FillFeeError as error:
            assert "not available" in str(error)
        else:
            raise AssertionError("live checkout was allowed")


def test_cancel_can_retry_without_a_second_application(monkeypatch, tmp_path):
    app = _app(monkeypatch, tmp_path)
    calls = []

    def transport(payload):
        calls.append(1)
        return _order(payload, str(len(calls)))

    with app.test_request_context("/"):
        bind_test_session(session, 1)
        fee = create_fee(1, 1, "upi")
        create_test_order(fee["id"], transport=transport)
        cancelled = record_checkout_event(fee["id"], "cancel")
        assert cancelled["status"] != "paid"
        assert payment_state(cancelled)["state"] == "cancelled"
        retried = create_test_order(fee["id"], transport=transport)
    assert retried["application_id"] == fee["application_id"]
    assert retried["provider_order_id"] == "order_test_2"
    assert len(calls) == 2


def test_checkout_page_hides_the_secret_and_blocks_live_script(monkeypatch, tmp_path):
    from app import apply_ui
    from app.request_guard import install_request_guard

    from app import profile
    database = tmp_path / "page.db"
    monkeypatch.setattr(vacancy, "DB_PATH", database)
    monkeypatch.setattr(profile, "DB_PATH", database)
    monkeypatch.setattr(fill_fee, "_db_path", lambda: database)
    monkeypatch.setenv("FORMBHARAT_RAZORPAY_KEY_ID", "rzp_test_page")
    monkeypatch.setenv("FORMBHARAT_RAZORPAY_KEY_SECRET", "page-secret-value")
    vacancy.init_vacancy_db()
    fill_fee.init_fill_fee_db()
    vacancy.create_vacancy(title="Local", organization="SSC", official_link="https://example.test/form")
    monkeypatch.setattr(apply_ui, "_require_login", lambda: None)
    monkeypatch.setattr(apply_ui, "_slot", lambda: 1)
    monkeypatch.setattr(fill_fee, "order_transport", lambda payload: _order(payload, "page"))

    app = Flask(__name__)
    app.secret_key = "checkout-page"
    install_request_guard(app)

    @app.before_request
    def _user():
        bind_test_session(session, 1)

    @app.get("/account")
    def account_page():
        return "account"

    @app.get("/profile")
    def profile_page():
        return "profile"

    @app.get("/vacancies")
    def vacancies_page():
        return "vacancies"

    @app.get("/other-forms")
    def other_forms_page():
        return "forms"

    apply_ui.register_apply_routes(app)
    client = app.test_client()
    with client.session_transaction() as stored:
        bind_test_session(stored, 1)
    token = client.get("/api/csrf").get_json()["token"]
    opened = client.post("/apply/1/pay", data={"csrf_token": token, "method": "upi"})
    token = client.get("/api/csrf").get_json()["token"]
    created = client.post("/apply/1/checkout", data={"csrf_token": token}, follow_redirects=True)
    page = created.get_data(as_text=True)
    assert "page-secret-value" not in page
    assert 'data-amount="2000"' in page
    assert 'data-currency="INR"' in page
    assert "checkout.razorpay.com" in page
    assert opened.status_code == 200
    monkeypatch.setenv("FORMBHARAT_RAZORPAY_KEY_ID", "rzp_live_page")
    refused = client.get("/apply/1/pay", follow_redirects=True)
    text = refused.get_data(as_text=True)
    assert "Live Razorpay is refused" in text
    assert "checkout.razorpay.com" not in text
    assert "page-secret-value" not in text


def test_client_status_and_lookup_failure_do_not_mark_paid(monkeypatch, tmp_path):
    import hashlib
    import hmac

    from app.fill_fee import confirm_razorpay_payment

    app = _app(monkeypatch, tmp_path)

    def sign(order_id, payment_id):
        return hmac.new(b"local-test-secret", f"{order_id}|{payment_id}".encode(), hashlib.sha256).hexdigest()

    with app.test_request_context("/"):
        bind_test_session(session, 1)
        fee = create_fee(1, 1, "upi")
        ordered = create_test_order(fee["id"], transport=lambda payload: _order(payload, "lookup"))
        try:
            confirm_razorpay_payment(
                ordered["provider_order_id"],
                "pay_lookup",
                sign(ordered["provider_order_id"], "pay_lookup"),
                lookup=lambda _payment: {
                    "id": "pay_lookup",
                    "order_id": ordered["provider_order_id"],
                    "amount": 2000,
                    "currency": "INR",
                    "status": "authorized",
                    "client_status": "captured",
                },
            )
        except FillFeeError:
            pass
        else:
            raise AssertionError("authorized payment was accepted")
        try:
            confirm_razorpay_payment(
                ordered["provider_order_id"],
                "pay_pending",
                sign(ordered["provider_order_id"], "pay_pending"),
                lookup=lambda _payment: {
                    "id": "pay_pending",
                    "order_id": ordered["provider_order_id"],
                    "amount": 2000,
                    "currency": "INR",
                    "status": "pending",
                },
            )
        except FillFeeError:
            pass
        else:
            raise AssertionError("pending payment was accepted")
        try:
            confirm_razorpay_payment(
                ordered["provider_order_id"],
                "pay_down",
                sign(ordered["provider_order_id"], "pay_down"),
                lookup=lambda _payment: (_ for _ in ()).throw(OSError("down")),
            )
        except FillFeeError:
            pass
        else:
            raise AssertionError("lookup failure was accepted")
        stored = fill_fee.get_fee(fee["id"])
    assert stored["status"] == "pending"


def test_local_success_starts_the_agent_once(monkeypatch, tmp_path):
    from app import apply_ui
    from app.request_guard import install_request_guard

    from app import profile
    database = tmp_path / "once.db"
    monkeypatch.setattr(vacancy, "DB_PATH", database)
    monkeypatch.setattr(profile, "DB_PATH", database)
    monkeypatch.setattr(fill_fee, "_db_path", lambda: database)
    monkeypatch.setenv("FORMBHARAT_RAZORPAY_KEY_ID", "rzp_test_once")
    monkeypatch.setenv("FORMBHARAT_RAZORPAY_KEY_SECRET", "once-secret")
    monkeypatch.setenv("FORMBHARAT_RAZORPAY_LOCAL_CHECKOUT", "1")
    vacancy.init_vacancy_db()
    fill_fee.init_fill_fee_db()
    vacancy.create_vacancy(title="Local", organization="SSC", official_link="http://127.0.0.1/form")
    starts = []

    def transport(payload):
        return _order(payload, "once")

    def lookup(payment_id):
        fee = fill_fee.get_fee(int(str(payment_id).split("_")[-1]))
        return {
            "id": payment_id,
            "order_id": fee["provider_order_id"],
            "amount": 2000,
            "currency": "INR",
            "status": "captured",
        }

    monkeypatch.setattr(fill_fee, "order_transport", transport)
    monkeypatch.setattr(apply_ui, "payment_lookup", lookup)
    monkeypatch.setattr(apply_ui, "_require_login", lambda: None)
    monkeypatch.setattr(apply_ui, "_slot", lambda: 1)

    def assist(payload, sessions, factory):
        starts.append(payload.get("application_id"))
        return {"review": {"proposed": []}, "attachments": [], "verified_profile": False}

    monkeypatch.setattr("app.rendered_assist.run_local_assist", assist)
    app = Flask(__name__)
    app.secret_key = "once"

    @app.before_request
    def _user():
        bind_test_session(session, 1)

    @app.get("/account")
    def account_page():
        return "account"

    @app.get("/profile")
    def profile_page():
        return "profile"

    @app.get("/vacancies")
    def vacancies_page():
        return "vacancies"

    @app.get("/other-forms")
    def other_forms_page():
        return "forms"

    install_request_guard(app)
    apply_ui.register_apply_routes(app)
    client = app.test_client()
    with client.session_transaction() as stored:
        bind_test_session(stored, 1)

    def token():
        return client.get("/api/csrf").get_json()["token"]

    client.post("/apply/1/pay", data={"csrf_token": token(), "method": "upi"})
    client.post("/apply/1/checkout", data={"csrf_token": token()})
    failed = client.post("/apply/1/fill", data={"csrf_token": token(), "application_id": "1"})
    assert failed.status_code == 400
    assert starts == []
    paid = client.post(
        "/apply/1/checkout-local",
        data={"csrf_token": token(), "event": "success"},
        follow_redirects=True,
    )
    assert "भुगतान सफल" in paid.get_data(as_text=True)
    assert "once-secret" not in paid.get_data(as_text=True)
    page = paid.get_data(as_text=True)
    application_id = page.split('name="application_id" value="', 1)[1].split('"', 1)[0]
    first = client.post("/apply/1/fill", data={"csrf_token": token(), "application_id": application_id})
    second = client.post("/apply/1/fill", data={"csrf_token": token(), "application_id": application_id})
    assert first.status_code == 200
    assert second.status_code == 400
    assert starts == [application_id]
    assert fill_fee.get_application(int(application_id))["status"] == "started"
