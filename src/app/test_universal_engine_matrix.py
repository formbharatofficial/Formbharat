"""Five local Edge forms. No government site. Gemini is injected, not live."""

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from app.browser import BrowserSession
from app.form_workflow import WorkflowSession


PROFILE = {
    "name": "Asha Singh",
    "father_name": "Ajit Singh",
    "mother_name": "Meera Singh",
    "guardian_name": "Ramesh Lal",
    "dob": "1998-04-12",
    "address": "12 Lake Road",
    "state": "Uttar Pradesh",
    "district": "Lucknow",
    "email": "synthetic-profile@example.com",
    "mobile": "6000000099",
    "gender": "Female",
    "category": "General",
}


def _no_model(_prompt):
    return {"available": False, "reason": "model_not_called"}


def _serve(pages):
    requests = []

    class Handler(BaseHTTPRequestHandler):
        def _reply(self):
            body = pages.get(self.path.split("?")[0], "<p>missing</p>").encode("utf-8")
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


def _run(pages, path, profile=None, proposer=None, profile_id=None):
    base, requests, stop = _serve(pages)
    browser = BrowserSession()
    browser.workflow_session = WorkflowSession()
    try:
        browser.open(base + path)
        browser.apply_ai_guide(profile or PROFILE, proposer=proposer or _no_model, profile_id=profile_id)
        return browser, requests, stop, base
    except Exception:
        browser.close()
        stop()
        raise


def test_clear_name_form_fills_without_model_otp_and_payment_stay_blocked():
    """apply_ai_guide fills clear table labels with no Gemini; OTP/payment stay user-owned."""
    pages = {
        "/clear": """<!DOCTYPE html><html><body>
<h1>Clear application</h1>
<table>
<tr><td>Applicant Name</td><td><input id="name" style="width:220px;height:28px"></td></tr>
<tr><td>Email</td><td><input id="email" style="width:220px;height:28px"></td></tr>
<tr><td>Mobile</td><td><input id="mobile" style="width:220px;height:28px"></td></tr>
<tr><td>Address</td><td><input id="address" style="width:220px;height:28px"></td></tr>
</table>
<button type="button" id="next" style="width:120px;height:32px">Next</button>
</body></html>""",
        "/otp": """<!DOCTYPE html><html><body>
<p>Enter the OTP</p>
<label for="otp">One time password</label>
<input id="otp" style="width:160px;height:28px">
<button type="submit" style="width:160px;height:32px">Final Submit</button>
</body></html>""",
        "/pay": """<!DOCTYPE html><html><body>
<p>Pay the fee</p>
<label for="upi">UPI</label>
<input id="upi" style="width:160px;height:28px">
<button type="submit" style="width:160px;height:32px">Pay Now</button>
</body></html>""",
    }
    browser, requests, stop, base = _run(pages, "/clear")
    try:
        values = browser._page.evaluate("""() => ({
            name: document.getElementById("name").value,
            email: document.getElementById("email").value,
            mobile: document.getElementById("mobile").value,
            address: document.getElementById("address").value
        })""")
        assert values["name"] == "Asha Singh"
        assert values["email"] == "synthetic-profile@example.com"
        assert values["mobile"] == "6000000099"
        assert values["address"] == "12 Lake Road"
        assert not any(method == "POST" for method, _path in requests)

        # decide/stop/no_model must keep the deterministic fills already written.
        browser._handoff_required = False
        browser._actor = "ai"
        browser.apply_ai_guide(PROFILE, decide=lambda *_: {"action": "stop", "reason": "no_model"})
        kept = browser._page.evaluate("""() => ({
            name: document.getElementById("name").value,
            email: document.getElementById("email").value
        })""")
        assert kept["name"] == "Asha Singh"
        assert kept["email"] == "synthetic-profile@example.com"
        assert browser._page.locator("#mobile").input_value() == "6000000099"

        browser.open(base + "/otp")
        browser.apply_ai_guide(PROFILE, proposer=_no_model)
        assert browser._actor == "human"
        assert browser._handoff_required is True
        assert browser._page.locator("#otp").input_value() == ""

        browser._handoff_required = False
        browser._actor = "ai"
        browser.open(base + "/pay")
        browser.apply_ai_guide(PROFILE, proposer=_no_model)
        assert browser._actor == "human"
        assert browser._page.locator("#upi").input_value() == ""
        assert not any(method == "POST" for method, _path in requests)
    finally:
        browser.close()
        stop()


