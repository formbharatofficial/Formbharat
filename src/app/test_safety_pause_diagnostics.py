"""Read-only safety-pause diagnostics. No network. No private field values."""

from __future__ import annotations

import json

from app.browser import BrowserSession
from app.safety_controller import (
    append_safety_pause_diagnostic,
    build_safety_pause_record,
    sanitize_diagnostic_text,
    sanitize_diagnostic_url,
)


def test_sanitize_url_drops_query_and_fragment():
    assert (
        sanitize_diagnostic_url(
            "https://sarathi.parivahan.gov.in/sarathiservice/home.do?token=abc#frag"
        )
        == "https://sarathi.parivahan.gov.in/sarathiservice/home.do"
    )


def test_sanitize_text_redacts_privacy_looking_tokens():
    assert sanitize_diagnostic_text("ISSUE OF LEARNERS LICENCE") == "ISSUE OF LEARNERS LICENCE"
    assert sanitize_diagnostic_text("mobile 9000000001") == "[redacted]"
    assert sanitize_diagnostic_text("Aadhaar verification") == "[redacted]"
    assert sanitize_diagnostic_text("enter OTP here") == "[redacted]"


def test_build_record_keeps_label_and_reason_without_field_values():
    record = build_safety_pause_record(
        pause_reason="user_handoff_click_not_allowlisted",
        page_url="https://example.gov.in/page?session=secret",
        page_title="Home",
        action="click",
        target="ISSUE OF LEARNERS LICENCE",
        control={
            "label": "ISSUE OF LEARNERS LICENCE",
            "kind": "button",
            "type": "button",
            "href": "",
            "value": "SHOULD_NOT_APPEAR_9000000001",
        },
        decision="denied",
    )
    assert record["proposed_action"] == "click"
    assert record["target_label"] == "ISSUE OF LEARNERS LICENCE"
    assert record["pause_reason"] == "user_handoff_click_not_allowlisted"
    assert record["safety_decision"] == "denied"
    assert "session=secret" not in record["page_url"]
    blob = json.dumps(record)
    assert "9000000001" not in blob
    assert "SHOULD_NOT_APPEAR" not in blob


def test_denied_navigation_click_records_pause_evidence(monkeypatch, tmp_path):
    diag = tmp_path / "diag"
    monkeypatch.setenv("FORMBHARAT_DIAGNOSTICS_DIR", str(diag))
    page = tmp_path / "home.html"
    page.write_text(
        """<!DOCTYPE html><html><head><title>Sarathi Home</title></head><body>
        <input id="aadhaar" name="aadhaar" value="123412341234">
        <input id="mobile" name="mobile" value="9000000001">
        <button type="button">ISSUE OF LEARNERS LICENCE</button>
        <a href="/next">Continue</a>
        </body></html>""",
        encoding="utf-8",
    )
    browser = BrowserSession()
    try:
        browser.open(page.resolve().as_uri())
        allowed, reason, info = browser._authorize(
            browser._live_page(), "click", "ISSUE OF LEARNERS LICENCE"
        )
        assert allowed is False
        assert reason == "user_handoff_click_not_allowlisted"
        assert browser._handoff_required is True
        pause = browser.last_safety_pause()
        assert pause is not None
        assert pause["proposed_action"] == "click"
        assert pause["target_label"] == "ISSUE OF LEARNERS LICENCE"
        assert pause["pause_reason"] == "user_handoff_click_not_allowlisted"
        assert pause["safety_decision"] == "denied"
        assert "Sarathi Home" in pause["page_title"]
        log_file = diag / "safety_pauses.jsonl"
        assert log_file.is_file()
        line = log_file.read_text(encoding="utf-8").strip().splitlines()[-1]
        saved = json.loads(line)
        assert saved["target_label"] == "ISSUE OF LEARNERS LICENCE"
        assert saved["pause_reason"] == "user_handoff_click_not_allowlisted"
        assert "123412341234" not in line
        assert "9000000001" not in line
    finally:
        browser.close()


def test_append_diagnostic_never_raises(monkeypatch, tmp_path):
    monkeypatch.setenv("FORMBHARAT_DIAGNOSTICS_DIR", str(tmp_path / "missing" / "nested"))
    path = append_safety_pause_diagnostic(
        build_safety_pause_record(
            pause_reason="user_handoff_protected_page",
            page_url="https://example.gov.in/x",
            action="click",
            target="Continue",
        )
    )
    assert path is not None
    assert path.is_file()
