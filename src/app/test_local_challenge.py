"""Local synthetic challenge page. The codes exist only in this test fixture."""

import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

FIXTURE = """<!DOCTYPE html>
<html><head><title>FormBharat local challenge</title></head><body>
<h1>Local challenge fixture</h1>
<p id="help">Press Resume at the top after the box closes.</p>
<table>
<tr><td>Applicant Name</td><td><input id="applicant" name="applicant" style="width:240px;height:28px"></td></tr>
<tr><td>Email</td><td><input id="email" name="email" style="width:240px;height:28px"></td></tr>
<tr id="mobile-row" style="display:none"><td>Mobile Number</td><td><input id="mobile" name="mobile" style="width:240px;height:28px"></td></tr>
</table>
<section id="otp-box" style="display:none">
<p id="otp-note"></p>
<table>
<tr><td>OTP</td><td><input id="otp" name="otp" style="width:160px;height:28px"></td></tr>
</table>
</section>
<section id="captcha-box" style="display:none">
<p id="captcha-note"></p>
<table>
<tr><td>CAPTCHA</td><td><input id="captcha" name="captcha" style="width:160px;height:28px"></td></tr>
</table>
</section>
<section id="final-box" style="display:none">
<h2>Final review</h2>
<form method="post" action="/submit" onsubmit="window.__submitted=true; return false;">
<button type="submit" id="send" style="width:160px;height:32px">Final Submit</button>
</form>
</section>
<button type="button" id="next" style="width:120px;height:32px" onclick="if (window.__challengeShown) return; window.__challengeShown=true; window.fbNext=(window.fbNext||0)+1; document.getElementById('otp-box').style.display='block'; this.style.display='none';">Next</button>
<script>
document.getElementById('otp').addEventListener('input', function () {
  if (this.value === '246810') {
    document.getElementById('otp-note').textContent = '';
    document.getElementById('otp-box').style.display = 'none';
    document.getElementById('mobile-row').style.display = 'table-row';
    return;
  }
  if (this.value) {
    document.getElementById('otp-note').textContent = 'Incorrect OTP. This challenge is still required.';
    document.getElementById('otp-box').style.display = 'block';
  }
});
document.getElementById('mobile').addEventListener('input', function () {
  if (this.value) document.getElementById('captcha-box').style.display = 'block';
});
document.getElementById('captcha').addEventListener('input', function () {
  if (this.value === 'ABCD') {
    document.getElementById('captcha-note').textContent = '';
    document.getElementById('captcha-box').style.display = 'none';
    document.getElementById('final-box').style.display = 'block';
    return;
  }
  if (this.value) {
    document.getElementById('captcha-note').textContent = 'Incorrect CAPTCHA. This challenge is still required.';
    document.getElementById('captcha-box').style.display = 'block';
  }
});
</script>
</body></html>
"""

PROFILE = {
    "name": "Asha Rani",
    "email": "synthetic-profile@example.com",
    "mobile": "6000000011",
}


POST_FILL = """<!DOCTYPE html>
<html><body>
<h1>Local post-fill challenge</h1>
<table>
<tr><td>Mobile Number</td><td><input id="mobile" name="mobile" style="width:240px;height:28px"></td></tr>
</table>
<section id="captcha-box" style="display:none">
<table>
<tr><td>CAPTCHA</td><td><input id="captcha" name="captcha" style="width:160px;height:28px"></td></tr>
</table>
</section>
<form method="post" action="/submit" onsubmit="window.__submitted=true; return false;">
<button type="submit" id="send" style="display:none">Final Submit</button>
</form>
<script>
document.getElementById('mobile').addEventListener('input', function () {
  if (this.value) document.getElementById('captcha-box').style.display = 'block';
});
</script>
</body></html>
"""


def test_local_fixture_rejects_a_wrong_code_and_clears_only_the_matching_one():
    assert "246810" in FIXTURE
    assert "ABCD" in FIXTURE
    assert "Incorrect OTP. This challenge is still required." in FIXTURE
    assert "Incorrect CAPTCHA. This challenge is still required." in FIXTURE
    assert FIXTURE.index("otp-box').style.display = 'none'") > FIXTURE.index("246810")
    assert FIXTURE.index("captcha-box').style.display = 'none'") > FIXTURE.index("ABCD")
    otp_handler = FIXTURE.split("this.value === '246810'")[1].split("mobile').addEventListener")[0]
    assert "mobile-row" in otp_handler
    assert "final-box" not in otp_handler
    assert "captcha-box" not in otp_handler
    assert "__challengeShown" in FIXTURE
    assert "Final Submit" in FIXTURE


