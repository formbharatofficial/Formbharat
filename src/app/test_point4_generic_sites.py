"""Point 4: one generic agent, three local site types, headed Edge."""

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from app.browser import BrowserSession
from app.form_workflow import WorkflowSession
from app.generic_executor import choose_page, step


PROFILE = {
    "name": "Asha Singh",
    "father_name": "Ajit Singh",
    "mother_name": "Meera Singh",
    "dob": "1998-04-12",
    "address": "12 Lake Road",
    "mobile": "9000000000",
    "category": "General",
    "gender": "Female",
    "tenth_percentage": "88",
}

RECRUITMENT = """<!DOCTYPE html>
<html><body>
<h1>Recruitment application</h1>
<table>
<tr><td><label for="applicant">Applicant Name</label></td>
<td><input id="applicant" name="reg_applicant" value="Asha Singh" style="width:240px;height:28px"></td></tr>
<tr><td><label for="father">Father's Name</label></td>
<td><input id="father" name="reg_father" style="width:240px;height:28px"></td></tr>
<tr><td><label for="birth">Date of Birth</label></td>
<td><input id="birth" name="reg_birth" style="width:240px;height:28px"></td></tr>
<tr><td><label for="gender">Gender</label></td>
<td><select id="gender" name="reg_gender" style="width:240px;height:28px">
<option value=""></option><option>Female</option><option>Male</option></select></td></tr>
<tr><td><label for="category">Category</label></td>
<td><input id="category" name="reg_category" style="width:240px;height:28px"></td></tr>
<tr><td><label for="address">Address</label></td>
<td><input id="address" name="reg_address" style="width:240px;height:28px"></td></tr>
<tr><td><label for="qualification">Educational Qualification</label></td>
<td><input id="qualification" name="reg_qualification" style="width:240px;height:28px"></td></tr>
<tr><td><label for="photo">Photograph</label></td>
<td><input id="photo" name="reg_photo" type="file" style="width:240px;height:28px"></td></tr>
<tr><td><label for="sign">Signature</label></td>
<td><input id="sign" name="reg_sign" type="file" style="width:240px;height:28px"></td></tr>
</table>
<button type="button" id="next" style="width:120px;height:32px">Next</button>
<script>
window.__nextClicks = 0;
document.getElementById("next").addEventListener("click", function () { window.__nextClicks += 1; });
</script>
</body></html>
"""

GENERAL = """<!DOCTYPE html>
<html><body>
<h1>General request</h1>
<section>
<label for="b_name">Full Name</label>
<input id="b_name" name="person_full" style="width:240px;height:28px">
<label for="b_address">Residential Address</label>
<input id="b_address" name="person_residence" style="width:240px;height:28px">
<label for="b_category">Social Category</label>
<input id="b_category" name="person_group" style="width:240px;height:28px">
</section>
<button type="button" id="next" style="width:120px;height:32px" onclick="location.href='/general/step-2'">Next</button>
<script>
["b_name", "b_address", "b_category"].forEach(function (id) {
  document.getElementById(id).addEventListener("change", function (event) {
    sessionStorage.setItem(id, event.target.value);
  });
});
</script>
</body></html>
"""

GENERAL_STEP = """<!DOCTYPE html>
<html><body>
<h1>Declaration</h1>
<p>This later step is a declaration and stays with the person.</p>
<label for="contact">Contact Number</label>
<input id="contact" name="request_contact" style="width:240px;height:28px">
<label for="purpose">Purpose</label>
<input id="purpose" name="request_purpose" style="width:240px;height:28px">
<label for="experience">Experience</label>
<input id="experience" name="request_experience" style="width:240px;height:28px">
<label for="agree">I agree</label>
<input id="agree" name="request_agree" type="checkbox" style="width:24px;height:24px">
</body></html>
"""

