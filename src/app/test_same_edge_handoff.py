import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from app.browser import BrowserSession
from app.rendered_assist import run_local_assist


def _serve(pages):
    requests = []

    class Handler(BaseHTTPRequestHandler):
        def _reply(self):
            body = pages.get(self.path.split("?")[0], b"ok")
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            requests.append(("GET", self.path))
            self._reply()

        def do_POST(self):
            length = int(self.headers.get("Content-Length") or 0)
            if length:
                self.rfile.read(length)
            requests.append(("POST", self.path))
            self._reply()

        def log_message(self, *_args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()

    def stop():
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)

    return f"http://127.0.0.1:{server.server_port}", requests, stop


def _pause_on(browser, body):
    base, requests, stop = _serve({"/": body.encode("utf-8")})
    calls = []
    browser.open(base + "/")
    browser._page.evaluate("() => { window.__fbMark = 'same-window' }")
    browser.apply_ai_guide(decide=lambda *_: calls.append(True) or {"action": "stop"})
    return base, requests, stop, calls


def test_otp_page_pauses_in_the_same_edge_window():
    browser = BrowserSession()
    try:
        _base, _requests, stop, calls = _pause_on(
            browser,
            "<p>Enter the OTP</p><input aria-label='OTP'><label for='town'>Town</label><input id='town'>",
        )
        assert calls == []
        assert browser._actor == "human"
        assert browser._handoff_required is True
        assert browser._page.evaluate("() => window.__fbMark") == "same-window"
        assert browser._browser.is_connected()
        assert "Resume" in browser._page.locator("#formbharat-safety-handoff").inner_text()
        assert browser._page.locator("#town").input_value() == ""
    finally:
        browser.close()
        stop()


def test_captcha_page_pauses_before_any_action():
    browser = BrowserSession()
    try:
        _base, _requests, stop, calls = _pause_on(
            browser,
            "<p>Type the captcha</p><input aria-label='Captcha'>",
        )
        assert calls == []
        assert browser._actor == "human"
        assert browser._page.locator("#formbharat-resume").count() == 1
    finally:
        browser.close()
        stop()


def test_human_click_does_not_let_ai_post_or_type():
    base, requests, stop = _serve({
        "/": b"<form method='post' action='/step'><p>Choose a service</p><label for='town'>Town</label><input id='town'><input type='submit' value='Next'></form>",
        "/step": b"<p>Step 2</p>",
    })
    browser = BrowserSession()
    try:
        browser.open(base + "/")
        browser._show_handoff(browser._page, "user_handoff_protected_page")
        # AI fill/click stay denied while paused.
        browser.apply_filled([{"field": "town", "value": "Fatehpur"}])
        assert browser._click_named(browser._page, "Next") is False
        assert browser._page.locator("#town").input_value() == ""
        # Scripted fetch must not post through the network guard.
        browser._page.evaluate("fetch('/step', {method:'POST', body:'script'}).catch(()=>{})")
        browser._page.wait_for_timeout(250)
        assert ("POST", "/step") not in requests
        # Yellow-bar handoff lets the person use ordinary Next (not payment/final).
        # requestSubmit during handoff is allowed for non-payment intermediate forms.
        did_submit = browser._page.evaluate(
            "() => { const form = document.querySelector('form');"
            " try { form.requestSubmit(); return true; } catch (e) { return false; } }"
        )
        browser._page.wait_for_timeout(300)
        assert browser._actor == "human"
        assert did_submit is True
        assert ("POST", "/step") in requests
    finally:
        browser.close()
        stop()


def test_resume_rereads_the_page_and_drops_stale_plans():
    browser = BrowserSession()
    try:
        _base, _requests, stop, _calls = _pause_on(
            browser,
            "<p>Choose a service</p><label for='town'>Town</label><input id='town'>",
        )
        browser._network_permit = {"post_remaining": 1, "post_path": "/apply"}
        browser._planned_url = "http://stale.example/old"
        browser._show_handoff(browser._page, "user_handoff_protected_page")
        assert browser._network_permit is None
        assert browser._planned_url is None
        seen = []
        original = browser._page_evidence

        def counted(page):
            seen.append(True)
            return original(page)

        browser._page_evidence = counted
        assert browser.resume()["reason"] == "resume_not_confirmed"
        browser._page.locator("#formbharat-resume").click()
        status = browser.resume()
        assert status["resumed"] is True
        assert seen
        assert browser._actor == "ai"
        assert browser._network_permit is None
        assert browser._planned_url is None
        browser.apply_filled([{"field": "town", "value": "Fatehpur"}])
        assert browser._page.locator("#town").input_value() == "Fatehpur"
    finally:
        browser.close()
        stop()


