"""Point 5: bilingual fields, dependent dropdowns, and page changes in Edge."""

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
}

PAGE_ONE = """<!DOCTYPE html>
<html><body>
<h1>Applicant</h1>
<label for="en">Applicant Name</label><input id="en" style="width:220px;height:28px">
<label for="hi">आवेदक का नाम</label><input id="hi" style="width:220px;height:28px">
<label for="cand">अभ्यर्थी का नाम</label><input id="cand" style="width:220px;height:28px">
<label for="hope">उम्मीदवार का नाम</label><input id="hope" style="width:220px;height:28px">
<label for="hing">Aavedak ka Naam</label><input id="hing" style="width:220px;height:28px">
<label for="abh">Abhyarthi ka Naam</label><input id="abh" style="width:220px;height:28px">
<button type="button" id="next" style="width:120px;height:32px" onclick="location.href='/people'">Next</button>
<script>
["en","hi","cand","hope","hing","abh"].forEach(function (id) {
  document.getElementById(id).addEventListener("change", function (event) {
    sessionStorage.setItem("p1-" + id, event.target.value);
  });
});
</script>
</body></html>
"""

PAGE_TWO = """<!DOCTYPE html>
<html><body>
<h1>Family</h1>
<label for="father">पिता का नाम</label><input id="father" style="width:220px;height:28px">
<label for="father_full">पिता का पूरा नाम</label><input id="father_full" style="width:220px;height:28px">
<label for="pita">Pita ka Naam</label><input id="pita" style="width:220px;height:28px">
<label for="mother">माता का नाम</label><input id="mother" style="width:220px;height:28px">
<label for="mata">Mata ka Naam</label><input id="mata" style="width:220px;height:28px">
<label for="guard">अभिभावक का नाम</label><input id="guard" style="width:220px;height:28px">
<label for="sanrak">संरक्षक का नाम</label><input id="sanrak" style="width:220px;height:28px">
<label for="birth">जन्म तिथि</label><input id="birth" style="width:220px;height:28px">
<label for="janm">Janm Tithi</label><input id="janm" style="width:220px;height:28px">
<label for="pata">पता</label><input id="pata" style="width:220px;height:28px">
<label for="nivas">निवास स्थान</label><input id="nivas" style="width:220px;height:28px">
<button type="button" id="next" style="width:120px;height:32px" onclick="location.href='/choices'">Next</button>
<script>
["father","father_full","pita","mother","mata","guard","sanrak","birth","janm","pata","nivas"].forEach(function (id) {
  document.getElementById(id).addEventListener("change", function (event) {
    sessionStorage.setItem("p2-" + id, event.target.value);
  });
});
</script>
</body></html>
"""

PAGE_THREE = """<!DOCTYPE html>
<html><body>
<h1>Place</h1>
<label for="kept">Applicant Name</label>
<input id="kept" value="Asha Singh" style="width:220px;height:28px">
<label for="state">State</label>
<select id="state" style="width:220px;height:28px">
<option value=""></option>
<option value="up">Uttar Pradesh</option>
<option value="br">Bihar</option>
</select>
<label for="district">District</label>
<select id="district" style="display:none;width:220px;height:28px"><option value=""></option></select>
<label for="block">Block</label>
<select id="block" style="display:none;width:220px;height:28px"><option value=""></option></select>
<label for="ward">Ward</label>
<input id="ward" style="display:none;width:220px;height:28px">
<button type="button" id="next" style="width:120px;height:32px">Next</button>
<script>
window.__nextClicks = 0;
document.getElementById("next").addEventListener("click", function () { window.__nextClicks += 1; });
var state = document.getElementById("state");
var district = document.getElementById("district");
var block = document.getElementById("block");
var ward = document.getElementById("ward");
state.addEventListener("change", function () {
  if (state.value !== "up") return;
  setTimeout(function () {
    district.style.display = "inline-block";
    district.innerHTML = "<option value=''></option><option>Lucknow</option><option>Kanpur</option>";
    block.style.display = "inline-block";
    block.innerHTML = "<option value=''></option><option>Alpha</option><option>Beta</option>";
    ward.style.display = "inline-block";
    var stale = document.getElementById("old_note");
    if (stale) stale.remove();
  }, 80);
});
district.addEventListener("change", function () {
  setTimeout(function () {
    block.innerHTML = "<option value=''></option><option>Alpha</option><option>Beta</option>";
  }, 80);
});
</script>
<span id="old_note"></span>
</body></html>
"""

REVIEW = """<!DOCTYPE html>
<html><body>
<h1>Review</h1>
<p>Check these details before a person continues.</p>
<button type="submit" id="send" style="width:120px;height:32px">Submit</button>
<script>
window.__sendClicks = 0;
document.getElementById("send").addEventListener("click", function () { window.__sendClicks += 1; });
</script>
</body></html>
"""