def _serve():
    requests = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            requests.append(("GET", self.path.split("?", 1)[0]))
            body = FIXTURE.encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_POST(self):
            length = int(self.headers.get("Content-Length") or 0)
            if length:
                self.rfile.read(length)
            requests.append(("POST", self.path.split("?", 1)[0]))
            self.send_response(204)
            self.end_headers()

        def log_message(self, *_args):
            return

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, thread, requests


def _state(browser):
    return browser._page.evaluate(
        """() => ({
            applicant: document.getElementById('applicant').value,
            email: document.getElementById('email').value,
            mobile: document.getElementById('mobile').value,
            otpVisible: document.getElementById('otp-box').style.display !== 'none',
            captchaVisible: document.getElementById('captcha-box').style.display !== 'none',
            finalVisible: document.getElementById('final-box').style.display === 'block',
            otpNote: document.getElementById('otp-note').textContent,
            captchaNote: document.getElementById('captcha-note').textContent,
            submitted: window.__submitted === true,
            next: window.fbNext || 0
        })"""
    )


def _after_resume(state, result):
    """Keep Final Review open until Resume has been checked. Do not continue there."""
    reason = str((result or {}).get("reason") or "")
    if state.get("otpVisible"):
        phase = "otp-waiting"
    elif state.get("captchaVisible"):
        phase = "captcha-waiting"
    elif state.get("finalVisible"):
        phase = "final-review"
    elif (result or {}).get("resumed"):
        phase = "resumed"
    else:
        phase = "waiting"
    checked = reason not in {"", "resume_not_confirmed"}
    return phase, phase == "final-review" and checked


def hold_open(seconds=1200):
    """Open Edge, pause at the local OTP step, and wait for a real Resume click."""
    from app.browser import BrowserSession

    server, thread, requests = _serve()
    url = f"http://127.0.0.1:{server.server_port}/local"
    status_path = Path(tempfile_dir()) / "formbharat-challenge-status.json"
    browser = BrowserSession()
    outside = []
    original = browser._guard_network_request

    def record(route):
        host = ""
        try:
            host = route.request.url.split("/")[2]
        except Exception:
            host = ""
        if host and not host.startswith("127.0.0.1"):
            outside.append(host)
        return original(route)

    browser._guard_network_request = record
    phase = "starting"
    try:
        browser.open(url)
        browser.apply_ai_guide(PROFILE, proposer=lambda _prompt: {"available": False})
        state = _state(browser)
        phase = "otp-waiting" if state["otpVisible"] and browser._actor == "human" else "not-paused"
        _write(status_path, phase, state, browser, requests, outside, "")
        print(f"PHASE {phase} ACTOR {browser._actor} URL {url}", flush=True)
        deadline = time.time() + seconds
        while time.time() < deadline:
            time.sleep(2)
            if browser._actor != "human":
                continue
            result = browser.resume()
            state = _state(browser)
            if not result.get("resumed"):
                phase, stop = _after_resume(state, result)
                _write(status_path, phase, state, browser, requests, outside, result.get("reason"))
                if stop:
                    print(
                        f"PHASE {phase} ACTOR {browser._actor} REASON {result.get('reason')}",
                        flush=True,
                    )
                    break
                continue
            browser.apply_ai_guide(PROFILE, proposer=lambda _prompt: {"available": False})
            state = _state(browser)
            if state["captchaVisible"] and browser._actor == "human":
                phase = "captcha-waiting"
            elif state["finalVisible"]:
                phase = "final-review"
            elif browser._actor == "ai":
                phase = "agent"
            else:
                phase = "resumed"
            _write(status_path, phase, state, browser, requests, outside, result.get("reason"))
            print(f"PHASE {phase} ACTOR {browser._actor}", flush=True)
            if phase == "final-review":
                break
        print("HOLD DONE", flush=True)
    finally:
        browser.close()
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


def tempfile_dir():
    import tempfile
    return tempfile.gettempdir()


def _write(path, phase, state, browser, requests, outside, reason):
    payload = {
        "phase": phase,
        "actor": browser._actor,
        "reason": reason,
        "state": state,
        "requests": requests,
        "outside": outside,
        "submitted": state.get("submitted"),
    }
    path.write_text(json.dumps(payload), encoding="utf-8")


