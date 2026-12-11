"""Audit tests for the Sarathi Learner Licence path. Local pages only.

The owner's Generate OTP control is the English label. These tests use that
label. They do not call a government site and they do not record OTP values.
"""

import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs

from app.safety_controller import ActionGateway, network_decision

PROFILE = {
    "name": "Shiv Kumar Singh",
    "father_name": "Ram Prasad Singh",
    "dob": "1994-04-13",
    "gender": "Male",
    "mobile": "9876543210",
    "email": "shiv.singh@example.com",
    "address": "12 Civil Lines Fatehpur",
    "state": "Uttar Pradesh",
    "district": "Fatehpur",
    "pincode": "212601",
    "other_qualification": "Graduate",
}


def _serve(handler):
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server


def _option(value, label, selected=False):
    mark = " selected" if selected else ""
    return f'<option value="{value}"{mark}>{label}</option>'


def _ll_page(state="", district="", ambiguous=False):
    state_html = "".join(
        _option(value, label, state == value)
        for value, label in (("", "Select"), ("UP", "Uttar Pradesh"), ("MH", "Maharashtra"))
    )
    districts = (("", "Select"), ("FTP", "Fatehpur"), ("STP", "Sitapur")) if state == "UP" else (("", "Select"),)
    district_html = "".join(
        _option(value, label, district == value) for value, label in districts
    )
    if ambiguous:
        rto_html = _option("", "Select", True) + _option("1", "RTO Fatehpur") + _option("2", "ARTO Fatehpur")
        qual_html = _option("", "Select", True) + _option("UG", "Under Graduate") + _option("PG", "Post Graduate")
    elif district == "FTP":
        rto_html = _option("", "Select") + _option("1", "RTO Fatehpur") + _option("2", "RTO Kanpur")
        qual_html = _option("", "Select") + _option("G", "Graduate") + _option("12", "12th")
    else:
        rto_html = _option("", "Select", True)
        qual_html = _option("", "Select") + _option("G", "Graduate") + _option("12", "12th")
    return f"""<!DOCTYPE html><html><body>
<h1>Application for Learner's Licence</h1>
<form method="post" action="/sarathiservice/llForm.do">
  <label for="presState">State</label>
  <select id="presState" name="presState" onchange="this.form.submit()">{state_html}</select>
  <label for="presDistrict">District</label>
  <select id="presDistrict" name="presDistrict" onchange="this.form.submit()">{district_html}</select>
  <label for="licenceFromRTO">RTO</label>
  <select id="licenceFromRTO" name="licenceFromRTO">{rto_html}</select>
  <label for="eduQual">Qualification</label>
  <select id="eduQual" name="eduQual">{qual_html}</select>
  <label for="fname">First Name</label><input id="fname" name="fname">
  <label for="mname">Middle Name</label><input id="mname" name="mname">
  <label for="lname">Last Name</label><input id="lname" name="lname">
  <label for="swdfName">Relative first</label><input id="swdfName" name="swdfName">
  <label for="swdmMname">Relative middle</label><input id="swdmMname" name="swdmMname">
  <label for="swdlName">Relative last</label><input id="swdlName" name="swdlName">
  <label for="swdmName">Full Name as per Records</label><input id="swdmName" name="swdmName">
  <label for="dateOfBirth">Date of Birth</label><input id="dateOfBirth" name="dateOfBirth">
  <input id="gender1" name="gender" type="radio" value="male"><label for="gender1">Male</label>
  <input id="gender2" name="gender" type="radio" value="female"><label for="gender2">Female</label>
  <label for="mobileNumber">Mobile</label><input id="mobileNumber" name="mobileNumber">
  <label for="emailId">Email</label><input id="emailId" name="emailId" type="email">
  <label for="presHouseNo">House No</label><input id="presHouseNo" name="presHouseNo">
  <label for="presStreet">Street</label><input id="presStreet" name="presStreet">
  <label for="presLocation">Location</label><input id="presLocation" name="presLocation">
  <label for="presPinCode">PIN</label><input id="presPinCode" name="presPinCode">
</form>
</body></html>"""


_OTP_PAGE = """<!DOCTYPE html><html><body>
<p>Contactless eKYC</p>
<label for="entcaptxt">Enter Captcha Here</label>
<input id="entcaptxt" name="entcaptxt" placeholder="Enter Captcha Here">
<input type="button" id="gen" value="Generate OTP">
<div class="blockUI" style="position:fixed;top:0;left:0">Loading...</div>
<script>
window.sessionOk = true;
window.jQuery = {
  unblockUI: function () { window.sessionOk = false; window.portalReset = true; }
};
function generateOTP() {
  if (!window.sessionOk) { window.skippedBecauseReset = true; return; }
  var xhr = new XMLHttpRequest();
  xhr.open("POST", "/sarathiservice/eKycOTPAuth.do");
  xhr.send("step=human");
}
document.getElementById("gen").addEventListener("click", generateOTP);
</script>
</body></html>"""


