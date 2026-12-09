"""Non-eKYC auth page: select Sarathi Mobile and click intermediate Submit."""

from app.browser import BrowserSession


def test_auth_choice_page_submit_advances_without_submitOfNewLL(tmp_path):
    nxt = tmp_path / "next.html"
    nxt.write_text(
        "<!doctype html><html><body><h1>FILL APPLICATION DETAILS LL</h1>"
        "<label>Name <input id='fname' name='fname' type='text'></label>"
        "</body></html>",
        encoding="utf-8",
    )
    auth = tmp_path / "newLL_execute.html"
    auth.write_text(
        f"""<!doctype html><html><body>
        <h1>Authentication With Non E-kyc</h1>
        <p>FILL APPLICATION DETAILS LL</p>
        <p>Please complete Aadhaar Authentication for Contactless services.</p>
        <form action="{nxt.name}" method="get">
          <label><input type="radio" name="aadhaarHoldingType" id="aadhaarHoldingType1"
            value="A"> Submit via Aadhaar Authentication</label>
          <label><input type="radio" name="aadhaarHoldingType" id="aadhaarHoldingType0"
            value="S" checked> Submit Using Sarathi Mobile Authentication</label>
          <input type="submit" value="Submit">
          <input type="button" value="Home">
        </form>
        </body></html>""",
        encoding="utf-8",
    )
    browser = BrowserSession()
    try:
        browser.open(auth.resolve().as_uri())
        browser._learner_focus = True
        browser._learner_choice = {"auth": "sarathi"}
        page = browser._live_page()
        assert browser._click_sarathi_choice_step_submit(page) is True
        page = browser._live_page()
        assert "next.html" in (page.url or "")
        assert page.locator("#fname").count() == 1
        assert browser._handoff_required is False
    finally:
        browser.close()


def test_hidden_challenge_section_does_not_block_auth_submit(tmp_path):
    """newLL_execute.do keeps mobile/captcha/Generate OTP in the DOM, hidden.

    The choice-step Submit must still run. A display:none copy is not a live
    OTP step. Field ids still say otp/captcha; their submitted names do not,
    so the navigation URL itself is not a protected endpoint.
    """
    nxt = tmp_path / "next.html"
    nxt.write_text(
        "<!doctype html><html><body><h1>FILL APPLICATION DETAILS LL</h1>"
        "<label>Name <input id='fname' name='fname' type='text'></label>"
        "</body></html>",
        encoding="utf-8",
    )
    auth = tmp_path / "newLL_execute.html"
    auth.write_text(
        f"""<!doctype html><html><body>
        <h1>Authentication With Non E-kyc</h1>
        <p>Please complete Aadhaar Authentication for Contactless services.</p>
        <form action="{nxt.name}" method="get">
          <label><input type="radio" name="aadhaarHoldingType" id="aadhaarHoldingType1"
            value="A"> Submit via Aadhaar Authentication</label>
          <label><input type="radio" name="aadhaarHoldingType" id="aadhaarHoldingType0"
            value="S" checked> Submit Using Sarathi Mobile Authentication</label>
          <input type="submit" value="Submit">
          <div id="otpSection" style="display:none">
            <label>Mobile <input type="text" id="mobileNo" name="mobileNo"></label>
            <label>Captcha <input type="text" id="entcaptxt" name="capbox"></label>
            <input type="text" id="otp" name="smscode" autocomplete="one-time-code">
            <input type="button" id="genOtp" value="Generate OTP">
          </div>
        </form>
        </body></html>""",
        encoding="utf-8",
    )
    browser = BrowserSession()
    try:
        browser.open(auth.resolve().as_uri())
        browser._learner_focus = True
        browser._learner_choice = {"auth": "sarathi"}
        page = browser._live_page()
        assert browser._page_looks_like_otp_challenge(page) is False
        assert browser._click_sarathi_choice_step_submit(page) is True
        page = browser._live_page()
        assert "next.html" in (page.url or "")
        assert page.locator("#fname").count() == 1
    finally:
        browser.close()


def test_auth_page_handoff_tip_asks_for_submit_not_otp(tmp_path):
    auth = tmp_path / "auth.html"
    auth.write_text(
        """<!doctype html><html><body>
        <h1>Authentication With Non E-kyc</h1>
        <label><input type="radio" name="aadhaarHoldingType" checked>
          Submit Using Sarathi Mobile Authentication</label>
        <input type="submit" value="Submit">
        </body></html>""",
        encoding="utf-8",
    )
    browser = BrowserSession()
    try:
        browser.open(auth.resolve().as_uri())
        text = browser._handoff_user_message("user_handoff_protected_page")
        assert "OTP/CAPTCHA पूरा करें" not in text
        assert "Submit" in text
    finally:
        browser.close()


def test_advance_portal_clicks_auth_submit(tmp_path):
    nxt = tmp_path / "details.html"
    nxt.write_text(
        "<!doctype html><html><body><input id='fname' type='text'></body></html>",
        encoding="utf-8",
    )
    auth = tmp_path / "auth.html"
    auth.write_text(
        f"""<!doctype html><html><body>
        <h1>Authentication With Non E-kyc</h1>
        <form action="{nxt.name}" method="get">
          <label><input type="radio" name="aadhaarHoldingType" value="S" checked>
            Submit Using Sarathi Mobile Authentication</label>
          <input type="submit" value="Submit">
        </form>
        </body></html>""",
        encoding="utf-8",
    )
    browser = BrowserSession()
    try:
        browser.open(auth.resolve().as_uri())
        browser._learner_focus = True
        browser._learner_choice = {"auth": "sarathi", "service": "learner"}
        assert browser._advance_learner_licence_portal(browser._live_page()) is True
        assert "details.html" in (browser._live_page().url or "")
    finally:
        browser.close()
