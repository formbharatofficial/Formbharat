"""Handoff must keep pumping Playwright, and resume itself after OTP.

The browser thread used to block on an empty queue. Route handlers never
ran, so a human Generate OTP request sat pending. These tests use the real
BrowserCaller and the real network guard. They do not open a government site.
"""

import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from app.browser import BrowserSession, browser_calls


_OTP_PAGE = """<!doctype html><html><body>
<p id="status">otp-step</p>
<label>Captcha <input id="cap" name="captcha"></label>
<input id="otp" name="otp" autocomplete="one-time-code">
<button type="button" id="gen">Generate OTP</button>
<label>Name <input id="fname" name="fname"></label>
<script>
  window.__genClicks = 0;
  document.getElementById("gen").addEventListener("click", () => { window.__genClicks += 1; });
  window.__fbLeaveOtp = () => {
    for (const id of ["otp", "cap", "gen"]) {
      const node = document.getElementById(id);
      if (node) node.remove();
    }
    document.getElementById("status").textContent = "application";
  };
</script>
</body></html>"""


class _QuietHandler(BaseHTTPRequestHandler):
    page = _OTP_PAGE.encode("utf-8")

    def do_GET(self):
        self.server.hits.append((self.command, self.path.split("?", 1)[0]))
        body = self.page if self.path.split("?", 1)[0] in {"/", "/form"} else b"ok"
        self._reply(body)

    def do_POST(self):
        self.server.hits.append((self.command, self.path.split("?", 1)[0]))
        self._reply(b"ok")

    def _reply(self, body):
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, fmt, *args):
        return


def _serve():
    server = ThreadingHTTPServer(("127.0.0.1", 0), _QuietHandler)
    server.hits = []
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server


def _open_paused(url, profile=None):
    def start():
        browser = BrowserSession()
        browser.open(url)
        if isinstance(profile, dict):
            browser._resume_profile = profile
        browser._show_handoff(browser._page, "user_handoff_protected_page")
        browser._page.evaluate(
            """() => {
              setTimeout(() => fetch("/ping"), 200);
              setTimeout(() => fetch("/payment/pay", {method: "POST", body: "x"}), 200);
            }"""
        )
        return browser

    return browser_calls.call(start)


def _snapshot(browser):
    def read():
        page = browser._page
        otp = page.locator("#otp")
        fname = page.locator("#fname")
        return {
            "handoff": bool(browser._handoff_required),
            "fires": int(getattr(browser, "_auto_resume_fires", 0) or 0),
            "otp": otp.input_value() if otp.count() else None,
            "fname": fname.input_value() if fname.count() else None,
            "clicks": int(page.evaluate("() => window.__genClicks || 0")),
            "status": page.locator("#status").inner_text(),
        }

    return browser_calls.call(read)


def _decisions(path):
    if not path.exists():
        return []
    rows = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.strip():
            rows.append(json.loads(line).get("auto_resume_decision"))
    return rows


def test_idle_request_goes_through_and_payment_stays_blocked(tmp_path, monkeypatch):
    monkeypatch.setenv("FORMBHARAT_DIAGNOSTICS_DIR", str(tmp_path))
    server = _serve()
    port = server.server_address[1]
    browser = _open_paused(f"http://127.0.0.1:{port}/form")
    try:
        time.sleep(2.0)
        paths = [path for _method, path in server.hits]
        assert "/ping" in paths
        assert "/payment/pay" not in paths
        state = _snapshot(browser)
        assert state["fires"] == 0
        assert state["otp"] == ""
        assert state["clicks"] == 0
    finally:
        browser_calls.call(browser.close)
        server.shutdown()


def test_no_auto_action_while_otp_step_is_still_up(tmp_path, monkeypatch):
    monkeypatch.setenv("FORMBHARAT_DIAGNOSTICS_DIR", str(tmp_path))
    server = _serve()
    port = server.server_address[1]
    browser = _open_paused(
        f"http://127.0.0.1:{port}/form",
        profile={"name": "Shiv Kumar Singh"},
    )
    try:
        time.sleep(2.2)
        state = _snapshot(browser)
        assert state["handoff"] is True
        assert state["fires"] == 0
        assert state["otp"] == ""
        assert state["fname"] == ""
        assert state["clicks"] == 0
        assert state["status"] == "otp-step"
        assert "resume" not in _decisions(tmp_path / "auto_resume.jsonl")
        assert "still_protected" in _decisions(tmp_path / "auto_resume.jsonl")
    finally:
        browser_calls.call(browser.close)
        server.shutdown()


def test_auto_resume_fires_once_after_otp_step_is_left(tmp_path, monkeypatch):
    monkeypatch.setenv("FORMBHARAT_DIAGNOSTICS_DIR", str(tmp_path))
    server = _serve()
    port = server.server_address[1]
    browser = _open_paused(
        f"http://127.0.0.1:{port}/form",
        profile={"name": "Shiv Kumar Singh", "father_name": "Ram Singh"},
    )
    try:
        time.sleep(1.2)
        before = _snapshot(browser)
        assert before["fires"] == 0
        assert before["handoff"] is True

        def leave():
            browser._page.evaluate("() => window.__fbLeaveOtp()")
            browser._auto_watch_at = 0.0

        browser_calls.call(leave)
        # The idle pump runs only while the browser thread's queue is empty.
        time.sleep(0.4)
        state = _snapshot(browser)
        assert state["fires"] == 1
        assert state["handoff"] is False
        assert state["clicks"] == 0
        assert state["otp"] is None
        assert state["fname"] == "Shiv"
        assert state["status"] == "application"
        time.sleep(1.5)
        again = _snapshot(browser)
        assert again["fires"] == 1
        assert again["fname"] == "Shiv"
        decisions = _decisions(tmp_path / "auto_resume.jsonl")
        assert decisions.count("resume") == 1
        assert "still_protected" in decisions
    finally:
        browser_calls.call(browser.close)
        server.shutdown()


def test_status_page_prefers_the_live_browser_url():
    from app.apply_ui import _shown_page_url

    shown = _shown_page_url(
        {"live_url": "https://sarathi.parivahan.gov.in/sarathiservice/newLL_execute.do"},
        "https://sarathi.parivahan.gov.in/sarathiservice/stateSelection.do",
    )
    assert shown.endswith("/newLL_execute.do")
    assert _shown_page_url({}, "https://sarathi.parivahan.gov.in/sarathiservice/stateSelection.do").endswith(
        "stateSelection.do"
    )
