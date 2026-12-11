"""A failed Edge navigation must close the window and leave the real error on disk."""

import hashlib
import hmac
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from flask import Flask

from app.runtime_config import REPO_ROOT
from app.safety_controller import browser_error_log_path
from app.testing_access import bind_test_session


def test_refused_goto_closes_the_window_and_writes_the_log():
    import socket

    from app.browser import BrowserSession

    probe = socket.socket()
    probe.bind(("127.0.0.1", 0))
    port = probe.getsockname()[1]
    probe.close()
    browser = BrowserSession()
    target = f"http://127.0.0.1:{port}/stateSelection.do"
    try:
        browser.open(target)
    except Exception as error:
        assert "playwright" in type(error).__module__
        assert browser._browser_alive() is False
    else:
        browser.close()
        raise AssertionError("goto to a closed port should fail and close Edge")
    text = browser_error_log_path().read_text(encoding="utf-8")
    assert "stage=goto" in text
    assert f"127.0.0.1:{port}/stateSelection.do" in text
    assert "error=" in text
    assert str(REPO_ROOT / "diagnostics" / "browser_errors.log") == str(browser_error_log_path())


def test_again_reopen_stays_open_on_the_form_url():
    """फिर से भरो with no saved Edge session must navigate and leave the window up."""
    from app.browser import BrowserSession

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            body = b"<html><body><h1>stateSelection</h1></body></html>"
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, format, *args):
            return

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    url = f"http://127.0.0.1:{server.server_address[1]}/stateSelection.do"
    browser = None
    try:
        browser = BrowserSession()
        browser.open(url)
        assert browser._browser_alive() is True
        assert browser._page.url.endswith("/stateSelection.do")
        assert "stateSelection" in (browser._page.content() or "")
    finally:
        if browser is not None:
            browser.close()
        server.shutdown()


def test_playwright_failure_is_shown_on_the_form_page(monkeypatch, tmp_path):
    from app import apply_ui, fill_fee, profile, vacancy
    from app.request_guard import install_request_guard
    from playwright.sync_api import Error as PlaywrightError

    database = tmp_path / "shown.db"
    monkeypatch.setattr(vacancy, "DB_PATH", database)
    monkeypatch.setattr(profile, "DB_PATH", database)
    monkeypatch.setattr(fill_fee, "_db_path", lambda: database)
    monkeypatch.setenv("FORMBHARAT_RAZORPAY_KEY_SECRET", "super-secret")
    vacancy.init_vacancy_db()
    fill_fee.init_fill_fee_db()

    def explode(payload, sessions, factory):
        raise PlaywrightError("net::ERR_BLOCKED_BY_CLIENT at http://127.0.0.1/stateSelection.do")

    monkeypatch.setattr(apply_ui, "_require_login", lambda: None)
    monkeypatch.setattr(apply_ui, "_slot", lambda: 1)
    monkeypatch.setattr(apply_ui, "get_profile", lambda slot: {"name": "Shiv"})
    monkeypatch.setattr(apply_ui, "_documents", lambda slot: [])
    monkeypatch.setattr(apply_ui, "_verification_block", lambda slot: None)
    monkeypatch.setattr("app.rendered_assist.run_local_assist", explode)
    app = Flask(__name__)
    app.secret_key = "shown-error"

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
        stored["learner_choices"] = {
            "learner": {
                "state": "Uttar Pradesh",
                "district": "Fatehpur",
                "vehicle": "mcwg",
                "auth": "sarathi",
            }
        }
    with app.test_request_context("/"):
        from flask import session

        bind_test_session(session, 1)
        fee = fill_fee.create_fee(None, 1, "upi", form_key="licence")
        fill_fee.remember_provider_order(fee["id"], "order_shown")
        fill_fee.confirm_razorpay_payment(
            "order_shown",
            "pay_shown",
            hmac.new(
                b"super-secret",
                b"order_shown|pay_shown",
                hashlib.sha256,
            ).hexdigest(),
            lookup=lambda _payment: {
                "id": "pay_shown",
                "order_id": "order_shown",
                "amount": fill_fee.FEE_PAISE,
                "currency": "INR",
                "status": "captured",
            },
        )
        assert fill_fee.get_application(fee["application_id"])["status"] == "authorized"
        fill_fee.claim_agent_start(fee["application_id"], 1, form_key="licence")
        assert fill_fee.get_application(fee["application_id"])["status"] == "started"
    token = client.get("/api/csrf").get_json()["token"]
    response = client.post(
        "/other-fill/licence/fill",
        data={
            "csrf_token": token,
            "application_id": str(fee["application_id"]),
            "service": "learner",
            "again": "yes",
        },
    )
    page = response.get_data(as_text=True)
    assert response.status_code == 400
    assert "ERR_BLOCKED_BY_CLIENT" in page
    assert "diagnostics/browser_errors.log" in page
    assert "net::ERR_BLOCKED_BY_CLIENT" in browser_error_log_path().read_text(encoding="utf-8")
