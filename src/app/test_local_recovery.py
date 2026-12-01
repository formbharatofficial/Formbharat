"""Local pages that change under the agent. No government site and no external request."""

import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from app.browser import BrowserSession
from app.form_workflow import WorkflowSession, accept_answer, plan_page
from app.generic_executor import browser_actions, step


PROFILE = {
    "name": "Asha Rani",
    "email": "synthetic-profile@example.com",
    "mobile": "6000000099",
    "district": "North",
}
URL = "http://127.0.0.1/recovery"


def _clear(**extra):
    evidence = {
        "read": True,
        "protected": False,
        "final": False,
        "sensitive_inputs": False,
        "page_text": "Additional details",
    }
    evidence.update(extra)
    return evidence


def _page(fields, controls=None, evidence=None, marker="page"):
    return {
        "url": URL,
        "marker": marker,
        "fields": fields,
        "controls": controls if controls is not None else [
            {"kind": "button", "type": "button", "label": "Next"},
        ],
        "evidence": _clear() if evidence is None else evidence,
    }


def _no_model(_prompt):
    return {"available": False}


def test_changed_pages_are_reread_and_unsafe_recovery_stops():
    email = {"id": "email", "label": "Email", "type": "text", "value": PROFILE["email"]}
    first_fields = [
        {"id": "name", "label": "Applicant Name", "type": "text"},
        {"id": "email", "label": "Email", "type": "text"},
        {"id": "district", "label": "District", "type": "select", "kind": "select", "options": ["North"]},
    ]
    fresh = plan_page(_page(first_fields, marker="first"), PROFILE, proposer=_no_model)
    assert {item["profile_key"] for item in fresh["fills"]} == {"name", "email", "district"}
    assert fresh["reobserve"] is True
    assert fresh["advance"] is None
    confirmed = dict(first_fields[2], value="North")
    reread = plan_page(_page([first_fields[0], first_fields[1], confirmed], marker="first-reread"), PROFILE, proposer=_no_model)
    assert reread["reobserve"] is False
    assert reread["advance"]["target"] == "Next"

    added_fields = [
        email,
        {"id": "badge", "label": "Badge Number", "type": "text", "value": ""},
    ]
    appeared = plan_page(_page(added_fields, marker="added"), PROFILE, proposer=_no_model)
    assert all("Badge" not in str(item.get("target") or "") for item in appeared["fills"])
    assert appeared["stop"] == "need_answer"
    assert appeared["advance"] is None
    assert browser_actions(appeared, added_fields) == []

    session = WorkflowSession()
    original = {"id": "contact", "label": "Email", "type": "text"}
    key = session.field_key(URL, original)
    assert accept_answer(session, key, PROFILE["email"], original)["accepted"] is True
    renamed = plan_page(
        _page([{"id": "contact", "label": "Remarks", "type": "text", "value": PROFILE["email"]}], marker="renamed"),
        PROFILE,
        session=session,
        proposer=_no_model,
    )
    assert renamed["fills"] == []
    assert renamed["stop"] == "need_answer"
    assert "Remarks" in renamed["questions"][0]["en"]

    replaced = plan_page(_page([
        {"id": "contact", "label": "Mobile Number", "type": "text", "value": PROFILE["email"]},
    ], marker="mobile"), PROFILE, proposer=_no_model)
    assert replaced["fills"] == []
    assert any(item["kind"] == "review" for item in replaced["questions"])
    assert "not replaced" in replaced["questions"][0]["en"]

    shrunk = plan_page(_page([
        {"id": "district", "label": "District", "type": "select", "kind": "select", "options": ["East"], "value": "North"},
    ], marker="options"), PROFILE, proposer=_no_model)
    assert shrunk["fills"] == []
    assert any(item["kind"] == "choice" for item in shrunk["questions"])
    assert shrunk["advance"] is None

    restored = plan_page(_page([
        {"id": "email", "label": "Email", "type": "text", "value": ""},
    ], marker="restored"), PROFILE, proposer=_no_model)
    assert restored["fills"][0]["profile_key"] == "email"
    assert restored["fills"][0]["value"] == PROFILE["email"]

    session = WorkflowSession()
    same = {
        "url": URL,
        "marker": "stuck",
        "fields": [{"id": "email", "label": "Email", "type": "text"}],
        "controls": [{"kind": "button", "type": "button", "label": "Next"}],
        "evidence": _clear(),
    }
    assert plan_page(same, PROFILE, session=session)["advance"]["target"] == "Next"
    assert plan_page(same, PROFILE, session=session)["advance"]["target"] == "Next"
    stopped = plan_page(same, PROFILE, session=session)
    assert stopped["stop"] == "bounded_retry"
    assert stopped["advance"] is None
    assert stopped["fills"] == []

    unread = plan_page(_page(
        [{"id": "email", "label": "Email", "type": "text"}],
        evidence={"read": False},
        marker="unread",
    ), PROFILE, proposer=_no_model)
    assert unread["stop"] == "unreadable"
    assert unread["advance"] is None
    missing = plan_page(_page([], controls=[], evidence=_clear(page_text="Temporarily unavailable"), marker="error"), PROFILE)
    assert missing["stop"] == "no_safe_progress"
    assert missing["reason"] == "user_handoff_no_safe_progress"
    assert missing["advance"] is None

    duplicated = plan_page(_page([
        {"id": "one", "label": "Applicant Name", "type": "text", "section": "Applicant", "value": PROFILE["name"]},
        {"id": "two", "label": "Applicant Name", "type": "text", "section": "Witness", "value": ""},
    ], marker="duplicates"), PROFILE, proposer=_no_model)
    assert duplicated["fills"] == []
    assert duplicated["stop"] == "need_answer"
    assert "neither was filled" in duplicated["questions"][0]["en"]

    conflict_session = WorkflowSession()
    person = {"id": "applicant", "label": "Applicant Name", "type": "text"}
    conflicted = plan_page(
        _page([person], marker="conflict"),
        {"name": "Rahul Kumar"},
        documents=[{"extracted_data": {"name": "Rahul Kumar Singh"}}],
        session=conflict_session,
        proposer=_no_model,
    )
    assert conflicted["fills"] == []
    assert "disagree" in conflicted["questions"][0]["en"]
    assert "Rahul Kumar Singh" in conflicted["questions"][0]["en"]
    accept_answer(conflict_session, conflicted["questions"][0]["field_key"], "Rahul Kumar Singh", person)
    confirmed = plan_page(
        _page([person], marker="conflict-confirmed"),
        {"name": "Rahul Kumar"},
        documents=[{"extracted_data": {"name": "Rahul Kumar Singh"}}],
        session=conflict_session,
        proposer=_no_model,
    )
    assert confirmed["fills"][0]["source"] == "session"
    assert confirmed["fills"][0]["value"] == "Rahul Kumar Singh"

    secret = step(_page([
        {"id": "email", "label": "Email", "type": "password", "value": PROFILE["email"]},
    ], marker="password"), PROFILE, proposer=_no_model)
    assert secret["plan"]["stop"] == "protected"
    assert secret["actions"] == []

    challenge = step(_page([
        email,
        {"id": "otp", "label": "OTP", "type": "text"},
        {"id": "captcha", "label": "CAPTCHA", "type": "text"},
        {"id": "payment", "label": "Payment", "type": "text"},
    ], evidence=_clear(protected=True, sensitive_inputs=True, page_text="Enter the OTP"), marker="challenge"), PROFILE, proposer=_no_model)
    assert challenge["plan"]["stop"] == "protected"
    assert challenge["actions"] == []


