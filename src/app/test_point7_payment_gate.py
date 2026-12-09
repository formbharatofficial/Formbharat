"""Point 7 stage 1: captured ₹20 payment before one agent start. No network."""

import hashlib
import hmac
import sqlite3
import threading

from flask import Flask, session

from app.testing_access import bind_test_session

from app import fill_fee, vacancy
from app.fill_fee import (
    FEE_PAISE,
    FillFeeError,
    claim_agent_start,
    confirm_razorpay_payment,
    create_fee,
    get_application,
    has_paid_fee,
    payment_lookup,
    remember_provider_order,
)


def _sign(order_id, payment_id, secret="super-secret"):
    return hmac.new(
        secret.encode("utf-8"),
        f"{order_id}|{payment_id}".encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()


def _captured(order_id, payment_id, amount=FEE_PAISE, currency="INR", status="captured"):
    return {
        "id": payment_id,
        "order_id": order_id,
        "amount": amount,
        "currency": currency,
        "status": status,
    }


def _ready(monkeypatch, tmp_path):
    from app import profile
    database = tmp_path / "formbharat.db"
    monkeypatch.setattr(vacancy, "DB_PATH", database)
    monkeypatch.setattr(profile, "DB_PATH", database)
    monkeypatch.setattr(fill_fee, "_db_path", lambda: database)
    monkeypatch.setenv("FORMBHARAT_RAZORPAY_KEY_SECRET", "super-secret")
    monkeypatch.delenv("FORMBHARAT_RAZORPAY_KEY_ID", raising=False)
    vacancy.init_vacancy_db()
    fill_fee.init_fill_fee_db()
    vacancy.create_vacancy(
        title="Local Notice",
        organization="SSC",
        official_link="https://example.test/form",
    )
    app = Flask(__name__)
    app.secret_key = "point7-test"
    return app


def _pay(app, user_id=1, profile_id=1, vacancy_id=1, form_key="", order_id="order_1", payment_id="pay_1", lookup=None):
    with app.test_request_context("/"):
        bind_test_session(session, user_id)
        fee = create_fee(vacancy_id, profile_id, "upi", form_key=form_key)
        remember_provider_order(fee["id"], order_id)
        confirmed = confirm_razorpay_payment(
            order_id,
            payment_id,
            _sign(order_id, payment_id),
            lookup=lookup or (lambda _payment: _captured(order_id, payment_id)),
        )
    return confirmed


def test_captured_rupee_payment_authorizes_one_application(monkeypatch, tmp_path):
    app = _ready(monkeypatch, tmp_path)
    called = []

    def lookup(payment_id):
        called.append(payment_id)
        return _captured("order_1", payment_id)

    fee = _pay(app, lookup=lookup)
    assert fee["status"] == "paid"
    assert fee["amount_paise"] == 2000
    assert fee["currency"] == "INR"
    assert called == ["pay_1"]
    with app.test_request_context("/"):
        bind_test_session(session, 1)
        application = get_application(fee["application_id"])
        assert application["status"] == "authorized"
        assert application["user_id"] == 1
        assert application["profile_id"] == 1
        assert application["vacancy_id"] == 1
        assert has_paid_fee(1, 1) is True
        started = claim_agent_start(fee["application_id"], 1, vacancy_id=1)
    assert started["status"] == "started"
    with app.test_request_context("/"):
        bind_test_session(session, 1)
        try:
            claim_agent_start(fee["application_id"], 1, vacancy_id=1)
        except FillFeeError as error:
            assert "already started" in str(error)
        else:
            raise AssertionError("the agent started twice")


def test_bad_signature_does_not_call_lookup_or_mark_paid(monkeypatch, tmp_path):
    app = _ready(monkeypatch, tmp_path)
    with app.test_request_context("/"):
        bind_test_session(session, 1)
        fee = create_fee(1, 1, "upi")
        remember_provider_order(fee["id"], "order_bad")

        def lookup(_payment):
            raise AssertionError("lookup ran")

        try:
            confirm_razorpay_payment("order_bad", "pay_bad", "bad", lookup=lookup)
        except FillFeeError as error:
            assert "signature" in str(error)
        else:
            raise AssertionError("bad signature was accepted")
        assert fill_fee.get_fee(fee["id"])["status"] == "pending"


def test_wrong_order_amount_currency_pending_and_failed_are_rejected(monkeypatch, tmp_path):
    app = _ready(monkeypatch, tmp_path)
    cases = [
        ("order_mismatch", _captured("other_order", "pay_mismatch")),
        ("order_amount", _captured("order_amount", "pay_amount", amount=100)),
        ("order_currency", _captured("order_currency", "pay_currency", currency="USD")),
        ("order_pending", _captured("order_pending", "pay_pending", status="authorized")),
        ("order_failed", _captured("order_failed", "pay_failed", status="failed")),
    ]
    with app.test_request_context("/"):
        bind_test_session(session, 1)
        for index, (order_id, payment) in enumerate(cases, start=1):
            fee = create_fee(1, index, "upi")
            remember_provider_order(fee["id"], order_id)
            try:
                confirm_razorpay_payment(
                    order_id,
                    payment["id"],
                    _sign(order_id, payment["id"]),
                    lookup=lambda _payment, payment=payment: payment,
                )
            except FillFeeError:
                pass
            else:
                raise AssertionError(order_id)
            assert fill_fee.get_fee(fee["id"])["status"] == "pending"


def test_duplicate_callback_does_not_start_the_agent(monkeypatch, tmp_path):
    app = _ready(monkeypatch, tmp_path)
    fee = _pay(app)
    with app.test_request_context("/"):
        bind_test_session(session, 1)
        again = confirm_razorpay_payment(
            "order_1",
            "pay_1",
            _sign("order_1", "pay_1"),
            lookup=lambda _payment: _captured("order_1", "pay_1"),
        )
        application = get_application(again["application_id"])
    assert again["id"] == fee["id"]
    assert application["status"] == "authorized"
    assert application["started_at"] is None


def test_reused_payment_and_cross_user_are_rejected(monkeypatch, tmp_path):
    app = _ready(monkeypatch, tmp_path)
    fee = _pay(app, order_id="order_a", payment_id="pay_shared")
    with app.test_request_context("/"):
        bind_test_session(session, 1)
        claim_agent_start(fee["application_id"], 1, vacancy_id=1)
        second = create_fee(1, 1, "upi")
        remember_provider_order(second["id"], "order_b")
        try:
            confirm_razorpay_payment(
                "order_b",
                "pay_shared",
                _sign("order_b", "pay_shared"),
                lookup=lambda _payment: _captured("order_b", "pay_shared"),
            )
        except FillFeeError as error:
            assert "already used" in str(error)
        else:
            raise AssertionError("reused payment was accepted")
        assert fill_fee.get_fee(second["id"])["status"] == "pending"
    with app.test_request_context("/"):
        bind_test_session(session, 2)
        try:
            confirm_razorpay_payment(
                "order_a",
                "pay_shared",
                _sign("order_a", "pay_shared"),
                lookup=lambda _payment: _captured("order_a", "pay_shared"),
            )
        except FillFeeError as error:
            assert "matched" in str(error)
        else:
            raise AssertionError("another user confirmed the fee")


def test_cross_application_claim_is_rejected(monkeypatch, tmp_path):
    app = _ready(monkeypatch, tmp_path)
    fee = _pay(app)
    with app.test_request_context("/"):
        bind_test_session(session, 1)
        other = create_fee(None, 1, "upi", form_key="pan")
        try:
            claim_agent_start(other["application_id"], 1, form_key="pan")
        except FillFeeError as error:
            assert "verified payment" in str(error)
        else:
            raise AssertionError("an unpaid application started")
        try:
            claim_agent_start(fee["application_id"], 1, vacancy_id=99)
        except FillFeeError as error:
            assert "another application" in str(error)
        else:
            raise AssertionError("the fee authorized a different vacancy")
        try:
            claim_agent_start(fee["application_id"], 2, vacancy_id=1)
        except FillFeeError as error:
            assert "another application" in str(error)
        else:
            raise AssertionError("the fee authorized a different profile")


def test_direct_run_local_assist_is_blocked_without_payment(monkeypatch, tmp_path):
    from app.rendered_assist import run_local_assist

    _ready(monkeypatch, tmp_path)
    app = Flask(__name__)
    app.secret_key = "point7-test"
    opened = []

    def factory():
        opened.append("opened")
        raise AssertionError("browser started")

    with app.test_request_context("/"):
        bind_test_session(session, 1)
        try:
            run_local_assist(
                {"url": "https://example.test/form", "profile_id": 1, "application_id": 1, "vacancy_id": 1},
                {},
                factory,
            )
        except FillFeeError as error:
            assert "verified payment" in str(error)
        else:
            raise AssertionError("assist started without payment")
    assert opened == []


def test_duplicate_starts_lose_the_race(monkeypatch, tmp_path):
    app = _ready(monkeypatch, tmp_path)
    fee = _pay(app, order_id="order_race", payment_id="pay_race")
    results = []

    def once():
        worker = Flask(__name__)
        worker.secret_key = "point7-test"
        with worker.test_request_context("/"):
            bind_test_session(session, 1)
            try:
                claim_agent_start(fee["application_id"], 1, vacancy_id=1)
                results.append("started")
            except FillFeeError:
                results.append("blocked")

    threads = [threading.Thread(target=once) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert results.count("started") == 1
    assert results.count("blocked") == 1


def test_failed_confirm_rolls_back(monkeypatch, tmp_path):
    app = _ready(monkeypatch, tmp_path)
    fee = _pay(app, order_id="order_keep", payment_id="pay_keep")
    with app.test_request_context("/"):
        bind_test_session(session, 1)
        claim_agent_start(fee["application_id"], 1, vacancy_id=1)
        second = create_fee(1, 1, "upi")
        remember_provider_order(second["id"], "order_roll")
        try:
            confirm_razorpay_payment(
                "order_roll",
                "pay_keep",
                _sign("order_roll", "pay_keep"),
                lookup=lambda _payment: _captured("order_roll", "pay_keep"),
            )
        except FillFeeError:
            pass
        else:
            raise AssertionError("rollback case was committed")
        rolled = fill_fee.get_fee(second["id"])
        kept = fill_fee.get_fee(fee["id"])
    assert rolled["status"] == "pending"
    assert kept["provider_payment_id"] == "pay_keep"
    connection = sqlite3.connect(tmp_path / "formbharat.db")
    try:
        count = connection.execute(
            "SELECT COUNT(*) FROM fill_fees WHERE provider_payment_id = ?",
            ("pay_keep",),
        ).fetchone()[0]
    finally:
        connection.close()
    assert count == 1


def test_live_lookup_is_disabled(monkeypatch):
    """A live key must stop before any payment request is opened."""
    monkeypatch.setenv("FORMBHARAT_RAZORPAY_KEY_ID", "rzp_live_disabled")
    monkeypatch.setenv("FORMBHARAT_RAZORPAY_KEY_SECRET", "not-sent")

    def opener(*_args, **_kwargs):
        raise AssertionError("lookup tried to open a connection")

    monkeypatch.setattr(fill_fee.request, "build_opener", opener)
    try:
        payment_lookup("pay_live")
    except FillFeeError as error:
        assert "not enabled" in str(error)
    else:
        raise AssertionError("live lookup ran")


def test_both_fill_routes_block_until_one_verified_start(monkeypatch, tmp_path):
    from app import apply_ui
    from app.request_guard import install_request_guard

    from app import profile
    database = tmp_path / "routes.db"
    monkeypatch.setattr(vacancy, "DB_PATH", database)
    monkeypatch.setattr(profile, "DB_PATH", database)
    monkeypatch.setattr(fill_fee, "_db_path", lambda: database)
    monkeypatch.setenv("FORMBHARAT_RAZORPAY_KEY_SECRET", "super-secret")
    vacancy.init_vacancy_db()
    fill_fee.init_fill_fee_db()
    vacancy.create_vacancy(
        title="Local Notice",
        organization="SSC",
        official_link="https://example.test/form",
    )
    calls = []

    def fake_assist(payload, sessions, factory):
        calls.append(dict(payload))
        return {"review": {"proposed": []}, "attachments": [], "verified_profile": False}

    monkeypatch.setattr(apply_ui, "_require_login", lambda: None)
    monkeypatch.setattr(apply_ui, "_slot", lambda: 1)
    monkeypatch.setattr("app.rendered_assist.run_local_assist", fake_assist)
    app = Flask(__name__)
    app.secret_key = "point7-routes"
    install_request_guard(app)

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
    blocked = client.post("/apply/1/fill", data={"csrf_token": token, "application_id": "1"})
    assert blocked.status_code == 400
    assert calls == []
    with app.test_request_context("/"):
        bind_test_session(session, 1)
        fee = create_fee(1, 1, "upi")
        remember_provider_order(fee["id"], "order_route")
        confirm_razorpay_payment(
            "order_route",
            "pay_route",
            _sign("order_route", "pay_route"),
            lookup=lambda _payment: _captured("order_route", "pay_route"),
        )
    token = client.get("/api/csrf").get_json()["token"]
    started = client.post(
        "/apply/1/fill",
        data={"csrf_token": token, "application_id": str(fee["application_id"])},
    )
    assert started.status_code == 200
    assert len(calls) == 1
    assert calls[0]["vacancy_id"] == 1
    token = client.get("/api/csrf").get_json()["token"]
    # Same started application may reopen in a new Edge session; no second fee.
    reopen = client.post(
        "/apply/1/fill",
        data={"csrf_token": token, "application_id": str(fee["application_id"])},
    )
    assert reopen.status_code == 200
    assert len(calls) == 2
    assert calls[1].get("continue_existing") is True
    assert not calls[1].get("start_nonce")
    with app.test_request_context("/"):
        bind_test_session(session, 1)
        form_fee = create_fee(None, 1, "upi", form_key="pan")
        assert get_application(fee["application_id"])["status"] == "started"
    token = client.get("/api/csrf").get_json()["token"]
    other = client.post(
        "/other-fill/pan/fill",
        data={
            "csrf_token": token,
            "application_id": str(form_fee["application_id"]),
            "service": "new",
        },
    )
    assert other.status_code == 400
    assert len(calls) == 2


def test_form_bharo_reopens_started_licence_unless_edge_is_open(monkeypatch, tmp_path):
    """A plain फॉर्म भरो continues the same started licence when Edge is gone."""
    from app import apply_ui
    from app.request_guard import install_request_guard

    from app import profile

    database = tmp_path / "licence-reopen.db"
    monkeypatch.setattr(vacancy, "DB_PATH", database)
    monkeypatch.setattr(profile, "DB_PATH", database)
    monkeypatch.setattr(fill_fee, "_db_path", lambda: database)
    monkeypatch.setenv("FORMBHARAT_RAZORPAY_KEY_SECRET", "super-secret")
    vacancy.init_vacancy_db()
    fill_fee.init_fill_fee_db()
    calls = []

    def fake_assist(payload, sessions, factory):
        calls.append(dict(payload))
        return {"review": {"proposed": []}, "attachments": [], "verified_profile": False}

    monkeypatch.setattr(apply_ui, "_require_login", lambda: None)
    monkeypatch.setattr(apply_ui, "_slot", lambda: 1)
    monkeypatch.setattr(apply_ui, "get_profile", lambda slot: {})
    monkeypatch.setattr(apply_ui, "_documents", lambda slot: [])
    monkeypatch.setattr(apply_ui, "_service_checks", lambda *args, **kwargs: [{"ok": True}])
    monkeypatch.setattr("app.rendered_assist.run_local_assist", fake_assist)
    app = Flask(__name__)
    app.secret_key = "licence-reopen"
    install_request_guard(app)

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
        stored["learner_choices"] = {
            "learner": {
                "state": "Uttar Pradesh",
                "district": "Fatehpur",
                "vehicle": "mcwg",
                "auth": "sarathi",
            }
        }
    with app.test_request_context("/"):
        bind_test_session(session, 1)
        fee = create_fee(None, 1, "upi", form_key="licence")
        remember_provider_order(fee["id"], "order_licence")
        confirm_razorpay_payment(
            "order_licence",
            "pay_licence",
            _sign("order_licence", "pay_licence"),
            lookup=lambda _payment: _captured("order_licence", "pay_licence"),
        )
    application_id = fee["application_id"]

    def post_fill(extra=None):
        token = client.get("/api/csrf").get_json()["token"]
        data = {
            "csrf_token": token,
            "application_id": str(application_id),
            "service": "learner",
        }
        if extra:
            data.update(extra)
        return client.post("/other-fill/licence/fill", data=data)

    unpaid = client.post(
        "/other-fill/licence/fill",
        data={
            "csrf_token": client.get("/api/csrf").get_json()["token"],
            "application_id": "999",
            "service": "learner",
        },
    )
    assert unpaid.status_code == 400
    assert calls == []

    pay_page = client.get("/other-fill/licence/pay?service=learner").get_data(as_text=True)
    assert "फिर से भरो" not in pay_page
    assert 'id="formbharat-start-fill"' in pay_page

    first = post_fill()
    assert first.status_code == 200
    assert len(calls) == 1
    assert calls[0].get("form_key") == "licence"
    assert calls[0].get("start_nonce")
    assert get_application(application_id)["status"] == "started"

    pay_page = client.get("/other-fill/licence/pay?service=learner").get_data(as_text=True)
    assert 'id="formbharat-again-fill"' in pay_page
    assert "फिर से भरो" in pay_page
    assert 'name="again" value="yes"' in pay_page
    assert f'name="application_id" value="{application_id}"' in pay_page
    connection = sqlite3.connect(database)
    try:
        fees_before = connection.execute("SELECT COUNT(*) FROM fill_fees").fetchone()[0]
        apps_before = connection.execute("SELECT COUNT(*) FROM fill_applications").fetchone()[0]
    finally:
        connection.close()

    reopened = post_fill()
    assert reopened.status_code == 200
    assert "already started" not in reopened.get_data(as_text=True)
    assert len(calls) == 2
    assert calls[1].get("continue_existing") is True
    assert not calls[1].get("start_nonce")
    assert calls[1].get("application_id") == str(application_id) or calls[1].get("application_id") == application_id
    assert get_application(application_id)["status"] == "started"
    connection = sqlite3.connect(database)
    try:
        assert connection.execute("SELECT COUNT(*) FROM fill_fees").fetchone()[0] == fees_before
        assert connection.execute("SELECT COUNT(*) FROM fill_applications").fetchone()[0] == apps_before
    finally:
        connection.close()

    app.extensions.setdefault("local_browser_sessions", {})[1] = type(
        "LiveBrowser", (), {"_browser_alive": lambda self: True}
    )()
    blocked = post_fill()
    assert blocked.status_code == 400
    assert "already started" in blocked.get_data(as_text=True)
    assert "Submit नहीं हुआ" in blocked.get_data(as_text=True)
    assert len(calls) == 2

    app.extensions["local_browser_sessions"][1] = type(
        "DeadBrowser", (), {"_browser_alive": lambda self: False}
    )()
    after_close = post_fill()
    assert after_close.status_code == 200
    assert len(calls) == 3
    assert calls[2].get("continue_existing") is True