def test_resume_pauses_again_while_otp_remains_and_ambiguous_pages_stop():
    browser = BrowserSession()
    try:
        _base, _requests, stop, _calls = _pause_on(
            browser,
            "<p>Enter the OTP</p><input aria-label='OTP'>",
        )
        browser._page.locator("#formbharat-resume").click()
        status = browser.resume()
        assert status["resumed"] is False
        assert browser._actor == "human"
        browser._page_evidence = lambda _page: {"read": False}
        browser._page.locator("#formbharat-resume").click()
        ambiguous = browser.resume()
        assert ambiguous["resumed"] is False
        assert ambiguous["reason"] == "user_handoff_ambiguous_progression"
        assert browser._actor == "human"
    finally:
        browser.close()
        stop()


def test_resume_after_the_protected_step_still_blocks_final_submit_and_ai_posts():
    base, requests, stop = _serve({
        "/": (
            "<p id='challenge'>Enter the OTP</p><input id='otp' aria-label='OTP'>"
            "<label for='town'>Town</label><input id='town'>"
            "<form method='post' action='/finalsubmit'>"
            "<input type='submit' value='Submit'></form>"
        ).encode("utf-8"),
        "/finalsubmit": b"<p>Applied</p>",
    })
    browser = BrowserSession()
    try:
        browser.open(base + "/")
        browser.apply_ai_guide(decide=lambda *_: {"action": "stop"})
        assert browser._actor == "human"
        browser._page.evaluate("() => { document.getElementById('challenge').remove(); document.getElementById('otp').remove(); }")
        browser._page.locator("#formbharat-resume").click()
        assert browser.resume()["resumed"] is True
        browser.apply_filled([{"field": "town", "value": "Fatehpur"}, {"field": "otp", "value": "123456"}])
        assert browser._page.locator("#town").input_value() == "Fatehpur"
        assert browser._click_named(browser._page, "Submit") is False
        try:
            browser._page.locator("input[type=submit]").click(timeout=1500)
        except Exception:
            pass
        browser._page.wait_for_timeout(300)
        assert ("POST", "/finalsubmit") not in requests
        browser._page.evaluate("fetch('/finalsubmit', {method:'POST', body:'ai'}).catch(()=>{})")
        browser._page.wait_for_timeout(250)
        assert ("POST", "/finalsubmit") not in requests
    finally:
        browser.close()
        stop()


def test_human_can_post_only_the_same_page_challenge():
    base, requests, stop = _serve({
        "/": (
            "<label for='town'>Town</label><input id='town'>"
            "<form method='post' action='/verify-otp'>"
            "<p>Enter the OTP</p><input id='otp' name='otp' aria-label='OTP'>"
            "<button type='submit'>Check code</button></form>"
            "<form method='post' action='/finalsubmit'>"
            "<button type='submit' id='final'>Submit application</button></form>"
        ).encode("utf-8"),
        "/verify-otp": b"<p>Code accepted</p><label for='town'>Town</label><input id='town'>",
        "/finalsubmit": b"<p>Submitted</p>",
    })
    browser = BrowserSession()
    try:
        browser.open(base + "/")
        browser.apply_filled([{"field": "town", "value": "Fatehpur"}])
        assert browser._page.locator("#town").input_value() == "Fatehpur"
        browser._page.evaluate("fetch('/verify-otp', {method:'POST', body:'early'}).catch(()=>{})")
        browser._page.wait_for_timeout(200)
        assert ("POST", "/verify-otp") not in requests
        browser.apply_ai_guide(decide=lambda *_: {"action": "stop"})
        assert browser._actor == "human"
        assert browser._page.locator("#town").input_value() == "Fatehpur"
        browser._page.locator("#otp").fill("246810")
        browser._page.locator("button", has_text="Check code").click()
        browser._page.wait_for_timeout(400)
        assert ("POST", "/verify-otp") in requests
        assert ("POST", "/finalsubmit") not in requests
        browser._page.evaluate("fetch('/payment/pay', {method:'POST', body:'no'}).catch(()=>{})")
        browser._page.evaluate("fetch('/sink', {method:'POST', body:'no'}).catch(()=>{})")
        browser._page.wait_for_timeout(250)
        assert ("POST", "/payment/pay") not in requests
        assert ("POST", "/sink") not in requests
        assert browser._actor == "human"
    finally:
        browser.close()
        stop()