SHIFT = """<!DOCTYPE html>
<html><body>
<h1>Local change fixture</h1>
<table>
<tr><td id="emailcap">Email</td><td><input id="email" name="email" style="width:240px;height:28px"></td></tr>
<tr><td>Applicant Name</td><td><input id="applicant" name="applicant" style="width:240px;height:28px"></td></tr>
<tr><td>District</td><td>
  <select id="district" name="district" style="width:240px;height:28px">
    <option value="">Select</option><option value="north">North</option>
  </select>
</td></tr>
<tr id="badge" style="display:none"><td>Badge Number</td><td><input id="badge-number" name="badge" style="width:240px;height:28px"></td></tr>
</table>
<section id="witness" style="display:none">
<h2>Witness</h2>
<table>
<tr><td>Applicant Name</td><td><input id="witness-name" name="witness" style="width:240px;height:28px"></td></tr>
</table>
</section>
<section id="challenge" style="display:none">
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
<button type="button" id="next" style="width:120px;height:32px" onclick="window.fbNext=(window.fbNext||0)+1; document.getElementById('emailcap').textContent='Remarks'; document.getElementById('badge').style.display='table-row'; document.getElementById('witness').style.display='block'; document.getElementById('district').innerHTML='<option value=&quot;&quot;>Select</option><option value=&quot;east&quot;>East</option>';">Next</button>
<script>
function reveal() { document.getElementById('challenge').style.display = 'block'; }
</script>
</body></html>
"""

