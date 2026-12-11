"""Yellow-bar must not falsely demand OTP/CAPTCHA; soft resume mid-form."""

from app.browser import BrowserSession


def test_handoff_message_for_choice_pause_does_not_demand_otp():
    browser = BrowserSession()
    text = browser._handoff_user_message("user_handoff_click_not_allowlisted")
    assert "RTO" in text or "Qualification" in text
    assert "OTP/CAPTCHA पूरा करें" not in text


def test_handoff_message_for_real_captcha_mentions_captcha():
    browser = BrowserSession()
    text = browser._handoff_user_message("user_handoff_otp_or_captcha")
    assert "CAPTCHA" in text or "OTP" in text


def test_generate_otp_click_is_not_swallowed(tmp_path):
    import threading
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    requests = []

    class Handler(BaseHTTPRequestHandler):
        def _reply(self):
            body = b"""<!DOCTYPE html><html><body>
            <form method="post" action="/send-otp">
              <label for="mobile">Mobile Number</label>
              <input id="mobile" name="mobile">
              <label for="captcha">Captcha</label>
              <input id="captcha" name="captcha" placeholder="Enter Captcha Here">
              <button type="submit">Generate OTP</button>
              <button type="submit">Submit</button>
            </form></body></html>"""
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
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
            requests.append(("POST", self.path.split("?")[0]))
            self._reply()

        def log_message(self, format, *args):
            return

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    browser = BrowserSession()
    try:
        browser.open(f"http://127.0.0.1:{server.server_address[1]}/")
        browser._handoff_required = False
        browser._actor = "ai"
        browser._page.locator("button", has_text="Generate OTP").click()
        browser._page.wait_for_timeout(500)
        assert ("POST", "/send-otp") in requests
        assert browser._page_looks_like_otp_challenge(browser._page) is True
    finally:
        browser.close()
        server.shutdown()


def test_generate_otp_step_waits_for_that_button(tmp_path):
    page = tmp_path / "generate-otp.html"
    page.write_text(
        """<!DOCTYPE html><html><body>
        <p>Submit Using Sarathi Mobile Authentication</p>
        <label for="mobile">Mobile Number</label>
        <input id="mobile" name="mobile" value="">
        <label for="captcha">Captcha</label>
        <input id="captcha" name="captcha" placeholder="Enter Captcha Here" value="">
        <button type="button">Generate OTP</button>
        </body></html>""",
        encoding="utf-8",
    )
    browser = BrowserSession()
    try:
        browser.open(page.as_uri())
        text = browser._handoff_user_message("user_handoff_otp_or_captcha")
        assert "Generate OTP" in text
        assert "ऊपर वाला Submit" in text
    finally:
        browser.close()


def test_soft_resume_when_no_challenge_inputs(tmp_path):
    page = tmp_path / "mid.html"
    page.write_text(
        """<!DOCTYPE html><html><body>
        <label for="fname">First Name</label>
        <input id="fname" value="SHIV">
        <label for="presDistrict">District</label>
        <select id="presDistrict"><option>Select</option><option>Fatehpur</option></select>
        <label for="licenceFromRTO">RTO Office</label>
        <select id="licenceFromRTO"><option>Select</option><option>RTO Fatehpur</option></select>
        </body></html>""",
        encoding="utf-8",
    )
    browser = BrowserSession()
    try:
        browser.open(page.as_uri())
        browser._handoff_required = True
        browser._actor = "human"
        browser._pause_reason = "user_handoff_click_not_allowlisted"
        assert browser.resume_when_clear() is True
        assert browser._handoff_required is False
        assert browser._actor == "ai"
    finally:
        browser.close()


