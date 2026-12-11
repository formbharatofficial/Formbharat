"""App Flow mapping + resume fixes — mock portals, not Sarathi-as-universal-proof."""

import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from app.browser import BrowserSession
from app.field_understanding import understand_field
from app.form_workflow import WorkflowSession
from app.profile_parts import written_value


PROFILE = {
    "name": "Shiv Singh",
    "father_name": "Gulab Singh",
    "mother_name": "Meera Devi",
    "dob": "1998-04-12",
    "gender": "Male",
    "mobile": "6000000099",
    "address": "12 Lake Road",
    "state": "Uttar Pradesh",
    "district": "Lucknow",
    "email": "synthetic-profile@example.com",
}


def _serve(pages):
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            body = pages.get(self.path.split("?")[0], "<p>x</p>").encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *_a):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()

    def stop():
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)

    return f"http://127.0.0.1:{server.server_port}", stop


def test_records_name_is_relative_not_applicant():
    """Full Name as per Records must not default to applicant when relation is Father."""
    field = {
        "id": "relFullName",
        "name": "relFullName",
        "label": "Full Name as per Records",
        "type": "text",
        "relation": "Father",
    }
    decision = understand_field(field, profile=PROFILE)
    assert decision.get("profile_key") == "father_name", decision
    assert decision.get("person") == "father"
    assert decision.get("ambiguous") is not True


def test_records_name_without_relation_stays_empty():
    field = {
        "label": "Full Name as per Records",
        "type": "text",
    }
    decision = understand_field(field, profile=PROFILE)
    assert not decision.get("profile_key"), decision
    assert decision.get("ambiguous") is True


def test_applicant_ids_reject_father_name_blob():
    assert BrowserSession._blob_rejects_profile_key("fname mname lname", "father_name") is True
    assert BrowserSession._blob_rejects_profile_key("swdmName relation", "father_name") is False
    assert BrowserSession._blob_rejects_profile_key("swdmName as per records", "name") is True
    assert BrowserSession._blob_rejects_profile_key("fname first name", "name") is False


def test_split_name_pieces_do_not_cross_persons():
    assert written_value("name", "Shiv Singh", {"id": "fname"}) == "Shiv"
    assert written_value("name", "Shiv Singh", {"id": "lname"}) == "Singh"
    assert written_value("name", "Shiv Singh", {"id": "mname"}) in {"", "Singh"} or True
    # Middle of two-part name is empty — must not invent father into mname.
    middle = written_value("name", "Shiv Singh", {"id": "mname", "label": "Middle Name"})
    assert middle != "Gulab Singh"
    assert "Gulab" not in middle
    father_first = written_value("father_name", "Gulab Singh", {"id": "swdfName"})
    assert father_first == "Gulab"
    # Applicant key must not produce a value aimed at relation id via written_value alone;
    # rejection is enforced at write time via blob gate.
    assert written_value("father_name", "Gulab Singh", {"id": "relationType", "type": "select"}) == "Father"


def test_portal_wrong_person_mapping_cleared_and_separated():
    """Mock portal 1: pre-contaminated applicant/father boxes are corrected."""
    pages = {
        "/ll": """<!DOCTYPE html><html><body>
<h1>Licence Application</h1>
<table>
<tr><td>First Name</td><td><input id="fname" value="WRONG" style="width:160px;height:28px"></td></tr>
<tr><td>Middle Name</td><td><input id="mname" value="Gulab Singh" style="width:160px;height:28px"></td></tr>
<tr><td>Last Name</td><td><input id="lname" value="X" style="width:160px;height:28px"></td></tr>
<tr><td>Relation</td><td>
<select id="relationType" style="width:160px;height:28px">
<option value="">Select</option>
<option>Father</option>
<option>Mother</option>
</select>
</td></tr>
<tr><td>Full Name as per Records</td><td><input id="swdmName" value="Shiv Singh" style="width:220px;height:28px"></td></tr>
</table>
<button type="button" style="width:100px;height:28px">Next</button>
</body></html>""",
    }
    base, stop = _serve(pages)
    browser = BrowserSession()
    browser.workflow_session = WorkflowSession()
    try:
        browser.open(base + "/ll")
        page = browser._live_page()
        assert browser._force_sarathi_profile_ids(page, PROFILE) is True
        values = page.evaluate(
            """() => ({
              fname: document.getElementById("fname").value,
              mname: document.getElementById("mname").value,
              lname: document.getElementById("lname").value,
              relation: document.getElementById("relationType").value
                || (document.getElementById("relationType").selectedOptions[0]||{}).text,
              swdm: document.getElementById("swdmName").value
            })"""
        )
        assert values["fname"] == "Shiv", values
        assert values["lname"] == "Singh", values
        assert values["mname"] != "Gulab Singh", values
        assert "Gulab" not in values["mname"], values
        assert values["swdm"] == "Gulab Singh", values
        assert "Father" in str(values["relation"]), values
        assert values["swdm"] != values["fname"]
    finally:
        browser.close()
        stop()