ADMISSION = """<!DOCTYPE html>
<html><body>
<h1>Admission form</h1>
<section>
<h2>Student</h2>
<label for="student">Student Name</label>
<input id="student" name="edu_student" style="width:240px;height:28px">
<label for="mother">Mother's Name</label>
<input id="mother" name="edu_mother" style="width:240px;height:28px">
<label for="either">Father's/Mother's Name</label>
<input id="either" name="edu_either" style="width:240px;height:28px">
<label for="birth">Date of Birth</label>
<input id="birth" name="edu_birth" style="width:240px;height:28px">
</section>
<section>
<h2>Study</h2>
<label for="school">School or College</label>
<input id="school" name="edu_school" style="width:240px;height:28px">
<label for="qualification">Qualification</label>
<input id="qualification" name="edu_qualification" style="width:240px;height:28px">
<label for="year">Passing Year</label>
<input id="year" name="edu_year" style="width:240px;height:28px">
<label for="marks">Marks or Percentage</label>
<input id="marks" name="edu_marks" style="width:240px;height:28px">
<label for="course">Course</label>
<select id="course" name="edu_course" style="width:240px;height:28px">
<option value=""></option><option>Science</option><option>Arts</option></select>
<label for="address">Address</label>
<input id="address" name="edu_address" style="width:240px;height:28px">
</section>
<button type="button" id="next" style="width:120px;height:32px">Next</button>
<script>
window.__nextClicks = 0;
document.getElementById("next").addEventListener("click", function () { window.__nextClicks += 1; });
</script>
</body></html>
"""

UNKNOWN = """<!DOCTYPE html>
<html><body>
<h1>Custom registry</h1>
<label for="widget">Widget Code</label>
<input id="widget" name="zz_widget" style="width:240px;height:28px">
<label for="both">Father's/Mother's Name</label>
<input id="both" name="zz_both" style="width:240px;height:28px">
<label for="split">Permanent Correspondence Address</label>
<input id="split" name="zz_split" style="width:240px;height:28px">
<label for="papers">Photograph Signature</label>
<input id="papers" name="zz_papers" type="file" style="width:240px;height:28px">
<label for="pref">Preference</label>
<select id="pref" name="zz_pref" style="width:240px;height:28px"></select>
<button type="button" id="next" style="width:120px;height:32px">Next</button>
<script>
window.__nextClicks = 0;
document.getElementById("next").addEventListener("click", function () { window.__nextClicks += 1; });
</script>
</body></html>
"""


def _serve():
    requests = []
    pages = {
        "/recruitment": RECRUITMENT,
        "/general": GENERAL,
        "/general/step-2": GENERAL_STEP,
        "/admission": ADMISSION,
        "/unknown": UNKNOWN,
    }

    class Handler(BaseHTTPRequestHandler):
        def _send(self, status, body):
            data = body.encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self):
            path = self.path.split("?")[0]
            requests.append(("GET", path))
            self._send(200, pages.get(path, "<p>missing</p>"))

        def do_POST(self):
            length = int(self.headers.get("Content-Length") or 0)
            if length:
                self.rfile.read(length)
            requests.append(("POST", self.path.split("?")[0]))
            self._send(200, "<p>posted</p>")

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


def _read(browser, fields):
    return browser._page.evaluate(
        """(fields) => {
            const out = {nextClicks: window.__nextClicks || 0, files: {}};
            fields.forEach((id) => {
                const node = document.getElementById(id);
                if (!node) { out[id] = null; return; }
                if ((node.getAttribute("type") || "").toLowerCase() === "file") {
                    out.files[id] = node.files ? node.files.length : 0;
                    out[id] = "";
                    return;
                }
                if ((node.getAttribute("type") || "").toLowerCase() === "checkbox") {
                    out[id] = node.checked;
                    return;
                }
                out[id] = node.value || "";
            });
            return out;
        }""",
        fields,
    )


def _questions(browser):
    plan = browser._workflow_plan or {}
    return " ".join(str(item.get("en") or "") for item in plan.get("questions") or [])