def test_filled_otp_does_not_soft_resume(tmp_path):
    """Filled OTP+CAPTCHA must stay human-owned or Submit OTP Loading hangs."""
    page = tmp_path / "otp.html"
    page.write_text(
        """<!DOCTYPE html><html><body>
        <p>OTP has been sent successfully to your mobile number</p>
        <label for="otp">Enter OTP Here</label>
        <input id="otp" name="otp" value="017343" autocomplete="one-time-code">
        <label for="captcha">Captcha</label>
        <input id="captcha" name="captcha" value="asKTUj">
        <button type="button">Submit OTP</button>
        <div class="blockUI" style="position:fixed">Loading...</div>
        </body></html>""",
        encoding="utf-8",
    )
    browser = BrowserSession()
    try:
        browser.open(page.as_uri())
        browser._show_handoff(browser._live_page(), "user_handoff_protected_page")
        assert browser.resume_when_clear() is False
        assert browser._handoff_required is True
        assert browser._actor == "human"
        text = browser._handoff_user_message("user_handoff_protected_page")
        assert "Submit OTP" in text
        assert "Authentication पन्ने" not in text
        # Stuck Loading overlay should be cleared for the person.
        assert browser._live_page().locator(".blockUI").count() == 0
    finally:
        browser.close()


def test_submitted_otp_does_not_stop_the_open_form(tmp_path):
    """After OTP and CAPTCHA are submitted, the visible form is filled again."""
    page = tmp_path / "after-otp.html"
    page.write_text(
        """<!DOCTYPE html><html><body>
        <p>OTP verified</p>
        <label for="otp">Enter OTP Here</label>
        <input id="otp" name="otp" value="017343">
        <label for="captcha">Captcha</label>
        <input id="captcha" name="captcha" value="asKTUj">
        <button type="button">Submit OTP</button>
        <label for="fname">First Name</label>
        <input id="fname" name="fname" value="">
        <label for="presDistrict">District</label>
        <select id="presDistrict"><option>Select</option><option>Fatehpur</option></select>
        </body></html>""",
        encoding="utf-8",
    )
    browser = BrowserSession()
    try:
        browser.open(page.as_uri())
        browser._show_handoff(browser._live_page(), "user_handoff_otp_or_captcha")
        assert browser._asks_for_otp_or_captcha(browser._live_page()) is False
        assert browser.resume_when_clear() is True
        assert browser._handoff_required is False
        assert browser._actor == "ai"
    finally:
        browser.close()


def test_empty_otp_on_the_open_form_still_waits(tmp_path):
    page = tmp_path / "otp-still-empty.html"
    page.write_text(
        """<!DOCTYPE html><html><body>
        <label for="fname">First Name</label>
        <input id="fname" name="fname" value="SHIV">
        <label for="otp">Enter OTP Here</label>
        <input id="otp" name="otp" value="">
        </body></html>""",
        encoding="utf-8",
    )
    browser = BrowserSession()
    try:
        browser.open(page.as_uri())
        browser._handoff_required = True
        browser._actor = "human"
        assert browser.resume_when_clear() is False
        assert browser._handoff_required is True
    finally:
        browser.close()


def test_human_may_submit_otp_form_during_handoff(tmp_path):
    page = tmp_path / "otp-submit.html"
    page.write_text(
        """<!DOCTYPE html><html><body>
        <form id="f" onsubmit="window.didSubmit=true; return false;">
          <p>OTP has been sent successfully</p>
          <input name="otp" id="otp" value="123456">
          <input name="captcha" id="captcha" value="AB12">
          <button type="submit">Submit OTP</button>
        </form>
        <div class="blockUI" style="position:fixed;top:0;left:0">Loading...</div>
        </body></html>""",
        encoding="utf-8",
    )
    browser = BrowserSession()
    try:
        browser.open(page.as_uri())
        browser._show_handoff(browser._live_page(), "user_handoff_otp_or_captcha")
        assert browser._live_page().locator(".blockUI").count() == 0
        ok = browser._live_page().evaluate(
            """() => {
              window.didSubmit = false;
              document.getElementById('f').requestSubmit();
              return window.didSubmit === true;
            }"""
        )
        assert ok is True
    finally:
        browser.close()


def test_human_handoff_allows_sarathi_execute_xhr():
    from app.safety_controller import network_decision

    origin = "https://sarathi.parivahan.gov.in"
    assert network_decision(
        "POST",
        "xhr",
        origin + "/sarathiservice/newLL_execute.do",
        human_handoff=True,
        handoff_origin=origin,
    )[0] is True
    assert network_decision(
        "POST",
        "xhr",
        origin + "/sarathiservice/validateOtpAction",
        human_handoff=True,
        handoff_origin=origin,
    )[0] is True


