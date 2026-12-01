"""Point 1: real Edge window, local form only. No database and no portal."""

import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from app.browser import BrowserSession
from app.form_workflow import accept_answer


FORM = """<!DOCTYPE html>
<html><body>
<form>
<label for="applicant">Applicant Name</label>
<input id="applicant" name="applicant" type="text" style="width:240px;height:32px">
<label for="father">Father Name</label>
<input id="father" name="father" type="text" style="width:240px;height:32px">
<label for="town">Town</label>
<input id="town" name="town" type="text" style="width:240px;height:32px">
<button type="button" id="next" style="width:120px;height:36px">Next</button>
</form>
<script>
window.__nextClicks = 0;
document.getElementById("next").addEventListener("click", function () {
  window.__nextClicks += 1;
});
</script>
</body></html>
"""

PROFILE = {"name": "Asha Singh", "father_name": "Ajit Singh"}


def _serve():
    requests = []
    body = FORM.encode("utf-8")

    class Handler(BaseHTTPRequestHandler):
        def _reply(self):
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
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


def _values(browser):
    return browser._page.evaluate(
        """() => ({
            applicant: document.getElementById("applicant").value,
            father: document.getElementById("father").value,
            town: document.getElementById("town").value,
            nextClicks: window.__nextClicks || 0
        })"""
    )


def test_edge_fills_known_names_asks_for_town_then_types_only_the_answer():
    base, requests, stop = _serve()
    first = BrowserSession()
    second = BrowserSession()
    profile = dict(PROFILE)
    try:
        first.open(base + "/one")
        assert first._browser is not None
        assert first._page is not None
        first.apply_ai_guide(profile)
        seen = _values(first)
        plan = first._workflow_plan or {}

        assert seen["applicant"] == "Asha Singh"
        assert seen["father"] == "Ajit Singh"
        assert seen["town"] == ""
        assert seen["nextClicks"] == 0
        assert any("Town" in item.get("en", "") for item in plan.get("questions") or [])
        assert profile == PROFILE
        assert not any(method == "POST" for method, _path in requests)

        question = plan["questions"][0]
        accepted = accept_answer(
            first.workflow_session,
            question["field_key"],
            "Lucknow",
            {"id": "town", "label": "Town"},
        )
        assert accepted["accepted"] is True
        assert "Lucknow" not in profile.values()

        first.apply_ai_guide(profile)
        after = _values(first)

        assert after["applicant"] == "Asha Singh"
        assert after["father"] == "Ajit Singh"
        assert after["town"] == "Lucknow"
        assert after["nextClicks"] == 1
        assert profile == PROFILE
        assert first.workflow_session.accepted(question["field_key"]) == "Lucknow"
        assert not any(method == "POST" for method, _path in requests)

        first.open(base + "/two")
        first.apply_ai_guide(profile)
        moved = _values(first)
        moved_plan = first._workflow_plan or {}
        assert moved["applicant"] == "Asha Singh"
        assert moved["father"] == "Ajit Singh"
        assert moved["town"] == ""
        assert question["field_key"] not in {
            item.get("field_key") for item in moved_plan.get("questions") or []
        }
        assert profile == PROFILE
        first.close()

        second.open(base + "/other")
        second.apply_ai_guide(dict(PROFILE))
        isolated = _values(second)
        other_plan = second._workflow_plan or {}

        assert isolated["town"] == ""
        assert isolated["applicant"] == "Asha Singh"
        assert any("Town" in item.get("en", "") for item in other_plan.get("questions") or [])
        assert second.workflow_session.answers == {}
        assert question["field_key"] not in {
            item.get("field_key") for item in other_plan.get("questions") or []
        }
    finally:
        first.close()
        second.close()
        stop()


def _serve_html(page):
    requests = []
    body = page.encode("utf-8")

    class Handler(BaseHTTPRequestHandler):
        def _reply(self):
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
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

    return f"http://127.0.0.1:{server.server_port}/form", requests, stop


def _boxed_values(browser):
    return browser._page.evaluate(
        """() => Array.from(document.querySelectorAll("input")).map((input) => {
            const sibling = input.previousElementSibling;
            const label = sibling && sibling.tagName === "LABEL"
                ? sibling.innerText
                : (input.getAttribute("placeholder") || "");
            return {label: label.replace(/\\s+/g, " ").trim(), value: input.value};
        })"""
    )


_SIBLING_FIELDS = """
<label>2. Candidate Name (As per Matriculation Certificate)<span>*</span></label>
<input type="text" style="width:280px;height:32px">
<label>a. Verify Candidate Name (As per Matriculation Certificate)<span>*</span></label>
<input type="text" style="width:280px;height:32px">
<label>a. New Name / Changed Name</label>
<input type="text" style="width:280px;height:32px">
<label>6. Father's Name<span>*</span></label>
<input type="text" style="width:280px;height:32px">
<label>7. Mother's Name<span>*</span></label>
<input type="text" style="width:280px;height:32px">
<label>1.1. Enter Your Aadhaar Details (UID / VID)<span>*</span></label>
<input type="text" placeholder="e.g. 526262627262" style="width:280px;height:32px">
<input type="text" placeholder="dd-mm-yyyy" style="width:160px;height:32px">
"""

_SYNTHETIC_NAMES = {
    "name": "Asha Kumari",
    "father_name": "Ramesh Kumar",
    "mother_name": "Sita Kumari",
    "dob": "2000-01-15",
}


def test_a_label_beside_the_input_is_filled_and_read_back():
    page = f"<!DOCTYPE html><html><body><form>{_SIBLING_FIELDS}</form></body></html>"
    base, requests, stop = _serve_html(page)
    browser = BrowserSession()
    try:
        browser.open(base)
        browser.apply_ai_guide(dict(_SYNTHETIC_NAMES))
        seen = {item["label"]: item["value"] for item in _boxed_values(browser)}

        def value_for(prefix):
            matches = [value for label, value in seen.items() if label.startswith(prefix)]
            assert matches, prefix
            return matches[0]

        assert value_for("2. Candidate Name") == "Asha Kumari"
        assert value_for("a. Verify Candidate Name") == "Asha Kumari"
        assert value_for("6. Father's Name") == "Ramesh Kumar"
        assert value_for("7. Mother's Name") == "Sita Kumari"
        assert value_for("a. New Name") == ""
        assert value_for("1.1. Enter Your Aadhaar") == ""
        assert value_for("dd-mm-yyyy") == ""
        assert browser._submission_blocked is False
        assert not any(method == "POST" for method, _path in requests)
    finally:
        browser.close()
        stop()


def test_send_otp_on_the_same_page_blocks_those_name_fills():
    page = (
        "<!DOCTYPE html><html><body><form>"
        + _SIBLING_FIELDS
        + "<button type=\"button\">Send OTP</button></form></body></html>"
    )
    base, requests, stop = _serve_html(page)
    browser = BrowserSession()
    try:
        browser.open(base)
        browser.apply_ai_guide(dict(_SYNTHETIC_NAMES))
        seen = _boxed_values(browser)
        plan = browser._workflow_plan or {}

        assert plan.get("stop") == "protected"
        assert all(item["value"] == "" for item in seen)
        assert browser._submission_blocked is False
        assert not any(method == "POST" for method, _path in requests)
    finally:
        browser.close()
        stop()
