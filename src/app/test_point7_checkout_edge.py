"""Headed Edge payment flow on a local page. This is not Razorpay Checkout.js."""

import threading

from flask import Flask, request, session
from werkzeug.serving import make_server

from playwright.sync_api import sync_playwright

from app import apply_ui, fill_fee, vacancy
from app.browser import Browser
from app.request_guard import install_request_guard

SECRET = "edge-secret-value"


def test_headed_edge_local_checkout_starts_the_agent_once(tmp_path, monkeypatch):
    from app import profile
    database = tmp_path / "edge-checkout.db"
    monkeypatch.setattr(vacancy, "DB_PATH", database)
    monkeypatch.setattr(profile, "DB_PATH", database)
    monkeypatch.setattr(fill_fee, "_db_path", lambda: database)
    monkeypatch.setenv("FORMBHARAT_RAZORPAY_KEY_ID", "rzp_test_edge")
    monkeypatch.setenv("FORMBHARAT_RAZORPAY_KEY_SECRET", SECRET)
    monkeypatch.setenv("FORMBHARAT_RAZORPAY_LOCAL_CHECKOUT", "1")
    vacancy.init_vacancy_db()
    fill_fee.init_fill_fee_db()
    orders = []
    starts = []
    posts = []
    hosts = []

    def transport(payload):
        orders.append(payload["amount"])
        return {
            "id": f"order_edge_{len(orders)}",
            "amount": payload["amount"],
            "currency": payload["currency"],
            "notes": payload["notes"],
        }

    def lookup(payment_id):
        fee = fill_fee.get_fee(int(str(payment_id).rsplit("_", 1)[-1]))
        return {
            "id": payment_id,
            "order_id": fee["provider_order_id"],
            "amount": 2000,
            "currency": "INR",
            "status": "captured",
        }

    def assist(payload, sessions, factory):
        starts.append(str(payload.get("application_id")))
        return {"review": {"proposed": []}, "attachments": [], "verified_profile": False}

    monkeypatch.setattr(fill_fee, "order_transport", transport)
    monkeypatch.setattr(apply_ui, "payment_lookup", lookup)
    monkeypatch.setattr("app.rendered_assist.run_local_assist", assist)
    monkeypatch.setattr(apply_ui, "_require_login", lambda: None)
    monkeypatch.setattr(apply_ui, "_slot", lambda: 1)

    app = Flask(__name__)
    app.secret_key = "edge-checkout"
    install_request_guard(app)

    from app.testing_access import bind_test_session

    @app.before_request
    def _local_user():
        if not isinstance(session.get("auth_token"), str):
            bind_test_session(session, 1)
        hosts.append(request.host.split(":")[0])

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

    @app.route("/synthetic", methods=["GET", "POST"])
    def synthetic_form():
        if request.method == "POST":
            posts.append(request.path)
        return """
        <!DOCTYPE html><html><body>
        <label>Applicant Name <input name="name"></label>
        <label>OTP <input name="otp"></label>
        <label>CAPTCHA <input name="captcha"></label>
        <button type="submit">Submit</button>
        </body></html>
        """

    apply_ui.register_apply_routes(app)
    server = make_server("127.0.0.1", 0, app, threaded=True)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{server.server_port}"
    vacancy.create_vacancy(
        title="Local Synthetic",
        organization="Local",
        official_link=base + "/synthetic",
    )
    playwright = sync_playwright().start()
    browser = playwright.chromium.launch(
        headless=False,
        executable_path=Browser._EDGE_EXECUTABLE,
    )
    page = browser.new_page()
    page.set_default_timeout(15000)
    try:
        page.goto(base + "/apply/1/pay")
        page.click("#formbharat-choose-method")
        page.wait_for_selector("#formbharat-create-order")
        page.click("#formbharat-create-order")
        page.wait_for_selector("#formbharat-local-cancel")
        _assert_local_only(page)
        page.click("#formbharat-local-cancel")
        page.wait_for_selector("text=Payment was cancelled")
        page.click("#formbharat-start-fill")
        page.wait_for_selector("text=verified payment")
        assert starts == []

        page.goto(base + "/apply/1/pay")
        page.click("#formbharat-create-order")
        page.wait_for_selector("#formbharat-local-fail")
        page.click("#formbharat-local-fail")
        page.wait_for_selector("text=Payment failed")
        assert starts == []

        page.click("#formbharat-create-order")
        page.wait_for_selector("#formbharat-local-success")
        page.click("#formbharat-local-success")
        page.wait_for_selector("text=Payment successful")
        application_id = page.locator("input[name=application_id]").input_value()
        page.click("#formbharat-start-fill")
        page.wait_for_selector("text=सरकारी साइट पर लिखा")
        page.goto(base + "/apply/1/pay")
        page.click("#formbharat-start-fill")
        # Same started application may reopen; do not create a second fee start.
        page.wait_for_selector("text=सरकारी साइट पर लिखा")

        page.goto(base + "/synthetic")
        assert page.locator("input[name=otp]").count() == 1
        assert page.locator("input[name=captcha]").count() == 1
        assert page.locator("text=Submit").count() == 1
        assert posts == []
        assert starts == [application_id, application_id]
        assert orders == [2000, 2000, 2000]
        assert set(hosts) == {"127.0.0.1"}
        stored = fill_fee.get_application(int(application_id))
        assert stored["status"] == "started"
    finally:
        browser.close()
        playwright.stop()
        server.shutdown()


def _assert_local_only(page):
    html = page.content()
    assert SECRET not in html
    assert "checkout.razorpay.com" not in html
    assert "api.razorpay.com" not in html