def test_unique_rto_and_saved_qualification_fill_from_profile(tmp_path):
    page = tmp_path / "ll.html"
    page.write_text(
        """<!DOCTYPE html><html><body>
        <input id="fname" value="">
        <input id="dateOfBirth" value="01-06-1994">
        <select id="licenceFromRTO">
          <option value="">Select</option>
          <option value="1">RTO Fatehpur</option>
          <option value="2">RTO Kanpur</option>
        </select>
        <select id="eduQual">
          <option value="">Select</option>
          <option value="8">8th</option>
          <option value="12">12th</option>
        </select>
        <select id="presDistrict">
          <option value="">Select</option>
          <option value="F">Fatehpur</option>
        </select>
        </body></html>""",
        encoding="utf-8",
    )
    browser = BrowserSession()
    try:
        browser.open(page.as_uri())
        assert browser._select_unique_option_containing(
            browser._live_page(), "licenceFromRTO", "Fatehpur"
        ) is True
        assert browser._live_page().locator("#licenceFromRTO").input_value() == "1"
        # Two offices named Fatehpur must not be guessed.
        browser._live_page().evaluate(
            """() => {
              const sel = document.getElementById('licenceFromRTO');
              const extra = document.createElement('option');
              extra.value = '3'; extra.textContent = 'ARTO Fatehpur';
              sel.appendChild(extra);
              sel.value = '';
            }"""
        )
        assert browser._select_unique_option_containing(
            browser._live_page(), "licenceFromRTO", "Fatehpur"
        ) is False
        applied = browser._force_sarathi_profile_ids(
            browser._live_page(),
            {
                "name": "Shiv Singh",
                "dob": "1994-04-13",
                "district": "Lucknow",
                "other_qualification": "12th",
            },
        )
        assert applied is True
        assert browser._live_page().locator("#eduQual").input_value() == "12"
        assert browser._live_page().locator("#dateOfBirth").input_value() in {"13-04-1994", "13/04/1994"}
    finally:
        browser.close()


def test_wait_for_release_continues_when_otp_page_becomes_form(tmp_path):
    page = tmp_path / "otp.html"
    page.write_text(
        """<!DOCTYPE html><html><body>
        <p>Enter OTP Here</p>
        <input id="otp" name="otp" autocomplete="one-time-code">
        </body></html>""",
        encoding="utf-8",
    )
    browser = BrowserSession()
    try:
        browser.open(page.as_uri())
        browser._show_handoff(browser._live_page(), "user_handoff_otp_or_captcha")
        browser._live_page().evaluate(
            """() => {
              document.getElementById('otp').remove();
              const note = document.querySelector('p');
              if (note) note.textContent = 'Application';
              const input = document.createElement('input');
              input.id = 'fname';
              document.body.appendChild(input);
              window.__fbResumePending = true;
            }"""
        )
        assert browser._wait_for_release(browser._live_page(), seconds=3) is True
        assert browser._handoff_required is False
        assert browser._actor == "ai"
    finally:
        browser.close()


def test_ll_form_on_ekyc_url_soft_resumes_and_not_otp_tip(tmp_path):
    """After OTP, Sarathi keeps eKycOTPAuth.do URL but shows fname — must Resume-fill."""
    page = tmp_path / "eKycOTPAuth.do.html"
    page.write_text(
        """<!DOCTYPE html><html><body>
        <h1>Application for Learner's Licence</h1>
        <label>RTO <select id="licenceFromRTO"><option>Select</option><option>RTO Fatehpur</option></select></label>
        <label>First Name <input id="fname" value="SHIV"></label>
        <label>DOB <input id="dateOfBirth" value="01-06-1994"></label>
        <label>District <select id="presDistrict"><option>Select</option><option>Fatehpur</option></select></label>
        <label>Qualification <select id="eduQual"><option>Select</option></select></label>
        </body></html>""",
        encoding="utf-8",
    )
    browser = BrowserSession()
    try:
        browser.open(page.as_uri())
        browser._show_handoff(browser._live_page(), "user_handoff_otp_or_captcha")
        text = browser._handoff_user_message("user_handoff_otp_or_captcha")
        assert "Submit OTP" not in text
        assert "RTO" in text or "फॉर्म खुल चुका" in text
        assert browser.resume_when_clear() is True
        assert browser._handoff_required is False
        assert browser._actor == "ai"
    finally:
        browser.close()
