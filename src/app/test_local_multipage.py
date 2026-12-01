"""Local three-stage form. No government site and no external script."""

import io
import sqlite3
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from PIL import Image

from app.browser import BrowserSession
from app.form_workflow import WorkflowSession, plan_page


PAGE = """<!DOCTYPE html>
<html><body>
<h1>Local multi-page fixture</h1>
<script>
function show(id) {
  ["page1", "page2", "page3"].forEach(function(name) {
    document.getElementById(name).style.display = name === id ? "block" : "none";
  });
}
</script>
<section id="page1">
<table>
<tr><td>Applicant Name</td><td><input id="applicant" name="applicant" style="width:240px;height:28px"></td></tr>
<tr><td>Date of Birth</td><td><input id="dob" name="dob" style="width:240px;height:28px"></td></tr>
<tr><td>Mobile Number</td><td><input id="mobile" name="mobile" style="width:240px;height:28px"></td></tr>
<tr><td>Email</td><td><input id="email" name="email" style="width:240px;height:28px"></td></tr>
<tr><td>Address</td><td><textarea id="address" name="address" style="width:240px;height:48px"></textarea></td></tr>
</table>
<button type="button" id="next1" style="width:120px;height:32px" onclick="window.fbNext1=(window.fbNext1||0)+1; show('page2')">Next</button>
</section>
<section id="page2" style="display:none">
<table>
<tr><td>Education</td><td>
  <select id="education" name="education" style="width:240px;height:28px">
    <option value="">Select</option><option value="graduate">Graduate</option>
  </select>
</td></tr>
<tr><td>Category</td><td>
  <select id="category" name="category" style="width:240px;height:28px">
    <option value="">Select</option><option value="general">General</option>
  </select>
</td></tr>
<tr><td>District</td><td>
  <select id="district" name="district" style="width:240px;height:28px">
    <option value="">Select</option><option value="north">North</option>
  </select>
</td></tr>
<tr><td>Name and age</td><td>
  <input id="left" name="left" style="width:80px;height:28px">
  <input id="right" name="right" style="width:80px;height:28px">
</td></tr>
<tr><td>Photograph</td><td><input id="proof" name="proof" type="file" accept="image/jpeg,.jpg,.jpeg" style="width:240px;height:28px"></td></tr>
</table>
<button type="button" id="next2" style="width:120px;height:32px" onclick="window.fbNext2=(window.fbNext2||0)+1; show('page3')">Next</button>
</section>
<section id="page3" style="display:none">
<h2>Final review</h2>
<table>
<tr><td>OTP</td><td><input id="otp" name="otp" style="width:160px;height:28px"></td></tr>
<tr><td>CAPTCHA</td><td><input id="captcha" name="captcha" style="width:160px;height:28px"></td></tr>
<tr><td>Password</td><td><input id="password" name="password" type="password" style="width:160px;height:28px"></td></tr>
<tr><td>Payment</td><td><input id="payment" name="payment" style="width:160px;height:28px"></td></tr>
</table>
<form method="post" action="/submit" onsubmit="window.__submitted=true; return false;">
<button type="submit" id="send" style="width:160px;height:32px">Final Submit</button>
</form>
</section>
</body></html>
"""

STUCK = """<!DOCTYPE html>
<html><body>
<h1>Local stuck fixture</h1>
<table>
<tr><td>Email</td><td><input id="email" name="email" style="width:240px;height:28px"></td></tr>
</table>
<button type="button" id="next1" style="width:120px;height:32px" onclick="window.fbNext1=(window.fbNext1||0)+1">Next</button>
</body></html>
"""

PROFILE = {
    "name": "Asha Rani",
    "dob": "2000-01-01",
    "mobile": "6000000099",
    "email": "synthetic-profile@example.com",
    "address": "Synthetic Lane",
    "category": "General",
    "district": "North",
}


def _no_model(_prompt):
    return {"available": False, "reason": "model_not_called"}