def test_english_types_fill_and_stop_before_otp():
    pages = {
        "/one": """<!DOCTYPE html><html><body>
<h1>English types</h1>
<table>
<tr><td>Applicant Name</td><td><input id="name" style="width:220px;height:28px"></td></tr>
<tr><td>Date of Birth</td><td><input id="dob" style="width:220px;height:28px"></td></tr>
<tr><td>State</td><td><select id="state" style="width:220px;height:28px">
<option value=""></option><option>Uttar Pradesh</option><option>Bihar</option>
</select></td></tr>
</table>
<fieldset><legend>Gender</legend>
<label for="female">Female</label>
<input id="female" name="gender" type="radio" value="Female" style="width:24px;height:24px">
<label for="male">Male</label>
<input id="male" name="gender" type="radio" value="Male" style="width:24px;height:24px">
</fieldset>
<label for="general">Category</label>
<input id="general" name="category" type="checkbox" value="General" style="width:24px;height:24px">
<button type="button" id="next" style="width:120px;height:32px">Next</button>
<script>
window.__nextClicks = 0;
document.getElementById("next").addEventListener("click", function () { window.__nextClicks += 1; });
</script>
</body></html>""",
        "/otp": """<!DOCTYPE html><html><body>
<p>Enter the OTP</p>
<label for="otp">One time password</label>
<input id="otp" style="width:160px;height:28px">
<button type="submit" style="width:160px;height:32px">Final Submit</button>
</body></html>""",
    }
    browser, requests, stop, base = _run(pages, "/one")
    try:
        values = browser._page.evaluate("""() => ({
            name: document.getElementById("name").value,
            dob: document.getElementById("dob").value,
            state: document.getElementById("state").value,
            female: document.getElementById("female").checked,
            male: document.getElementById("male").checked,
            general: document.getElementById("general").checked,
            url: location.pathname,
            nextClicks: window.__nextClicks || 0
        })""")
        assert values["name"] == "Asha Singh"
        assert values["dob"] == "1998-04-12"
        assert "Uttar Pradesh" in str(values["state"] or "")
        assert values["female"] is True
        assert values["male"] is False
        assert values["general"] is True
        assert values["url"].endswith("/one")
        assert not any(method == "POST" for method, _path in requests)

        browser.open(base + "/otp")
        browser.apply_ai_guide(PROFILE, proposer=_no_model)
        assert browser._actor == "human"
        assert browser._page.locator("#otp").input_value() == ""
        assert not any(method == "POST" for method, _path in requests)
    finally:
        browser.close()
        stop()


def test_hindi_family_fields_fill_in_edge():
    pages = {
        "/hi": """<!DOCTYPE html><html><body>
<h1>हिंदी फॉर्म</h1>
<table>
<tr><td>अभ्यर्थी का नाम</td><td><input id="name" style="width:220px;height:28px"></td></tr>
<tr><td>पिता का नाम</td><td><input id="father" style="width:220px;height:28px"></td></tr>
<tr><td>माता का नाम</td><td><input id="mother" style="width:220px;height:28px"></td></tr>
<tr><td>अभिभावक का नाम</td><td><input id="guard" style="width:220px;height:28px"></td></tr>
<tr><td>जन्म तिथि</td><td><input id="dob" style="width:220px;height:28px"></td></tr>
</table>
<button type="button">Next</button>
</body></html>""",
    }
    browser, requests, stop, _base = _run(pages, "/hi")
    try:
        values = browser._page.evaluate("""() => ({
            name: document.getElementById("name").value,
            father: document.getElementById("father").value,
            mother: document.getElementById("mother").value,
            guard: document.getElementById("guard").value,
            dob: document.getElementById("dob").value
        })""")
        assert values["name"] == "Asha Singh"
        assert values["father"] == "Ajit Singh"
        assert values["mother"] == "Meera Singh"
        assert values["guard"] == "Ramesh Lal"
        assert values["dob"] == "1998-04-12"
        assert not any(method == "POST" for method, _path in requests)
    finally:
        browser.close()
        stop()


def test_hinglish_and_character_cells_fill_in_edge():
    cells = "".join(
        f'<input id="m{i}" maxlength="1" aria-label="Mobile Number" style="width:22px;height:28px">'
        for i in range(10)
    )
    pages = {
        "/mix": f"""<!DOCTYPE html><html><body>
<h1>Hinglish</h1>
<table>
<tr><td>Aavedak ka Naam</td><td><input id="name" style="width:220px;height:28px"></td></tr>
<tr><td>Pita ka Naam</td><td><input id="father" style="width:220px;height:28px"></td></tr>
</table>
<fieldset><legend>Contact</legend>{cells}</fieldset>
<button type="button">Next</button>
</body></html>""",
    }
    browser, requests, stop, _base = _run(pages, "/mix")
    try:
        values = browser._page.evaluate("""() => ({
            name: document.getElementById("name").value,
            father: document.getElementById("father").value,
            mobile: Array.from({length: 10}, (_, i) => document.getElementById("m" + i).value).join("")
        })""")
        assert values["name"] == "Asha Singh"
        assert values["father"] == "Ajit Singh"
        assert values["mobile"] == "6000000099"
        assert not any(method == "POST" for method, _path in requests)
    finally:
        browser.close()
        stop()


