"""Learner portal advance must follow contactless entry, not only dismiss the popup."""

from app.browser import BrowserSession


def _uri(path):
    path.write_text(path.read_text(encoding="utf-8") if path.exists() else "", encoding="utf-8")
    return path.resolve().as_uri()


def test_advance_learner_licence_portal_reaches_entry_form(tmp_path):
    instructions = tmp_path / "contactlessekyc.do.html"
    entry = tmp_path / "ll.html"
    home = tmp_path / "home.html"
    entry.write_text(
        """<!doctype html><html><body>
        <h1>Application for Learner's Licence</h1>
        <select id="applCategory" name="applCategory">
          <option value="-1">Select</option>
          <option value="G">General</option>
        </select>
        <label><input type="radio" name="licenceType" id="licenceType1" value="1"> New</label>
        <input type="text" id="entcaptxt" name="entcaptxt" placeholder="Enter Captcha Here">
        </body></html>""",
        encoding="utf-8",
    )
    instructions.write_text(
        f"""<!doctype html><html><body>
        <h1>Instructions for Application Submission</h1>
        <p>FILL APPLICATION DETAILS LL</p>
        <input type="button" value="Continue" onclick="location.href='{entry.name}'">
        </body></html>""",
        encoding="utf-8",
    )
    home.write_text(
        f"""<!doctype html><html><body>
        <div class="popup">Contactless Licence Services
          <a href="{instructions.name}">ISSUE OF LEARNERS LICENCE</a>
        </div>
        </body></html>""",
        encoding="utf-8",
    )
    browser = BrowserSession()
    try:
        browser.open(home.resolve().as_uri())
        browser._learner_focus = True
        page = browser._live_page()
        assert browser._advance_learner_licence_portal(page) is True
        page = browser._live_page()
        if "ll.html" not in (page.url or ""):
            assert browser._advance_learner_licence_portal(page) is True
            page = browser._live_page()
        assert "ll.html" in (page.url or "")
        assert page.locator("#applCategory").input_value() == "G"
        assert page.locator("#licenceType1").is_checked()
        # Captcha must stay empty for the user
        assert page.locator("#entcaptxt").input_value() == ""
    finally:
        browser.close()


def test_apply_learner_choices_enables_learner_focus(tmp_path):
    target = tmp_path / "contactlessekyc.do.html"
    target.write_text("<!doctype html><html><body><p>ok</p></body></html>", encoding="utf-8")
    start = tmp_path / "start.html"
    start.write_text(
        f"""<!doctype html><html><body>
        <a href="{target.name}">ISSUE OF LEARNERS LICENCE</a>
        </body></html>""",
        encoding="utf-8",
    )
    browser = BrowserSession()
    try:
        browser.open(start.resolve().as_uri())
        browser.apply_learner_choices({"service": "learner"})
        assert browser._learner_focus is True
        assert "contactlessekyc" in (browser._live_page().url or "").casefold()
    finally:
        browser.close()


def test_apply_ai_guide_learner_choice_hands_off_to_universal(tmp_path):
    """learner_choice must navigate then use Universal Engine — not bypass it forever."""
    entry = tmp_path / "ll.html"
    instructions = tmp_path / "contactlessekyc.do.html"
    home = tmp_path / "home.html"
    entry.write_text(
        """<!doctype html><html><body>
        <h1>Application for Learner's Licence</h1>
        <select id="applCategory" name="applCategory">
          <option value="-1">Select</option>
          <option value="G">General</option>
        </select>
        <label><input type="radio" name="licenceType" id="licenceType1" value="1"> New</label>
        <label>Full Name <input id="fullName" name="fullName" type="text"></label>
        <input type="text" id="entcaptxt" name="entcaptxt" placeholder="Enter Captcha Here">
        </body></html>""",
        encoding="utf-8",
    )
    instructions.write_text(
        f"""<!doctype html><html><body>
        <h1>Instructions for Application Submission</h1>
        <p>FILL APPLICATION DETAILS LL</p>
        <input type="button" value="Continue" onclick="location.href='{entry.name}'">
        </body></html>""",
        encoding="utf-8",
    )
    home.write_text(
        f"""<!doctype html><html><body>
        <div class="popup">Contactless Licence Services
          <a href="{instructions.name}">ISSUE OF LEARNERS LICENCE</a>
        </div>
        </body></html>""",
        encoding="utf-8",
    )
    import os

    browser = BrowserSession()
    try:
        browser.open(home.resolve().as_uri())
        os.environ["FORMBHARAT_LEGACY_PORTAL_CODE"] = "1"
        browser.apply_ai_guide(
            {"name": "Test Applicant"},
            learner_choice={"service": "learner"},
        )
        page = browser._live_page()
        assert "ll.html" in (page.url or "")
        # Universal path clears learner_focus after portal navigation.
        assert browser._learner_focus is False
        assert page.locator("#applCategory").input_value() == "G"
        assert page.locator("#licenceType1").is_checked()
        assert page.locator("#entcaptxt").input_value() == ""
        # Universal engine was entered (workflow session created).
        assert getattr(browser, "workflow_session", None) is not None
    finally:
        os.environ.pop("FORMBHARAT_LEGACY_PORTAL_CODE", None)
        browser.close()