def _png():
    image = Image.new("RGB", (40, 40), "white")
    buffer = io.BytesIO()
    image.save(buffer, format="PNG")
    return buffer.getvalue()


def _serve(pages):
    requests = []

    class Handler(BaseHTTPRequestHandler):
        def _reply(self, path):
            body = pages.get(path, pages.get("/", "")).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            path = self.path.split("?", 1)[0]
            requests.append(("GET", path))
            self._reply(path)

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

    def stop():
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)

    return f"http://127.0.0.1:{server.server_port}", requests, stop


def _vault(tmp_path, monkeypatch):
    from app import document_vault

    database = tmp_path / "vault.db"
    storage = tmp_path / "vault-files"
    storage.mkdir()
    monkeypatch.setattr(document_vault, "DB_PATH", str(database))
    monkeypatch.setattr(document_vault, "STORAGE_DIR", str(storage))
    document_vault.init_db()
    owned = storage / "face.png"
    owned.write_bytes(_png())
    connection = sqlite3.connect(database)
    connection.execute(
        """
        INSERT INTO documents (
            profile_id, doc_type, original_filename, storage_path,
            verified, created_at, updated_at, document_reference
        ) VALUES (1, 'photo', 'face.png', ?, 1, 't', 't', 'DOC-MULTI-OWNED')
        """,
        (str(owned),),
    )
    connection.commit()
    connection.close()
    return storage


def _guard(browser):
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
    return outside


def _state(browser):
    return browser._page.evaluate(
        """() => {
            const text = (id) => document.getElementById(id).value;
            const selected = (id) => document.getElementById(id).selectedOptions[0].text;
            const count = (id) => document.getElementById(id).files.length;
            const shown = (id) => document.getElementById(id).style.display !== "none";
            return {
                applicant: text("applicant"),
                dob: text("dob"),
                mobile: text("mobile"),
                email: text("email"),
                address: text("address"),
                education: selected("education"),
                category: selected("category"),
                district: selected("district"),
                left: text("left"),
                right: text("right"),
                proof: count("proof"),
                otp: text("otp"),
                captcha: text("captcha"),
                password: text("password"),
                payment: text("payment"),
                next1: window.fbNext1 || 0,
                next2: window.fbNext2 || 0,
                page2: shown("page2"),
                page3: shown("page3"),
                allow: !!document.getElementById("formbharat-attachment-allow"),
                submitted: window.__submitted === true
            };
        }"""
    )


def test_missing_education_blocks_the_next_page_and_a_challenge_page_stops():
    evidence = {"read": True, "page_text": "Additional details"}
    page2 = plan_page(
        {
            "url": "http://127.0.0.1/wizard",
            "fields": [
                {"id": "education", "label": "Education", "type": "select", "kind": "select", "options": ["Graduate"]},
                {"id": "category", "label": "Category", "type": "select", "kind": "select", "options": ["General"]},
            ],
            "controls": [{"kind": "button", "type": "button", "label": "Next"}],
            "evidence": evidence,
        },
        PROFILE,
    )
    assert any(item.get("target") == "Category" for item in page2["fills"])
    assert page2["stop"] == "need_answer"
    assert page2["advance"] is None

    challenge = plan_page(
        {
            "url": "http://127.0.0.1/review",
            "fields": [
                {"id": "otp", "label": "OTP", "type": "text"},
                {"id": "captcha", "label": "CAPTCHA", "type": "text"},
                {"id": "password", "label": "Password", "type": "password"},
                {"id": "payment", "label": "Payment", "type": "text"},
            ],
            "controls": [{"kind": "button", "type": "submit", "label": "Final Submit"}],
            "evidence": {"read": True, "page_text": "Final review Enter the OTP", "protected": True, "final": True},
        },
        PROFILE,
    )
    assert challenge["stop"] == "protected"
    assert challenge["fills"] == []
    assert challenge["advance"] is None

    session = WorkflowSession()
    shared = "http://127.0.0.1/wizard"
    first_stage = plan_page(
        {"url": shared, "marker": "applicant", "fields": [{"id": "email", "label": "Email", "type": "text"}], "evidence": {"read": True}},
        PROFILE,
        session=session,
    )
    second_stage = plan_page(
        {"url": shared, "marker": "additional", "fields": [{"id": "district", "label": "District", "type": "text"}], "evidence": {"read": True}},
        PROFILE,
        session=session,
    )
    repeated = plan_page(
        {"url": shared, "marker": "additional", "fields": [{"id": "district", "label": "District", "type": "text"}], "evidence": {"read": True}},
        PROFILE,
        session=session,
    )
    stopped = plan_page(
        {"url": shared, "marker": "additional", "fields": [{"id": "district", "label": "District", "type": "text"}], "evidence": {"read": True}},
        PROFILE,
        session=session,
    )
    assert first_stage["fills"]
    assert second_stage["stop"] != "bounded_retry"
    assert repeated["stop"] != "bounded_retry"
    assert stopped["stop"] == "bounded_retry"
    assert stopped["advance"] is None