def _run(browser, url, profile):
    browser.workflow_session = WorkflowSession()
    browser.open(url)
    assert str(browser.url).lower().startswith("http://")
    browser.apply_ai_guide(profile)
    return _questions(browser)


def test_generic_agent_does_not_prefer_a_learner_site():
    current = "http://127.0.0.1/recruitment"
    chosen = choose_page(
        [current, "http://sarathi.example/form"],
        current=current,
        learner=False,
    )
    assert chosen == current


def test_three_local_sites_use_the_same_generic_agent():
    profile = dict(PROFILE)
    base, requests, stop = _serve()
    browser = BrowserSession()
    try:
        recruitment_questions = _run(browser, base + "/recruitment", profile)
        recruitment = _read(
            browser,
            ["applicant", "father", "birth", "gender", "category", "address", "qualification", "photo", "sign"],
        )
        assert recruitment["applicant"] == "Asha Singh"
        assert recruitment["father"] == "Ajit Singh"
        assert recruitment["birth"] == "1998-04-12"
        assert recruitment["category"] == "General"
        assert recruitment["address"] == "12 Lake Road"
        assert recruitment["gender"] == "Female"
        assert recruitment["qualification"] == ""
        assert recruitment["files"] == {"photo": 0, "sign": 0}
        assert recruitment["nextClicks"] == 0
        assert "Educational Qualification" in recruitment_questions
        assert "88" not in json.dumps(recruitment)

        _run(browser, base + "/general", profile)
        assert browser._page.url.endswith("/general/step-2")
        stored = browser._page.evaluate(
            """() => ({
                name: sessionStorage.getItem("b_name"),
                address: sessionStorage.getItem("b_address"),
                category: sessionStorage.getItem("b_category")
            })"""
        )
        later = _read(browser, ["contact", "purpose", "experience", "agree"])
        assert stored == {
            "name": "Asha Singh",
            "address": "12 Lake Road",
            "category": "General",
        }
        assert later["contact"] == ""
        assert later["purpose"] == ""
        assert later["experience"] == ""
        assert later["agree"] is False
        assert browser._actor == "human"

        admission_questions = _run(browser, base + "/admission", profile)
        admission = _read(
            browser,
            ["student", "mother", "either", "birth", "school", "qualification", "year", "marks", "course", "address"],
        )
        assert admission["student"] == "Asha Singh"
        assert admission["mother"] == "Meera Singh"
        assert admission["either"] == ""
        assert admission["birth"] == "1998-04-12"
        assert admission["address"] == "12 Lake Road"
        assert admission["school"] == ""
        assert admission["qualification"] == ""
        assert admission["year"] == ""
        assert admission["marks"] == ""
        assert admission["course"] == ""
        assert admission["nextClicks"] == 0
        assert "Father's/Mother's Name" in admission_questions
        assert "Passing Year" in admission_questions
        assert "Course" in admission_questions

        unknown_questions = _run(browser, base + "/unknown", profile)
        unknown = _read(browser, ["widget", "both", "split", "papers", "pref"])
        assert unknown["widget"] == ""
        assert unknown["both"] == ""
        assert unknown["split"] == ""
        assert unknown["pref"] == ""
        assert unknown["files"]["papers"] == 0
        assert unknown["nextClicks"] == 0
        assert "Widget Code" in unknown_questions
        assert "Asha Singh" not in json.dumps({key: unknown[key] for key in ("widget", "both", "split", "pref")})
        assert profile == PROFILE
        assert not any(method == "POST" for method, _path in requests)

        observed = step(
            {
                "url": base + "/unknown",
                "fields": [{"id": "widget", "label": "Widget Code", "kind": "input", "type": "text"}],
                "controls": [],
                "evidence": {"read": True, "protected": False, "final": False, "sensitive_inputs": False, "page_text": ""},
            },
            profile,
            session=WorkflowSession(),
        )
        assert observed["plan"]["fills"] == []
        assert observed["actions"] == [] or all(item.get("action") != "type" for item in observed["actions"])
    finally:
        browser.close()
        stop()
