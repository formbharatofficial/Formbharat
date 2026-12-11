"""OTP request diagnostics record names only, and the webdriver flag stays off."""

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from app import browser as browser_module
from app.browser import (
    Browser,
    BrowserSession,
    _cookie_names,
    _post_parameter_names,
    browser_calls,
    classify_otp_response,
    hide_webdriver_enabled,
)


def test_parameter_names_and_response_class_drop_values():
    names, empty = _post_parameter_names(
        "mobileNumber=9000000001&captcha=&checkBox=0",
        "application/x-www-form-urlencoded",
    )
    assert names == ["mobileNumber", "captcha", "checkBox"]
    assert empty == ["captcha"]
    assert "9000000001" not in names
    assert _cookie_names("fb_human_otp=1; JSESSIONID=abc") == ["fb_human_otp", "JSESSIONID"]
    assert "1" not in _cookie_names("fb_human_otp=1")
    assert classify_otp_response(200, "Please enter valid captcha") == "invalid_captcha"
    assert classify_otp_response(
        200, "Bad request.. request cannot be processed.. please try again."
    ) == "bad_request"
    assert classify_otp_response(200, "OTP has been sent") == "otp_sent"
    assert classify_otp_response(500, "nope") == "other"


def test_hide_webdriver_is_on_unless_opted_out(monkeypatch):
    monkeypatch.delenv("FORMBHARAT_HIDE_WEBDRIVER", raising=False)
    assert hide_webdriver_enabled() is True
    args = Browser._launch_kwargs(True).get("args") or []
    assert "--disable-blink-features=AutomationControlled" in args
    monkeypatch.setenv("FORMBHARAT_HIDE_WEBDRIVER", "0")
    assert hide_webdriver_enabled() is False
    args = Browser._launch_kwargs(True).get("args") or []
    assert "--disable-blink-features=AutomationControlled" not in args


_PAGE = """<!doctype html><html><body>
<form id="earlier" method="post" action="/sarathiservice/stateSelectBean.do">
  <input name="stName" value="PLACEHOLDER">
  <input name="emptyBox" value="">
  <button type="submit" id="send-form">Submit</button>
</form>
<button type="button" id="gen">Generate OTP</button>
<script>
  document.getElementById("gen").onclick = () => {
    const xhr = new XMLHttpRequest();
    xhr.open("POST", "/getOtpFromSarathi.do");
    xhr.setRequestHeader("Content-Type", "application/x-www-form-urlencoded; charset=UTF-8");
    xhr.setRequestHeader("X-Requested-With", "XMLHttpRequest");
    xhr.send("mobileNumber=9000000001&captcha=&checkBox=0");
  };
</script>
</body></html>"""


class _Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        body = _PAGE.encode("utf-8")
        self._send(body)

    def do_POST(self):
        length = int(self.headers.get("Content-Length") or 0)
        self.rfile.read(length)
        path = self.path.split("?", 1)[0]
        if path.endswith("getOtpFromSarathi.do"):
            body = b"Bad request.. request cannot be processed.. please try again."
        else:
            body = _PAGE.encode("utf-8")
        self._send(body)

    def _send(self, body):
        self.send_response(200)
        self.send_header("Content-Type", "text/html")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, fmt, *args):
        return


def _rows(path):
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def test_otp_and_earlier_post_logs_names_only(monkeypatch, tmp_path):
    monkeypatch.setenv("FORMBHARAT_DIAGNOSTICS_DIR", str(tmp_path))
    monkeypatch.delenv("FORMBHARAT_HIDE_WEBDRIVER", raising=False)
    monkeypatch.setattr(browser_module, "_is_sarathi_host", lambda url: True)
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    url = f"http://127.0.0.1:{server.server_address[1]}/form"

    def run():
        session = BrowserSession()
        session.open(url)
        session._show_handoff(session._page, "protected")
        session._page.locator("#send-form").click()
        session._page.wait_for_timeout(300)
        page = session._live_page()
        page.locator("#gen").click()
        page.wait_for_timeout(400)
        session.close()

    try:
        browser_calls.call(run)
        text = (tmp_path / "otp_request.jsonl").read_text(encoding="utf-8")
        assert "9000000001" not in text
        assert "PLACEHOLDER" not in text
        assert "fb_human_otp=" not in text
        rows = _rows(tmp_path / "otp_request.jsonl")
        posts = [row for row in rows if row.get("kind") == "sarathi_post"]
        otps = [row for row in rows if row.get("kind") == "otp"]
        assert posts and "stName" in posts[0]["parameter_names"]
        assert "emptyBox" in posts[0]["empty_parameter_names"]
        assert posts[0]["hide_webdriver"] is True
        assert otps
        otp = otps[-1]
        assert otp["parameter_names"] == ["mobileNumber", "captcha", "checkBox"]
        assert otp["empty_parameter_names"] == ["captcha"]
        assert otp["has_x_requested_with"] is True
        assert otp["has_origin"] is True
        assert otp["has_referer"] is True
        assert otp["has_content_type"] is True
        assert "cookie" in otp["header_names"]
        assert all("=" not in name for name in otp["cookie_names"])
        assert otp["response_class"] == "bad_request"
        assert otp["http_status"] == 200
        assert otp["response_length"] > 0
        assert otp["hide_webdriver"] is True
        assert otp["navigator_webdriver"] is not True
    finally:
        server.shutdown()


def test_hide_webdriver_flag_is_not_true(monkeypatch, tmp_path):
    monkeypatch.setenv("FORMBHARAT_HIDE_WEBDRIVER", "1")
    monkeypatch.setenv("FORMBHARAT_DIAGNOSTICS_DIR", str(tmp_path))
    page = tmp_path / "plain.html"
    page.write_text("<!doctype html><html><body><p>ok</p></body></html>", encoding="utf-8")

    def run():
        session = BrowserSession()
        session.open(page.resolve().as_uri())
        try:
            return session._page.evaluate("() => navigator.webdriver")
        finally:
            session.close()

    assert browser_calls.call(run) is not True
