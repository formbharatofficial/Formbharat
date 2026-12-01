"""Phase B: practice / local E2E via FormBharatAgent + Universal Engine.

Reuses local HTML + BrowserSession patterns from test_universal_form /
test_local_browser_assist / test_fill_verify. No new engine. No Final Submit.
Synthetic profile fixtures only — do not invent live PII in logs.
"""

import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from app.browser import Browser, BrowserSession
from app.formbharat_agent import FormBharatAgent
from app.model_provider import NullModelProvider


# Fixture-only synthetic profile (same style as test_universal_form / test_fill_verify).
PRACTICE_PROFILE = {
    "name": "Asha Rani",
    "email": "synthetic-profile@example.com",
    "mobile": "6000000099",
}

FIXTURE_NAME = "Asha Rani"
FIXTURE_EMAIL = "synthetic-profile@example.com"
FIXTURE_MOBILE = "6000000099"


def _simple_form_html():
    # Use Continue (not Final Submit) so the safe page does not trip handoff.
    # Challenge page below still has Final Submit + OTP/CAPTCHA.
    return """<!DOCTYPE html>
<html><body>
<form onsubmit="window.__submitted = true; return false;">
  <h1>Practice application</h1>
  <label for="full_name">Full Name</label>
  <input id="full_name" name="full_name" type="text">
  <label for="email">Email</label>
  <input id="email" name="email" type="email">
  <label for="mobile">Mobile</label>
  <input id="mobile" name="mobile" type="tel">
  <button type="button" id="next" style="width:120px;height:32px">Continue</button>
</form>
</body></html>
"""


def _challenge_html():
    return """<!DOCTYPE html>
<html><body>
<h1>Check</h1>
<p>Enter the OTP</p>
<label for="otp">One time password</label>
<input id="otp" name="otp" style="width:160px;height:28px">
<label for="captcha">Captcha</label>
<input id="captcha" name="captcha" style="width:160px;height:28px">
<button type="submit" style="width:160px;height:32px">Final Submit</button>
</body></html>
"""


def _serve(pages):
    """Local HTTP server helper (same pattern as test_universal_form)."""
    requests = []

    class Handler(BaseHTTPRequestHandler):
        def _reply(self):
            body = pages.get(self.path.split("?")[0], "<p>missing</p>").encode("utf-8")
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


def _no_model(_prompt):
    return {"available": False, "reason": "model_not_called"}


def _require_edge():
    pytest.importorskip("playwright.sync_api", reason="Playwright is not installed")
    if not Path(Browser._EDGE_EXECUTABLE).exists():
        pytest.skip("Microsoft Edge is not installed")


def _live_submitted(page):
    return page.evaluate("() => window.__submitted === true")


def _snapshot_fields(page):
    return page.evaluate(
        """() => ({
            full_name: (document.getElementById("full_name") || {}).value || "",
            email: (document.getElementById("email") || {}).value || "",
            mobile: (document.getElementById("mobile") || {}).value || "",
            otp: (document.getElementById("otp") || {}).value || "",
            captcha: (document.getElementById("captcha") || {}).value || "",
            submitted: window.__submitted === true
        })"""
    )


# --- FormBharatAgent.next_step (mock state) ---------------------------------


def test_agent_next_step_transitions_with_mock_state():
    agent = FormBharatAgent(provider=NullModelProvider())

    understand = agent.run("next_step", state={"has_observation": False})
    assert understand["success"] is True
    assert understand["data"]["phase"] == "understand_form"

    prepare = agent.run(
        "next_step",
        state={"has_observation": True, "profile_ready": False},
    )
    assert prepare["data"]["phase"] == "prepare_application"
    assert prepare["data"]["needs_user"] is True

    eligibility = agent.run(
        "next_step",
        state={
            "has_observation": True,
            "profile_ready": True,
            "eligibility_done": False,
        },
    )
    assert eligibility["data"]["phase"] == "check_eligibility"

    fill = agent.run(
        "next_step",
        state={
            "has_observation": True,
            "profile_ready": True,
            "eligibility_done": True,
            "filled": False,
        },
    )
    assert fill["data"]["phase"] == "fill_application"

    verify = agent.run(
        "next_step",
        state={
            "has_observation": True,
            "profile_ready": True,
            "eligibility_done": True,
            "filled": True,
            "verified": False,
        },
    )
    assert verify["data"]["phase"] == "verify_application"

    done = agent.run(
        "next_step",
        state={
            "has_observation": True,
            "profile_ready": True,
            "eligibility_done": True,
            "filled": True,
            "verified": True,
        },
    )
    assert done["data"]["phase"] == "done"

    handoff = agent.run(
        "next_step",
        state={
            "has_observation": True,
            "profile_ready": True,
            "eligibility_done": True,
            "filled": True,
            "handoff_required": True,
            "stop_reason": "otp",
        },
    )
    assert handoff["data"]["phase"] == "user_handoff"
    assert handoff["data"]["needs_user"] is True
    assert handoff["data"]["reason"] == "otp"


def test_understand_form_prefers_page_intelligence():
    agent = FormBharatAgent(provider=NullModelProvider())
    observation = {
        "url": "http://127.0.0.1/practice",
        "title": "Practice application",
        "fields": [
            {
                "kind": "input",
                "type": "text",
                "label": "Full Name",
                "name": "full_name",
                "id": "full_name",
            },
            {
                "kind": "input",
                "type": "email",
                "label": "Email",
                "name": "email",
                "id": "email",
            },
            {
                "kind": "input",
                "type": "tel",
                "label": "Mobile",
                "name": "mobile",
                "id": "mobile",
            },
        ],
        "evidence": {"read": True, "protected": False, "reasons": []},
    }
    result = agent.run("understand_form", observation=observation)
    assert result["success"] is True
    assert result["data"]["source"] == "page_intelligence"
    analysis = result["data"]["analysis"]
    assert isinstance(analysis, dict)
    assert "fields" in analysis
    # Never echo synthetic profile values through understand_form.
    assert FIXTURE_EMAIL not in str(result)
    assert FIXTURE_MOBILE not in str(result)