def test_resume_when_clear_allows_fill_on_clear_page_but_not_empty_captcha():
    browser = BrowserSession()
    try:
        _base, _requests, stop, _calls = _pause_on(
            browser,
            "<p>Enter the OTP</p><input id='otp' aria-label='OTP'>"
            "<label for='town'>Town</label><input id='town'>",
        )
        assert browser._handoff_required is True
        assert browser.resume_when_clear() is False
        assert browser._handoff_required is True
        assert browser._actor == "human"

        browser._page.evaluate(
            "() => { document.getElementById('otp').remove(); "
            "const note = document.querySelector('p'); if (note) note.textContent = 'OTP done. Enter town.'; }"
        )
        assert browser.resume_when_clear() is True
        assert browser._handoff_required is False
        assert browser._actor == "ai"
        browser.apply_filled([{"field": "town", "value": "Fatehpur"}])
        assert browser._page.locator("#town").input_value() == "Fatehpur"

        browser._show_handoff(browser._page, "user_handoff_protected_page")
        browser._page.evaluate(
            "() => { const input = document.createElement('input'); "
            "input.id = 'captcha'; input.setAttribute('aria-label', 'Captcha'); "
            "document.body.appendChild(input); }"
        )
        assert browser.resume_when_clear() is False
        assert browser._handoff_required is True
        browser.apply_filled([{"field": "town", "value": "Kanpur"}])
        assert browser._page.locator("#town").input_value() == "Fatehpur"
    finally:
        browser.close()
        stop()


def test_apply_ai_guide_resumes_when_challenge_clears_then_fills():
    browser = BrowserSession()
    try:
        _base, _requests, stop, _calls = _pause_on(
            browser,
            "<p id='challenge'>Enter the OTP</p><input id='otp' aria-label='OTP'>"
            "<label for='town'>Town</label><input id='town'>",
        )
        assert browser._handoff_required is True
        browser._page.evaluate(
            "() => { document.getElementById('challenge').remove(); "
            "document.getElementById('otp').remove(); }"
        )
        browser.apply_ai_guide(decide=lambda *_: {"action": "stop"})
        assert browser._handoff_required is False
        assert browser._actor == "ai"
        browser.apply_filled([{"field": "town", "value": "Fatehpur"}])
        assert browser._page.locator("#town").input_value() == "Fatehpur"
    finally:
        browser.close()
        stop()


def test_resume_api_refuses_a_missing_session(monkeypatch, tmp_path):
    from app.fill_fee import FillFeeError, claim_agent_start
    from app.test_payment_support import grant_paid, signed_in

    try:
        run_local_assist({"action": "resume", "profile_id": 1}, {}, lambda: None)
    except FillFeeError as error:
        assert "verified payment" in str(error).lower() or "login" in str(error).lower()
    else:
        raise AssertionError("resume without payment must be refused")
    from app import profile
    database = tmp_path / "resume.db"
    monkeypatch.setattr(profile, "DB_PATH", database)
    with signed_in(1):
        application_id = grant_paid(monkeypatch, database)
        claim_agent_start(application_id, 1, vacancy_id=1)
        try:
            run_local_assist(
                {
                    "action": "resume",
                    "profile_id": 1,
                    "application_id": application_id,
                    "vacancy_id": 1,
                },
                {},
                lambda: None,
            )
        except ValueError as error:
            assert "resum" in str(error).lower()
        else:
            raise AssertionError("resume without an open page must be refused")