DRIFT = """<!DOCTYPE html>
<html><body>
<h1>Local drift fixture</h1>
<table>
<tr><td>Email</td><td><input id="email" name="email" style="width:240px;height:28px" oninput="document.getElementById('late').style.display='block'"></td></tr>
</table>
<section id="late" style="display:none">
<table>
<tr><td>OTP</td><td><input id="otp" name="otp" style="width:160px;height:28px"></td></tr>
</table>
</section>
<button type="button" id="next" style="width:120px;height:32px" onclick="window.fbNext=(window.fbNext||0)+1">Next</button>
</body></html>
"""

ERROR = """<!DOCTYPE html>
<html><body>
<h1>Temporarily unavailable</h1>
<p>This local page returned an error.</p>
</body></html>
"""


def _serve():
    pages = {"/shift": SHIFT, "/drift": DRIFT, "/error": ERROR}
    statuses = {"/error": 500}
    requests = []

    class Handler(BaseHTTPRequestHandler):
        def _reply(self, path):
            body = pages.get(path, "").encode("utf-8")
            self.send_response(statuses.get(path, 200))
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


def _shift_state(browser):
    return browser._page.evaluate(
        """() => ({
            email: document.getElementById('email').value,
            caption: document.getElementById('emailcap').textContent,
            applicant: document.getElementById('applicant').value,
            witness: document.getElementById('witness-name').value,
            badge: document.getElementById('badge-number').value,
            district: document.getElementById('district').selectedOptions[0].text,
            otp: document.getElementById('otp').value,
            captcha: document.getElementById('captcha').value,
            password: document.getElementById('password').value,
            payment: document.getElementById('payment').value,
            next: window.fbNext || 0,
            submitted: window.__submitted === true,
            note: (document.getElementById('formbharat-safety-text') || {}).textContent || ''
        })"""
    )


def test_edge_recovers_local_changes_and_stops_for_the_user(tmp_path):
    del tmp_path
    base, requests, stop = _serve()
    browser = BrowserSession()
    outside = _guard(browser)
    try:
        browser.open(base + "/shift")
        browser.apply_ai_guide(PROFILE, proposer=_no_model)
        shifted = _shift_state(browser)
        assert shifted["email"] == PROFILE["email"]
        assert shifted["caption"] == "Remarks"
        assert shifted["applicant"] == PROFILE["name"]
        assert shifted["witness"] == ""
        assert shifted["badge"] == ""
        assert shifted["district"] == "Select"
        assert shifted["next"] == 1
        assert shifted["otp"] == ""
        assert shifted["submitted"] is False
        assert browser._handoff_required is False

        browser._page.evaluate("() => reveal()")
        browser.apply_ai_guide(PROFILE, proposer=_no_model)
        challenged = _shift_state(browser)
        assert browser._actor == "human"
        assert browser._handoff_required is True
        assert challenged["otp"] == ""
        assert challenged["captcha"] == ""
        assert challenged["password"] == ""
        assert challenged["payment"] == ""
        assert challenged["email"] == PROFILE["email"]
        assert challenged["applicant"] == PROFILE["name"]
        assert challenged["submitted"] is False
        assert challenged["next"] == 1

        browser.open(base + "/drift")
        browser.apply_ai_guide(PROFILE, proposer=_no_model)
        drifted = browser._page.evaluate(
            """() => ({
                email: document.getElementById('email').value,
                otp: document.getElementById('otp').value,
                next: window.fbNext || 0
            })"""
        )
        assert drifted["email"] == PROFILE["email"]
        assert drifted["otp"] == ""
        assert drifted["next"] == 0
        assert browser._handoff_required is True
        note = browser._page.locator("#formbharat-safety-text").inner_text()
        lowered = note.lower()
        # Filling email reveals a hidden OTP box: either stale-page or protected handoff.
        assert (
            "page changed" in lowered
            or "protected" in lowered
            or "verification" in lowered
            or "otp" in lowered
        )

        browser.open(base + "/error")
        browser.apply_ai_guide(PROFILE, proposer=_no_model)
        assert browser._handoff_required is True
        error_note = browser._page.locator("#formbharat-safety-text").inner_text()
        assert "no safe next step" in error_note.lower()
        assert requests == [("GET", "/shift"), ("GET", "/drift"), ("GET", "/error")]
        assert outside == []
        assert browser._submission_blocked is False
    finally:
        browser.close()
        stop()
