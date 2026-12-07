"""Resume diagnostic regressions; local mocks only, no portal interaction."""

import json
import os
from unittest.mock import patch

from app.rendered_assist import _run_local_assist
from app.agent_loop import execute_validated_actions


class FakeBrowser:
    def __init__(self, category, clear, result=None, after_clear=None):
        self.category = category
        self.clear = clear
        self.after_clear = after_clear
        self.result = result or {"success": True, "agent_cycle_ok": True, "browser_report": {"verified_count": 2}}
        self.calls = []
        self._page = type("Page", (), {})()
        self._page.url = "https://portal.example/form"
        self.url = "https://portal.example/form"
        self._agent_execution_path = "agent_loop.run_cycle"
        self.workflow_session = None

    def _live_page(self):
        return self._page

    def _page_evidence(self, _page):
        return {"has_unfilled_otp": self.category == "otp_challenge", "has_otp_control": self.category == "otp_challenge", "has_unfilled_captcha": self.category == "captcha_challenge", "has_captcha_control": self.category == "captcha_challenge"}

    def _page_has_portal_profile_ids(self, _page):
        return self.category == "application_form"

    def _page_looks_like_otp_challenge(self, _page):
        return self.category == "otp_challenge"

    def page_looks_blocked(self, _page=None):
        return False

    def resume_when_clear(self):
        self.calls.append("resume_when_clear")
        if self.clear and self.after_clear:
            self.category = self.after_clear
        return self.clear

    def resume(self, app_confirmed=False):
        self.calls.append(("resume", app_confirmed))
        return {"resumed": self.category not in {"stale_or_error", "otp_challenge", "captcha_challenge"}, "reason": "challenge_still_present" if self.category in {"otp_challenge", "captcha_challenge"} else "browser_page_error"}

    def read_current(self):
        return "<html><body><h1>Clear Application</h1></body></html>"

    def apply_ai_guide(self, *_args, **_kwargs):
        return self.read_current()

    def apply_filled(self, _filled):
        return None

    def field_report(self):
        return {"verified_count": 2}


def _run(browser=None, url="https://portal.example/form"):
    records = []
    sessions = {1: browser} if browser else {}
    payload = {"action": "resume", "profile_id": 1, "url": url}
    with patch("app.fill_fee.claim_agent_start", return_value=None), patch(
        "app.safety_controller.append_resume_diagnostic", side_effect=lambda row: records.append(dict(row))
    ), patch("app.rendered_assist.assist_verified_profile", side_effect=lambda current, *_a, **_kw: (
        setattr(current, "_last_agent_cycle", {"stages": {"observe": {"field_count": 2}, "act": {"ok": True}, "readback": {"required": True, "verified": 2}}})
        or {"success": True, "agent_cycle_ok": True, "browser_report": {"verified_count": 2}}
    )):
        result = _run_local_assist(payload, sessions, lambda: FakeBrowser("other_form", True))
    return result, records[-1], sessions


def test_otp_resume_same_session_reobserves_and_reaches_readback():
    browser = FakeBrowser("otp_challenge", True, after_clear="application_form")
    result, record, sessions = _run(browser)
    assert result["resumed"] is True
    assert sessions[1] is browser
    assert record["session_found"] and record["same_session"]
    assert record["same_page"] is True
    assert record["resume_when_clear_called"] and record["observation_started"]
    assert record["fill_cycle_started"] and record["readback_reached"]


def test_captcha_resume_records_block_reason():
    browser = FakeBrowser("captcha_challenge", False)
    result, record, _ = _run(browser)
    assert result["resumed"] is False
    assert record["page_category"] == "captcha_challenge"
    assert record["resume_decision"] == "challenge_still_present"
    assert record["stop_reason"] == "challenge_still_present"
    assert not record["observation_started"]


def test_captcha_completed_then_resumes_same_session_once():
    browser = FakeBrowser("captcha_challenge", True, after_clear="application_form")
    result, record, sessions = _run(browser)
    assert result["resumed"] is True
    assert sessions[1] is browser
    assert record["page_category"] == "captcha_challenge"
    assert record["same_session"] and record["observation_started"] and record["readback_reached"]
    assert record["same_page"] is True
    assert browser.calls.count("resume_when_clear") == 1


def test_stale_page_is_safely_rejected():
    browser = FakeBrowser("stale_or_error", False)
    browser.url = "chrome-error://chromewebdata/"
    browser._page.url = browser.url
    result, record, _ = _run(browser)
    assert result["resumed"] is False
    assert record["page_category"] == "stale_or_error"
    assert record["stop_reason"] == "browser_page_error"


def test_missing_browser_session_is_explicit():
    result, record, _ = _run()
    assert result["resumed"] is False
    assert result["reopened"] is False
    assert record["session_found"] is False
    assert record["same_session"] is False
    assert record["same_page"] is False
    assert record["reopened"] is False
    assert record["stop_reason"] == "browser_session_unavailable"


def test_diagnostic_contains_only_categorical_safe_fields():
    browser = FakeBrowser("application_form", True)
    _, record, _ = _run(browser)
    serialized = json.dumps(record).casefold()
    assert not any(secret in serialized for secret in ("otp_value", "captcha_value", "9000000000", "1990-01-01", "password", "private name", "private address"))
    assert set(record) == {"timestamp", "session_found", "same_session", "same_page", "page_category", "resume_decision", "resume_when_clear_called", "stop_reason", "observation_started", "fill_cycle_started", "readback_reached", "reopened"}


def test_written_field_is_not_verified_until_dom_readback_matches():
    class Browser:
        _handoff_required = False
        _submission_blocked = False
        url = "https://portal.example/form"

        def _live_page(self):
            return object()

        def _fill_safe_profile_fields(self, *_args, **_kwargs):
            return True

        def _expectations_from_safe_fill(self, *_args, **_kwargs):
            return [{"id": "fname", "profile_key": "name", "value": "Right"}]

        def _perform_action(self, *_args, **_kwargs):
            return True

        def verify_filled_fields(self, _page, expectations):
            assert expectations[0]["id"] == "fname"
            return {"verified": [], "mismatched": [{"id": "fname", "reason": "readback_mismatch"}], "skipped": []}

    result = {"verified": [], "failed": [], "skipped": [], "stages": {}}
    execute_validated_actions(
        Browser(), [], profile={"name": "Right"},
        observation={"url": "https://portal.example/form", "fields": []}, result=result,
    )
    assert result["verified"] == []
    assert result["failed"] == [{"target": "fname", "reason": "readback_mismatch"}]