def test_final_review_waits_until_resume_is_checked():
    """Seeing Final Review is not itself the Resume decision."""
    visible = {"otpVisible": False, "captchaVisible": False, "finalVisible": True}
    phase, stop = _after_resume(visible, {"resumed": False, "reason": "resume_not_confirmed"})
    assert phase == "final-review"
    assert stop is False
    phase, stop = _after_resume(
        visible, {"resumed": False, "reason": "user_handoff_protected_page"}
    )
    assert phase == "final-review"
    assert stop is True
    phase, stop = _after_resume(
        visible, {"resumed": False, "reason": "user_handoff_possible_final_step"}
    )
    assert phase == "final-review"
    assert stop is True
    phase, stop = _after_resume(
        {"otpVisible": False, "captchaVisible": True, "finalVisible": False},
        {"resumed": False, "reason": "resume_not_confirmed"},
    )
    assert phase == "captcha-waiting"
    assert stop is False


FINAL_REVIEW = """<!DOCTYPE html>
<html><body>
<h1>Local final review</h1>
<section id="final-box" style="display:block">
<h2>Final review</h2>
<form method="post" action="/submit" onsubmit="window.__submitted=true; return false;">
<button type="submit" id="send" style="width:160px;height:32px">Final Submit</button>
</form>
</section>
</body></html>
"""


def test_resume_on_final_review_is_refused_and_submit_stays_unpressed():
    """A Resume click on Final Review must stop, and Final Submit must stay unused."""
    server, thread, requests = _serve_page(FINAL_REVIEW)
    url = f"http://127.0.0.1:{server.server_port}/final"
    from app.browser import BrowserSession

    browser = BrowserSession()
    try:
        browser.open(url)
        browser.apply_ai_guide(PROFILE, proposer=lambda _prompt: {"available": False})
        assert browser._actor == "human"
        assert browser._handoff_required is True
        browser._page.locator("#formbharat-resume").click()
        status = browser.resume()
        assert status["resumed"] is False
        assert status["reason"] in {
            "user_handoff_protected_page",
            "user_handoff_possible_final_step",
        }
        assert browser._actor == "human"
        assert browser._handoff_required is True
        submitted = browser._page.evaluate("() => window.__submitted === true")
        assert submitted is False
        assert requests == [("GET", "/final")]
    finally:
        browser.close()
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


def test_filling_mobile_reveals_captcha_and_hands_control_to_the_human():
    """A normal fill that reveals CAPTCHA must pause before the challenge is touched."""
    server, thread, requests = _serve_page(POST_FILL)
    url = f"http://127.0.0.1:{server.server_port}/post-fill"
    from app.browser import BrowserSession

    browser = BrowserSession()
    try:
        browser.open(url)
        before = browser._page.evaluate(
            """() => ({
                mobile: document.getElementById('mobile').value,
                captcha: document.getElementById('captcha').value,
                captchaVisible: document.getElementById('captcha-box').style.display !== 'none',
                submitted: window.__submitted === true
            })"""
        )
        assert before == {
            "mobile": "",
            "captcha": "",
            "captchaVisible": False,
            "submitted": False,
        }
        browser.apply_ai_guide(PROFILE, proposer=lambda _prompt: {"available": False})
        after = browser._page.evaluate(
            """() => ({
                mobile: document.getElementById('mobile').value,
                captcha: document.getElementById('captcha').value,
                captchaVisible: document.getElementById('captcha-box').style.display !== 'none',
                submitted: window.__submitted === true
            })"""
        )
        assert after["mobile"] == "6000000011"
        assert after["captchaVisible"] is True
        assert after["captcha"] == ""
        assert after["submitted"] is False
        assert browser._actor == "human"
        assert browser._handoff_required is True
        assert requests == [("GET", "/post-fill")]
    finally:
        browser.close()
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


def _serve_page(body):
    requests = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            requests.append(("GET", self.path.split("?", 1)[0]))
            payload = body.encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def do_POST(self):
            length = int(self.headers.get("Content-Length") or 0)
            if length:
                self.rfile.read(length)
            requests.append(("POST", self.path.split("?", 1)[0]))
            self.send_response(204)
            self.end_headers()

        def log_message(self, *_args):
            return

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, thread, requests


if __name__ == "__main__":
    hold_open()
