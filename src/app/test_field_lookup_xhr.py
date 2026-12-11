"""A field change may ask the same site for data. Submit and payment may not."""

import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from app.browser import BrowserSession
from app.safety_controller import network_decision


def test_field_xhr_allows_lookup_and_still_blocks_submit_and_payment():
    origin = "https://example.test/form"
    lookup = "https://example.test/service/next-options"
    allowed, reason = network_decision(
        "POST", "xhr", lookup, None, field_xhr=True, page_origin=origin,
    )
    assert (allowed, reason) == (True, "allowed_field_xhr")
    blocked, why = network_decision(
        "POST", "xhr", lookup, None, field_xhr=False, page_origin=origin,
    )
    assert blocked is False
    assert why == "network_action_blocked"
    pay, pay_why = network_decision(
        "POST", "xhr", "https://example.test/payment/pay", None,
        field_xhr=True, page_origin=origin,
    )
    assert pay is False
    assert pay_why == "network_protected_endpoint"
    otp, otp_why = network_decision(
        "POST", "xhr", "https://example.test/send-otp", None,
        field_xhr=True, page_origin=origin,
    )
    assert otp is False
    assert otp_why == "network_protected_endpoint"
    document, doc_why = network_decision(
        "POST", "document", "https://example.test/service/submitForm", None,
        field_xhr=True, page_origin=origin,
    )
    assert document is False
    assert doc_why == "network_action_blocked"
    other_site, other_why = network_decision(
        "POST", "xhr", "https://other.test/lookup", None,
        field_xhr=True, page_origin=origin,
    )
    assert other_site is False
    assert other_why == "network_action_blocked"


_PAGE = """<!doctype html><html><body>
<label>City
  <select id="city">
    <option value="">Select</option>
    <option value="North">North</option>
  </select>
</label>
<label><input type="checkbox" id="decl"> I hereby declare the information is true</label>
<form method="post" action="/submitForm">
  <input type="submit" id="send" value="Submit">
</form>
<script>
  document.getElementById("city").addEventListener("change", () => {
    fetch("/service/next-options", {method: "POST", body: "city=North"});
  });
</script>
</body></html>"""


class _Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        self._send(_PAGE.encode("utf-8"))

    def do_POST(self):
        length = int(self.headers.get("Content-Length") or 0)
        if length:
            self.rfile.read(length)
        self.server.hits.append(self.path.split("?", 1)[0])
        self._send(b"ok")

    def _send(self, body):
        self.send_response(200)
        self.send_header("Content-Type", "text/html")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, fmt, *args):
        return


def test_lookup_xhr_is_allowed_and_declaration_is_not_ticked():
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    server.hits = []
    threading.Thread(target=server.serve_forever, daemon=True).start()
    browser = BrowserSession()
    try:
        browser.open(f"http://127.0.0.1:{server.server_address[1]}/form")
        page = browser._page
        assert browser._select_by_identity(
            page,
            {"id": "city", "name": "city", "kind": "select", "type": "select", "label": "City"},
            "North",
        )
        page.wait_for_timeout(400)
        assert "/service/next-options" in server.hits
        assert browser._check_containing(page, "hereby") is False
        assert page.locator("#decl").is_checked() is False
        browser._close_field_xhr()
        page.locator("#send").click()
        page.wait_for_timeout(300)
        assert "/submitForm" not in server.hits
    finally:
        browser.close()
        server.shutdown()


def test_changed_form_is_replanned_instead_of_paused(tmp_path):
    page_file = tmp_path / "form.html"
    page_file.write_text(
        "<!doctype html><html><body><label>Name <input id='name'></label></body></html>",
        encoding="utf-8",
    )
    browser = BrowserSession()
    try:
        browser.open(page_file.resolve().as_uri())
        page = browser._page
        browser._planned_url = page.url
        browser._planned_marker = "old-marker"
        done = browser._perform_action(
            page, {"action": "type", "target": "Name"}, {"name": "Asha Devi"},
        )
        assert done is False
        assert browser._needs_replan is True
        assert browser._handoff_required is False
    finally:
        browser.close()