class _Portal(BaseHTTPRequestHandler):
    seen = []
    human_cookie = []

    def _read_body(self):
        length = int(self.headers.get("Content-Length") or 0)
        if length:
            return self.rfile.read(length)
        return b""

    def _send(self, body):
        payload = body.encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def do_GET(self):
        path = self.path.split("?")[0]
        type(self).seen.append(("GET", path))
        if path == "/otp":
            self._send(_OTP_PAGE)
            return
        if path == "/sarathiservice/stateSelection.do":
            self._send(
                """<!DOCTYPE html><html><body>
                <form method="post" action="/sarathiservice/stateSelectBean.do">
                  <label for="stfNameId">Select State</label>
                  <select id="stfNameId" name="stName" onchange="this.form.submit()">
                    <option value="">--Select State--</option>
                    <option value="UP">Uttar Pradesh</option>
                    <option value="MH">Maharashtra</option>
                  </select>
                </form></body></html>"""
            )
            return
        if path == "/sarathiservice/llForm.do":
            self._send(_ll_page())
            return
        if path == "/ambiguous":
            self._send(_ll_page(state="UP", district="FTP", ambiguous=True))
            return
        self._send("<!DOCTYPE html><html><body>ok</body></html>")

    def do_POST(self):
        path = self.path.split("?")[0]
        raw = self._read_body()
        cookie = self.headers.get("Cookie") or ""
        type(self).seen.append(("POST", path))
        if "fb_human_otp=1" in cookie:
            type(self).human_cookie.append(path)
        if path == "/sarathiservice/llForm.do":
            fields = parse_qs(raw.decode("utf-8", "ignore"))
            state = (fields.get("presState") or [""])[0]
            district = (fields.get("presDistrict") or [""])[0]
            self._send(_ll_page(state=state, district=district))
            return
        if path == "/sarathiservice/stateSelectBean.do":
            self._send("<!DOCTYPE html><html><body><h1>Services</h1><a href='contactlessekyc.do?q=501'>Issue of Learners Licence</a></body></html>")
            return
        self._send("<!DOCTYPE html><html><body>accepted</body></html>")

    def log_message(self, format, *args):
        return


def test_ekyc_otp_url_policy_matches_the_guard():
    """eKycOTPAuth.do is allowed while handoff is on, and blocked while the agent is active."""
    origin = "https://sarathi.parivahan.gov.in"
    ajax = origin + "/sarathiservice/eKycOTPAuth.do"
    assert network_decision(
        "POST", "xhr", ajax, human_handoff=True, handoff_origin=origin
    ) == (True, "allowed_human_challenge")
    assert network_decision("POST", "xhr", ajax)[0] is False
    assert network_decision(
        "POST", "xhr", origin + "/payment/pay", human_handoff=True, handoff_origin=origin
    )[0] is False
    assert network_decision(
        "POST", "xhr", origin + "/sarathiservice/finalSubmit.do",
        human_handoff=True, handoff_origin=origin,
    )[0] is False
    assert network_decision(
        "POST", "document", origin + "/password/change",
        human_handoff=True, handoff_origin=origin,
    )[0] is False
    denied, _reason = ActionGateway.authorize(
        {"action": "click", "target": "Generate OTP"},
        {"label": "Generate OTP", "kind": "button", "type": "button"},
        "",
        {"read": True, "page_text": "eKYC"},
    )
    assert denied is False
    typed, _why = ActionGateway.authorize(
        {"action": "type", "target": "Enter OTP", "value": "000000"},
        {"label": "Enter OTP", "kind": "input", "type": "text", "id": "otp"},
        "",
        {"read": True},
    )
    assert typed is False


def test_english_generate_otp_click_reaches_server_after_handoff():
    _Portal.seen = []
    _Portal.human_cookie = []
    server = _serve(_Portal)
    base = f"http://127.0.0.1:{server.server_address[1]}"
    from app.browser import BrowserSession

    browser = BrowserSession()
    try:
        browser.open(base + "/otp")
        page = browser._live_page()
        page.evaluate(
            """() => fetch('/sarathiservice/eKycOTPAuth.do', {method:'POST', body:'agent=1'}).catch(() => 'blocked')"""
        )
        page.wait_for_timeout(300)
        assert ("POST", "/sarathiservice/eKycOTPAuth.do") not in _Portal.seen
        browser._show_handoff(page, "user_handoff_otp_or_captcha")
        assert page.evaluate("() => window.portalReset === true") is False
        assert page.locator(".blockUI").count() == 1
        page.locator("#gen").click()
        page.wait_for_timeout(500)
        assert ("POST", "/sarathiservice/eKycOTPAuth.do") in _Portal.seen
        assert "/sarathiservice/eKycOTPAuth.do" in _Portal.human_cookie
        assert page.evaluate("() => window.skippedBecauseReset === true") is False
        page.evaluate(
            """() => fetch('/payment/pay', {method:'POST', body:'fee=1'}).catch(() => 'blocked')"""
        )
        page.evaluate(
            """() => fetch('/sarathiservice/finalSubmit.do', {method:'POST', body:'done=1'}).catch(() => 'blocked')"""
        )
        page.evaluate(
            """() => fetch('/password/change', {method:'POST', body:'pw=1'}).catch(() => 'blocked')"""
        )
        page.wait_for_timeout(300)
        assert ("POST", "/payment/pay") not in _Portal.seen
        assert ("POST", "/sarathiservice/finalSubmit.do") not in _Portal.seen
        assert ("POST", "/password/change") not in _Portal.seen
    finally:
        browser.close()
        server.shutdown()