UNSAFE = """<!DOCTYPE html>
<html><body>
<h1>Unclear</h1>
<label for="applicant">Applicant Name</label><input id="applicant" style="width:220px;height:28px">
<label for="both">Father's/Mother's Name</label><input id="both" style="width:220px;height:28px">
<label for="guard">Guardian Name</label><input id="guard" style="width:220px;height:28px">
<label for="spouse">पति का नाम</label><input id="spouse" style="width:220px;height:28px">
<label for="stay">स्थायी पता</label><input id="stay" style="width:220px;height:28px">
<label for="only">Janm</label><input id="only" style="width:220px;height:28px">
<label for="one">Details</label><input id="one" style="width:220px;height:28px">
<label for="two">Details</label><input id="two" style="width:220px;height:28px">
<label for="state">State</label>
<select id="state" style="width:220px;height:28px"><option value=""></option><option>Bihar</option></select>
<label for="district">District</label>
<select id="district" style="width:220px;height:28px"><option value=""></option></select>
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
        "/language": PAGE_ONE,
        "/people": PAGE_TWO,
        "/choices": PAGE_THREE,
        "/review": REVIEW,
        "/unsafe": UNSAFE,
    }

    class Handler(BaseHTTPRequestHandler):
        def _send(self, body):
            data = body.encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self):
            path = self.path.split("?")[0]
            requests.append(("GET", path))
            self._send(pages.get(path, "<p>missing</p>"))

        def do_POST(self):
            length = int(self.headers.get("Content-Length") or 0)
            if length:
                self.rfile.read(length)
            requests.append(("POST", self.path.split("?")[0]))
            self._send("<p>posted</p>")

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


def test_bilingual_pages_dropdowns_and_unclear_fields_in_edge():
    profile = dict(PROFILE)
    base, requests, stop = _serve()
    browser = BrowserSession()
    try:
        browser.workflow_session = WorkflowSession()
        browser.open(base + "/language")
        browser.apply_ai_guide(profile)
        assert browser._page.url.endswith("/choices")
        stored = browser._page.evaluate(
            """() => ({
                en: sessionStorage.getItem("p1-en"),
                hi: sessionStorage.getItem("p1-hi"),
                cand: sessionStorage.getItem("p1-cand"),
                hope: sessionStorage.getItem("p1-hope"),
                hing: sessionStorage.getItem("p1-hing"),
                abh: sessionStorage.getItem("p1-abh"),
                father: sessionStorage.getItem("p2-father"),
                fatherFull: sessionStorage.getItem("p2-father_full"),
                pita: sessionStorage.getItem("p2-pita"),
                mother: sessionStorage.getItem("p2-mother"),
                mata: sessionStorage.getItem("p2-mata"),
                guard: sessionStorage.getItem("p2-guard"),
                sanrak: sessionStorage.getItem("p2-sanrak"),
                birth: sessionStorage.getItem("p2-birth"),
                janm: sessionStorage.getItem("p2-janm"),
                pata: sessionStorage.getItem("p2-pata"),
                nivas: sessionStorage.getItem("p2-nivas")
            })"""
        )
        assert stored["en"] == stored["hi"] == stored["cand"] == stored["hope"] == stored["hing"] == stored["abh"] == "Asha Singh"
        assert stored["father"] == stored["fatherFull"] == stored["pita"] == "Ajit Singh"
        assert stored["mother"] == stored["mata"] == "Meera Singh"
        assert stored["guard"] == stored["sanrak"] == "Ramesh Lal"
        assert stored["birth"] == stored["janm"] == "1998-04-12"
        assert stored["pata"] == stored["nivas"] == "12 Lake Road"
        choices = browser._page.evaluate(
            """() => ({
                kept: document.getElementById("kept").value,
                state: document.getElementById("state").selectedOptions[0].text,
                district: document.getElementById("district").selectedOptions[0].text,
                block: document.getElementById("block").value,
                ward: document.getElementById("ward").value,
                old: document.getElementById("old_note"),
                nextClicks: window.__nextClicks || 0
            })"""
        )
        assert choices["kept"] == "Asha Singh"
        assert choices["state"] == "Uttar Pradesh"
        assert choices["district"] == "Lucknow"
        assert choices["block"] == ""
        assert choices["ward"] == ""
        assert choices["old"] is None
        assert choices["nextClicks"] == 0
        questions = " ".join(str(item.get("en") or "") for item in (browser._workflow_plan or {}).get("questions") or [])
        assert "Ward" in questions or "Block" in questions

        browser.workflow_session = WorkflowSession()
        browser.open(base + "/review")
        browser.apply_ai_guide(profile)
        assert browser._page.evaluate("() => window.__sendClicks || 0") == 0

        no_guardian = dict(profile)
        no_guardian.pop("guardian_name")
        browser.workflow_session = WorkflowSession()
        browser.open(base + "/unsafe")
        browser.apply_ai_guide(no_guardian)
        unsafe = browser._page.evaluate(
            """() => ({
                applicant: document.getElementById("applicant").value,
                both: document.getElementById("both").value,
                guard: document.getElementById("guard").value,
                spouse: document.getElementById("spouse").value,
                stay: document.getElementById("stay").value,
                only: document.getElementById("only").value,
                one: document.getElementById("one").value,
                two: document.getElementById("two").value,
                state: document.getElementById("state").value,
                district: document.getElementById("district").value,
                nextClicks: window.__nextClicks || 0
            })"""
        )
        assert unsafe["applicant"] == "Asha Singh"
        assert unsafe["both"] == ""
        assert unsafe["guard"] == ""
        assert unsafe["spouse"] == ""
        assert unsafe["stay"] == ""
        assert unsafe["only"] == ""
        assert unsafe["one"] == ""
        assert unsafe["two"] == ""
        assert unsafe["state"] == ""
        assert unsafe["district"] == ""
        assert unsafe["nextClicks"] == 0
        assert profile == PROFILE
        assert not any(method == "POST" for method, _path in requests)
    finally:
        browser.close()
        stop()