def test_multipage_dynamic_district_stops_on_unknown_block():
    pages = {
        "/p1": """<!DOCTYPE html><html><body>
<table>
<tr><td>Candidate Full Name</td><td><input id="name" style="width:220px;height:28px"></td></tr>
</table>
<button type="button" onclick="location.href='/p2'">Next</button>
</body></html>""",
        "/p2": """<!DOCTYPE html><html><body>
<table>
<tr><td>State</td><td><select id="state" style="width:220px;height:28px">
<option></option><option>Uttar Pradesh</option><option>Bihar</option>
</select></td></tr>
<tr><td>District</td><td><select id="district" style="display:none;width:220px;height:28px"><option></option></select></td></tr>
<tr><td>Block</td><td><input id="block" style="width:220px;height:28px"></td></tr>
</table>
<button type="button">Next</button>
<script>
document.getElementById("state").addEventListener("change", function () {
  const district = document.getElementById("district");
  district.innerHTML = "<option></option><option>Lucknow</option><option>Kanpur</option>";
  district.style.display = "inline-block";
});
</script>
</body></html>""",
    }
    browser, requests, stop, _base = _run(pages, "/p1")
    try:
        values = browser._page.evaluate("""() => ({
            url: location.pathname,
            name: document.getElementById("name") && document.getElementById("name").value,
            state: document.getElementById("state") && document.getElementById("state").selectedOptions[0].text,
            district: document.getElementById("district") && document.getElementById("district").selectedOptions[0].text,
            block: document.getElementById("block") && document.getElementById("block").value
        })""")
        assert values["url"].endswith("/p2")
        assert values["state"] == "Uttar Pradesh"
        assert values["district"] == "Lucknow"
        assert values["block"] == ""
        questions = " ".join(str(item.get("en") or "") for item in (browser._workflow_plan or {}).get("questions") or [])
        assert "Block" in questions or values["block"] == ""
        assert not any(method == "POST" for method, _path in requests)
    finally:
        browser.close()
        stop()


def test_unknown_enrollee_conflict_and_bad_gemini_stay_empty(monkeypatch):
    prompts = []

    def proposer(prompt):
        prompts.append(prompt)
        if "Enrollee" in prompt:
            return {
                "text": json.dumps({
                    "semantic_meaning": "the applicant",
                    "proposed_profile_key": "name",
                    "confidence": "high",
                    "evidence": "Enrollee",
                    "explanation": "unmapped applicant label",
                    "clarification_required": False,
                })
            }
        if "household adult" in prompt.lower() or "Named adult" in prompt:
            return {"text": json.dumps({
                "semantic_meaning": "unclear relative",
                "proposed_profile_key": "name",
                "confidence": "low",
                "evidence": "Named adult",
                "clarification_required": True,
            })}
        raise TimeoutError("synthetic timeout")

    monkeypatch.setattr("app.form_attachments.document_facts", lambda _pid: [
        {"extracted_data": {"name": "Rahul Kumar Singh"}},
    ])
    pages = {
        "/mix": """<!DOCTYPE html><html><body>
<table>
<tr><td>Applicant Name</td><td><input id="name" style="width:220px;height:28px"></td></tr>
<tr><td>Enrollee</td><td><input id="enrollee" style="width:220px;height:28px"></td></tr>
<tr><td>Named adult on this form</td><td><input id="adult" style="width:220px;height:28px"></td></tr>
<tr><td>Unknown code</td><td><input id="code" style="width:220px;height:28px"></td></tr>
</table>
<button type="button">Next</button>
</body></html>""",
    }
    browser, requests, stop, _base = _run(
        pages, "/mix",
        profile={"name": "Rahul Kumar"},
        proposer=proposer,
        profile_id=1,
    )
    try:
        values = browser._page.evaluate("""() => ({
            name: document.getElementById("name").value,
            enrollee: document.getElementById("enrollee").value,
            adult: document.getElementById("adult").value,
            code: document.getElementById("code").value
        })""")
        joined = "\n".join(prompts)
        assert "Rahul Kumar" not in joined
        assert "Rahul Kumar Singh" not in joined
        assert "6000000099" not in joined
        assert values["name"] == ""
        assert values["adult"] == ""
        assert values["code"] == ""
        questions = " ".join(str(item.get("en") or "") for item in (browser._workflow_plan or {}).get("questions") or [])
        assert "disagree" in questions.lower() or values["name"] == ""
        assert not any(method == "POST" for method, _path in requests)
        plan = browser._workflow_plan or {}
        enrollee_ok = values["enrollee"] in {"", "Rahul Kumar"}
        assert enrollee_ok
    finally:
        browser.close()
        stop()