def test_state_select_posts_stateSelectBean():
    _Portal.seen = []
    _Portal.human_cookie = []
    server = _serve(_Portal)
    base = f"http://127.0.0.1:{server.server_address[1]}"
    from app.browser import BrowserSession

    browser = BrowserSession()
    try:
        browser.open(base + "/sarathiservice/stateSelection.do")
        seeded = browser._seed_profile_state_selection(
            browser._live_page(), {"state": "Uttar Pradesh", "name": "Shiv Kumar Singh"}
        )
        assert seeded is True
        assert ("POST", "/sarathiservice/stateSelectBean.do") in _Portal.seen
    finally:
        browser.close()
        server.shutdown()


def test_ll_form_fills_from_profile_with_readback_after_otp(monkeypatch):
    monkeypatch.setenv("FORMBHARAT_LEGACY_PORTAL_CODE", "1")
    _Portal.seen = []
    _Portal.human_cookie = []
    server = _serve(_Portal)
    base = f"http://127.0.0.1:{server.server_address[1]}"
    from app.browser import BrowserSession

    browser = BrowserSession()
    try:
        browser.open(base + "/otp")
        page = browser._live_page()
        browser._show_handoff(page, "user_handoff_otp_or_captcha")
        page.goto(base + "/sarathiservice/llForm.do", wait_until="domcontentloaded")
        assert browser.resume_when_clear() is True
        assert browser._actor == "ai"
        report = browser.fill_and_verify_safe_fields(browser._live_page(), PROFILE)
        page = browser._live_page()
        values = page.evaluate(
            """() => {
              const text = (id) => {
                const el = document.getElementById(id);
                if (!el) return "";
                if (el.tagName === "SELECT") {
                  const option = el.options[el.selectedIndex];
                  return option ? option.text.trim() : "";
                }
                return String(el.value || "");
              };
              return {
                fname: text("fname"), mname: text("mname"), lname: text("lname"),
                father: text("swdmName"), fatherFirst: text("swdfName"),
                dob: text("dateOfBirth"), mobile: text("mobileNumber"),
                email: text("emailId"), location: text("presLocation"),
                house: text("presHouseNo"), pin: text("presPinCode"),
                state: text("presState"), district: text("presDistrict"),
                rto: text("licenceFromRTO"), qual: text("eduQual"),
                male: document.getElementById("gender1").checked
              };
            }"""
        )
        assert ("POST", "/sarathiservice/llForm.do") in _Portal.seen
        assert values["fname"] == "Shiv"
        assert values["mname"] == "Kumar"
        assert values["lname"] == "Singh"
        assert values["father"] == "Ram Prasad Singh"
        assert values["fatherFirst"] == "Ram"
        assert values["dob"] == "13-04-1994"
        assert values["mobile"] == "9876543210"
        assert values["email"] == "shiv.singh@example.com"
        assert values["location"] == "12 Civil Lines Fatehpur"
        assert values["house"] == ""
        assert values["pin"] == "212601"
        assert values["state"] == "Uttar Pradesh"
        assert values["district"] == "Fatehpur"
        assert values["rto"] == "RTO Fatehpur"
        assert values["qual"] == "Graduate"
        assert values["male"] is True
        verified = set(report.get("verified") or [])
        assert {"fname", "emailId", "presPinCode", "dateOfBirth"} <= verified
    finally:
        browser.close()
        server.shutdown()


def test_ambiguous_rto_and_qualification_stay_blank():
    _Portal.seen = []
    _Portal.human_cookie = []
    server = _serve(_Portal)
    base = f"http://127.0.0.1:{server.server_address[1]}"
    from app.browser import BrowserSession

    browser = BrowserSession()
    try:
        browser.open(base + "/ambiguous")
        page = browser._live_page()
        page.evaluate(
            """() => {
              for (const id of ["presState", "presDistrict"]) {
                const el = document.getElementById(id);
                if (!el) continue;
                el.onchange = null;
                el.removeAttribute("onchange");
              }
            }"""
        )
        browser._force_sarathi_profile_ids(page, PROFILE)
        values = page.evaluate(
            """() => ({
              rto: document.getElementById("licenceFromRTO").value,
              qual: document.getElementById("eduQual").value
            })"""
        )
        assert values["rto"] == ""
        assert values["qual"] == ""
    finally:
        browser.close()
        server.shutdown()
