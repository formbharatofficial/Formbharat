"""Sarathi Learner Licence entry navigation — narrow allowlist + regressions."""

from __future__ import annotations

from pathlib import Path

from app.browser import BrowserSession
from app.safety_controller import ActionGateway, classify_action, is_sarathi_learner_entry_control


def test_issue_button_with_contactless_onclick_is_allowed(monkeypatch):
    monkeypatch.setenv("FORMBHARAT_LEGACY_PORTAL_CODE", "1")
    control = {
        "kind": "button",
        "type": "button",
        "label": "ISSUE OF LEARNERS LICENCE",
        "href": "",
        "onclick": "location.href='contactlessekyc.do?q=501'",
        "form_action": "",
    }
    assert is_sarathi_learner_entry_control(control) is True
    allowed, reason = classify_action(
        {"action": "click", "target": "ISSUE OF LEARNERS LICENCE"},
        control,
    )
    assert allowed is True
    assert reason == "allowed_sarathi_ll_entry"


def test_issue_button_without_verified_destination_stays_blocked():
    control = {
        "kind": "button",
        "type": "button",
        "label": "ISSUE OF LEARNERS LICENCE",
        "href": "",
        "onclick": "sessionStorage.setItem('x','1')",
        "form_action": "",
    }
    assert is_sarathi_learner_entry_control(control) is False
    allowed, reason = classify_action(
        {"action": "click", "target": "ISSUE OF LEARNERS LICENCE"},
        control,
    )
    assert allowed is False
    assert reason == "user_handoff_click_not_allowlisted"


def test_generic_js_button_still_blocked():
    allowed, reason = classify_action(
        {"action": "click", "target": "Magic Next"},
        {"kind": "button", "type": "button", "label": "Magic Next", "href": ""},
    )
    assert allowed is False
    assert reason == "user_handoff_click_not_allowlisted"


def test_submit_otp_payment_still_blocked():
    cases = [
        ({"action": "click", "target": "Submit"}, {"kind": "button", "type": "submit", "label": "Submit"}),
        ({"action": "type", "target": "OTP", "value": "123456"}, {"kind": "input", "type": "text", "label": "OTP"}),
        ({"action": "click", "target": "Pay Now"}, {"kind": "button", "type": "button", "label": "Pay Now", "href": "/pay"}),
        ({"action": "click", "target": "Final Submit"}, {"kind": "button", "type": "submit", "label": "Final Submit"}),
    ]
    for action, control in cases:
        allowed, reason = ActionGateway.authorize(action, control, "", {"read": True, "page_text": "ok"})
        assert allowed is False, (action, reason)


def test_contactlessekyc_anchor_still_allowed_as_link():
    allowed, reason = classify_action(
        {"action": "click", "target": "ISSUE OF LEARNERS LICENCE"},
        {
            "kind": "a",
            "type": "",
            "label": "ISSUE OF LEARNERS LICENCE",
            "href": "contactlessekyc.do?q=501&redirect=newLLDet.do",
        },
    )
    assert allowed is True
    assert reason in {"allowed", "allowed_sarathi_ll_entry"}


def test_live_shaped_issue_anchor_is_sarathi_entry():
    """Matches 2026-12-04 UP home DOM: ISSUE link → contactlessekyc.do?q=501."""
    control = {
        "kind": "a",
        "label": "ISSUE OF LEARNERS LICENCE",
        "href": "contactlessekyc.do?q=501&redirect=newLLDet.do",
    }
    assert is_sarathi_learner_entry_control(control) is True


def test_apply_for_learner_newlldet_anchor_allowed():
    control = {
        "kind": "a",
        "label": "Apply for Learner Licence",
        "href": "newLLDet.do",
    }
    assert is_sarathi_learner_entry_control(control) is True
    allowed, reason = classify_action(
        {"action": "click", "target": "Apply for Learner Licence"},
        control,
    )
    assert allowed is True


def test_advance_clicks_issue_button_with_contactless_onclick(tmp_path, monkeypatch):
    monkeypatch.setenv("FORMBHARAT_LEGACY_PORTAL_CODE", "1")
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
          <button type="button" onclick="location.href='{instructions.name}'">ISSUE OF LEARNERS LICENCE</button>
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
        assert page.locator("#entcaptxt").input_value() == ""
    finally:
        browser.close()


def test_unrelated_site_navigation_still_deny_unknown_buttons(tmp_path):
    page = tmp_path / "other.html"
    page.write_text(
        """<!doctype html><html><body>
        <button type="button" onclick="location.href='next.html'">Start Application</button>
        <a href="https://example.test/pay">Pay Fee</a>
        </body></html>""",
        encoding="utf-8",
    )
    browser = BrowserSession()
    try:
        browser.open(page.resolve().as_uri())
        allowed, reason, _ = browser._authorize(
            browser._live_page(), "click", "Start Application"
        )
        assert allowed is False
        assert reason == "user_handoff_click_not_allowlisted"
    finally:
        browser.close()