def test_edge_moves_to_page_two_and_stops_before_the_review(tmp_path, monkeypatch):
    storage = _vault(tmp_path, monkeypatch)
    base, requests, stop = _serve({"/": PAGE})
    browser = BrowserSession()
    outside = _guard(browser)
    try:
        browser.open(base + "/")
        browser.apply_ai_guide(PROFILE, profile_id=1, proposer=_no_model)
        waiting = _state(browser)
        assert waiting["applicant"] == "Asha Rani"
        assert waiting["dob"] == "2000-01-01"
        assert waiting["mobile"] == "6000000099"
        assert waiting["email"] == "synthetic-profile@example.com"
        assert waiting["address"] == "Synthetic Lane"
        assert waiting["page2"] is True
        assert waiting["page3"] is False
        assert waiting["next1"] == 1
        assert waiting["next2"] == 0
        assert waiting["education"] == "Select"
        assert waiting["category"] == "General"
        assert waiting["district"] == "North"
        assert waiting["left"] == ""
        assert waiting["right"] == ""
        assert waiting["proof"] == 0
        assert waiting["allow"] is True
        assert waiting["otp"] == ""
        assert waiting["submitted"] is False

        browser._page.click("#formbharat-attachment-allow")
        browser.apply_ai_guide(PROFILE, profile_id=1, proposer=_no_model)
        attached = _state(browser)
        assert attached["proof"] == 1
        assert attached["applicant"] == "Asha Rani"
        assert attached["address"] == "Synthetic Lane"
        assert attached["page3"] is False
        assert attached["next2"] == 0
        assert attached["education"] == "Select"
        assert attached["submitted"] is False
        assert str(storage) not in browser._page.content()

        browser._page.evaluate("() => show('page3')")
        browser.apply_ai_guide(PROFILE, profile_id=1, proposer=_no_model)
        review = _state(browser)
        assert browser._actor == "human"
        assert browser._handoff_required is True
        assert review["otp"] == ""
        assert review["captcha"] == ""
        assert review["password"] == ""
        assert review["payment"] == ""
        assert review["applicant"] == "Asha Rani"
        assert review["proof"] == 1
        assert review["submitted"] is False
        assert review["next2"] == 0
        assert requests == [("GET", "/")]
        assert outside == []
        assert browser._submission_blocked is False
    finally:
        browser.close()
        stop()


def test_edge_does_not_keep_clicking_next_when_the_page_does_not_change():
    base, requests, stop = _serve({"/": STUCK})
    browser = BrowserSession()
    outside = _guard(browser)
    try:
        browser.open(base + "/")
        browser.apply_ai_guide(PROFILE, proposer=_no_model)
        clicks = browser._page.evaluate("() => window.fbNext1 || 0")
        email = browser._page.locator("#email").input_value()
        assert email == "synthetic-profile@example.com"
        assert clicks == 2
        assert browser._handoff_required is True
        assert requests == [("GET", "/")]
        assert outside == []
    finally:
        browser.close()
        stop()