# --- Local BrowserSession fill + verify ------------------------------------


def test_practice_fill_and_verify_safe_fields_on_simple_page(tmp_path):
    _require_edge()
    page = tmp_path / "practice-form.html"
    page.write_text(_simple_form_html(), encoding="utf-8")
    browser = BrowserSession()
    try:
        browser.open(page.as_uri())
        report = browser.fill_and_verify_safe_fields(browser._page, PRACTICE_PROFILE)
        live = _snapshot_fields(browser._page)

        assert report["filled_attempted"] is True
        assert report["handoff"] is False
        assert report["verified_count"] >= 1
        assert live["submitted"] is False
        assert live["full_name"] or live["email"] or live["mobile"]
        # OTP/captcha not on this page; Final Submit must not have fired.
        assert not _live_submitted(browser._page)
    finally:
        browser.close()


def test_practice_verify_filled_fields_reports_verified(tmp_path):
    _require_edge()
    page = tmp_path / "practice-verify.html"
    page.write_text(_simple_form_html(), encoding="utf-8")
    browser = BrowserSession()
    try:
        browser.open(page.as_uri())
        browser._page.fill("#full_name", FIXTURE_NAME)
        browser._page.fill("#email", FIXTURE_EMAIL)
        browser._page.fill("#mobile", FIXTURE_MOBILE)
        report = browser.verify_filled_fields(
            browser._page,
            [
                {
                    "id": "full_name",
                    "profile_key": "name",
                    "value": FIXTURE_NAME,
                    "type": "text",
                },
                {
                    "id": "email",
                    "profile_key": "email",
                    "value": FIXTURE_EMAIL,
                    "type": "email",
                },
                {
                    "id": "mobile",
                    "profile_key": "mobile",
                    "value": FIXTURE_MOBILE,
                    "type": "tel",
                },
            ],
        )
        verified_count = len(report.get("verified") or [])
        assert verified_count >= 1
        assert not _live_submitted(browser._page)
    finally:
        browser.close()


def test_practice_apply_ai_guide_then_agent_next_step(tmp_path):
    _require_edge()
    page = tmp_path / "practice-guide.html"
    page.write_text(_simple_form_html(), encoding="utf-8")
    browser = BrowserSession()
    agent = FormBharatAgent(provider=NullModelProvider())
    try:
        browser.open(page.as_uri())
        assist = browser.apply_ai_guide(PRACTICE_PROFILE, proposer=_no_model)
        live = _snapshot_fields(browser._page)

        # Assist result present → submitted stays false (no Final Submit).
        assert assist is not None
        if isinstance(assist, dict):
            assert assist.get("submitted", False) is False
        assert live["submitted"] is False
        filled = bool(live["full_name"] or live["email"] or live["mobile"])
        assert filled is True
        # Continue does not navigate; universal workflow may end in bounded_retry
        # handoff after fills — that is not Final Submit.
        assert not _live_submitted(browser._page)

        step = agent.run(
            "next_step",
            state={
                "has_observation": True,
                "profile_ready": True,
                "eligibility_done": True,
                "filled": filled,
                "verified": False,
                "handoff_required": bool(browser._handoff_required),
                "stop_reason": str(getattr(browser, "_pause_reason", "") or ""),
            },
        )
        assert step["success"] is True
        if browser._handoff_required:
            assert step["data"]["phase"] == "user_handoff"
            assert step["data"]["needs_user"] is True
        else:
            assert step["data"]["phase"] == "verify_application"
    finally:
        browser.close()


def test_practice_otp_captcha_page_triggers_handoff():
    """OTP/CAPTCHA challenge page → human handoff (test_universal_form pattern)."""
    _require_edge()
    base, requests, stop = _serve({"/": _simple_form_html(), "/check": _challenge_html()})
    browser = BrowserSession()
    agent = FormBharatAgent(provider=NullModelProvider())
    try:
        browser.open(base + "/")
        assist_form = browser.apply_ai_guide(PRACTICE_PROFILE, proposer=_no_model)
        live = _snapshot_fields(browser._page)
        assert live["submitted"] is False
        if isinstance(assist_form, dict):
            assert assist_form.get("submitted", False) is False
        assert not any(method == "POST" for method, _path in requests)

        # open() clears prior handoff; challenge page must re-trigger it.
        browser.open(base + "/check")
        assist = browser.apply_ai_guide(PRACTICE_PROFILE, proposer=_no_model)
        assert browser._actor == "human"
        assert browser._handoff_required is True
        assert browser._page.locator("#otp").input_value() == ""
        assert browser._page.locator("#captcha").input_value() == ""
        if isinstance(assist, dict):
            assert assist.get("submitted", False) is False
        assert not any(method == "POST" for method, _path in requests)

        step = agent.run(
            "next_step",
            state={
                "has_observation": True,
                "profile_ready": True,
                "eligibility_done": True,
                "filled": True,
                "handoff_required": True,
                "page_protected": True,
                "stop_reason": "otp",
            },
        )
        assert step["data"]["phase"] == "user_handoff"
        assert step["data"]["needs_user"] is True
    finally:
        browser.close()
        stop()