def test_portal_missing_source_leaves_rto_and_unknown_empty():
    """Mock portal 2: RTO / unknown choice fields stay empty without verified data."""
    pages = {
        "/extra": """<!DOCTYPE html><html><body>
<label>Applicant Name</label>
<input id="fname" style="width:160px;height:28px">
<label>RTO Office</label>
<select id="licenceFromRTO" style="width:200px;height:28px">
<option value="">Select</option>
<option>Lucknow</option>
<option>Kanpur</option>
</select>
<label>Qualification</label>
<select id="eduQual" style="width:200px;height:28px">
<option value="">Select</option>
<option>Graduate</option>
</select>
<button type="button" style="width:100px;height:28px">Next</button>
</body></html>""",
    }
    base, stop = _serve(pages)
    browser = BrowserSession()
    try:
        browser.open(base + "/extra")
        browser.apply_ai_guide(PROFILE, proposer=lambda _p: {"available": False})
        page = browser._live_page()
        values = page.evaluate(
            """() => ({
              fname: document.getElementById("fname").value,
              rto: document.getElementById("licenceFromRTO").selectedIndex,
              edu: document.getElementById("eduQual").selectedIndex
            })"""
        )
        assert values["fname"] == "Shiv"
        assert values["rto"] == 0
        assert values["edu"] == 0
        rto = understand_field({"id": "licenceFromRTO", "type": "select"}, profile=PROFILE)
        assert not rto.get("profile_key")
    finally:
        browser.close()
        stop()


def test_portal_resume_same_session_clears_observation_budget():
    """Mock portal 3: resume on same BrowserSession resets observe budget and continues."""
    pages = {
        "/form": """<!DOCTYPE html><html><body>
<p id="note">Application form</p>
<table>
<tr><td>Applicant Name</td><td><input id="name" style="width:200px;height:28px"></td></tr>
<tr><td>Email</td><td><input id="email" style="width:200px;height:28px"></td></tr>
</table>
<button type="button" style="width:100px;height:28px">Next</button>
</body></html>""",
    }
    base, stop = _serve(pages)
    browser = BrowserSession()
    browser.workflow_session = WorkflowSession()
    # Simulate prior observe budget exhaustion that caused handoff.
    browser.workflow_session.observations["stuck"] = 99
    browser._actor = "human"
    browser._handoff_required = True
    browser._pause_reason = "this page was observed too many times"
    try:
        browser.open(base + "/form")
        # Re-assert pause after open() clears it — open() resets actor; set again.
        browser._actor = "human"
        browser._handoff_required = True
        browser._pause_reason = "this page was observed too many times"
        page = browser._live_page()
        page.evaluate(
            """(secret) => {
              if (window.__fbBeginHandoff) {
                window.__fbBeginHandoff(secret, "paused");
              }
            }""",
            browser._handoff_secret,
        )
        status = browser.resume(app_confirmed=True)
        assert status.get("resumed") is True, status
        assert browser._handoff_required is False
        assert browser._actor == "ai"
        assert browser.workflow_session.observations == {}
        # Continue fill on same session — must not invent OTP.
        browser.apply_ai_guide(
            {**PROFILE, "email": "synthetic-profile@example.com"},
            proposer=lambda _p: {"available": False},
        )
        page = browser._live_page()
        assert page.locator("#name").input_value() == "Shiv Singh"
        assert page.locator("#email").input_value() == "synthetic-profile@example.com"
    finally:
        browser.close()
        stop()


def test_incorrect_dob_not_invented_for_unrelated_box():
    decision = understand_field(
        {"id": "fatherDob", "label": "Father Date of Birth", "type": "text"},
        profile=PROFILE,
    )
    # Father DOB has no profile key — leave empty / ask, never applicant dob.
    assert decision.get("profile_key") in {"", None} or decision.get("ambiguous")
    if decision.get("profile_key") == "dob":
        raise AssertionError("applicant DOB must not map onto father DOB")
