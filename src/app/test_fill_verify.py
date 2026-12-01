"""Mandatory fill → readback → mismatch clearing for BrowserSession."""

from app.browser import BrowserSession
from app.fill_semantics import (
    is_blocked_autofill_control,
    readback_matches,
    verify_mismatch_entry,
)


FIXTURE_PIN = "226410"
FIXTURE_NAME = "SHIV"
FIXTURE_SURNAME = "SINGH"
FIXTURE_MOBILE = "9015085550"


def _session():
    browser = BrowserSession.__new__(BrowserSession)
    browser._satisfied = []
    browser._skipped = []
    browser._handoff_required = False
    browser._actor = "ai"
    return browser


def test_verify_mismatch_entry_reason_codes_only():
    row = verify_mismatch_entry("pincode", "pincode_has_letters")
    assert row == {"id": "pincode", "reason": "pincode_has_letters"}
    assert FIXTURE_SURNAME not in str(row)
    assert FIXTURE_PIN not in str(row)


def test_blocked_autofill_control_detects_otp_captcha_password():
    assert is_blocked_autofill_control({"id": "otp", "label": "One time password"}) is True
    assert is_blocked_autofill_control({"id": "captchaImg", "name": "captcha"}) is True
    assert is_blocked_autofill_control({"id": "pwd", "type": "password"}) is True
    assert is_blocked_autofill_control({"id": "fname", "label": "First Name"}) is False


def test_verify_filled_fields_verifies_and_clears_mismatch(monkeypatch):
    browser = _session()
    dom = {"fname": FIXTURE_NAME, "pincode": FIXTURE_SURNAME, "mobileNumber": FIXTURE_MOBILE}
    cleared = []

    monkeypatch.setattr(
        browser,
        "_read_control_value",
        lambda _page, info: dom.get(str((info or {}).get("id") or ""), ""),
    )

    def _clear(_page, info):
        field_id = str((info or {}).get("id") or "")
        cleared.append(field_id)
        if field_id in dom:
            dom[field_id] = ""
            return True
        return False

    monkeypatch.setattr(browser, "_clear_control_value", _clear)

    report = browser.verify_filled_fields(
        object(),
        [
            {"id": "fname", "profile_key": "name", "value": FIXTURE_NAME, "type": "text"},
            {"id": "pincode", "profile_key": "pincode", "value": FIXTURE_PIN, "type": "text"},
            {"id": "mobileNumber", "profile_key": "mobile", "value": FIXTURE_MOBILE, "type": "text"},
            {"id": "otp", "profile_key": "otp", "value": "123456", "type": "text"},
            {"profile_key": "email", "value": "a@b.com"},
        ],
    )

    assert report["verified"] == ["fname", "mobileNumber"]
    assert [row["id"] for row in report["mismatched"]] == ["pincode"]
    assert report["mismatched"][0]["reason"]
    assert "value" not in report["mismatched"][0]
    assert FIXTURE_SURNAME not in str(report["mismatched"])
    assert FIXTURE_PIN not in str(report["mismatched"])
    assert any(row["id"] == "otp" and row["reason"] == "blocked_control" for row in report["skipped"])
    assert any(row["reason"] == "missing_id" for row in report["skipped"])
    assert "pincode" in cleared
    assert dom["pincode"] == ""
    assert dom["fname"] == FIXTURE_NAME


def test_verify_does_not_clear_select_on_mismatch(monkeypatch):
    browser = _session()
    cleared = []
    # Non-place select so readback_matches fails on value inequality (place/gender
    # intentionally allow coded portal values).
    monkeypatch.setattr(browser, "_read_control_value", lambda *_a, **_k: "Diploma")
    monkeypatch.setattr(
        browser,
        "_clear_control_value",
        lambda _page, info: cleared.append(str((info or {}).get("id") or "")) or True,
    )

    report = browser.verify_filled_fields(
        object(),
        [{
            "id": "eduQual",
            "profile_key": "qualification",
            "value": "Graduate",
            "kind": "select",
            "type": "select",
        }],
    )

    assert report["verified"] == []
    assert report["mismatched"][0]["id"] == "eduQual"
    assert cleared == []


def test_fill_and_verify_safe_fields_combined_report(monkeypatch):
    browser = _session()
    monkeypatch.setattr(browser, "_fill_safe_profile_fields", lambda *_a, **_k: True)
    monkeypatch.setattr(
        browser,
        "_expectations_from_safe_fill",
        lambda *_a, **_k: [
            {"id": "fname", "profile_key": "name", "value": FIXTURE_NAME, "type": "text"},
            {"id": "pincode", "profile_key": "pincode", "value": FIXTURE_PIN, "type": "text"},
        ],
    )
    monkeypatch.setattr(
        browser,
        "verify_filled_fields",
        lambda *_a, **_k: {
            "verified": ["fname"],
            "mismatched": [{"id": "pincode", "reason": "readback_mismatch"}],
            "skipped": [],
        },
    )

    report = browser.fill_and_verify_safe_fields(object(), {"name": FIXTURE_NAME})
    assert report["filled_attempted"] is True
    assert report["verified_count"] == 1
    assert report["mismatched_count"] == 1
    assert report["handoff"] is False
    assert report["verified"] == ["fname"]
    assert report["mismatched"][0] == {"id": "pincode", "reason": "readback_mismatch"}


def test_fill_and_verify_respects_existing_handoff(monkeypatch):
    browser = _session()
    browser._handoff_required = True
    monkeypatch.setattr(browser, "_fill_safe_profile_fields", lambda *_a, **_k: False)
    monkeypatch.setattr(browser, "_expectations_from_safe_fill", lambda *_a, **_k: [])
    monkeypatch.setattr(
        browser,
        "verify_filled_fields",
        lambda *_a, **_k: {"verified": [], "mismatched": [], "skipped": []},
    )

    report = browser.fill_and_verify_safe_fields(object(), {"name": FIXTURE_NAME})
    assert report["filled_attempted"] is False
    assert report["handoff"] is True
    assert report["verified_count"] == 0
    assert report["mismatched_count"] == 0


def test_rto_and_qualification_still_rejected_by_semantics():
    from app.fill_semantics import accept_fill_value

    assert accept_fill_value("district", "Fatehpur", {"id": "licenceFromRTO"})[0] is False
    assert accept_fill_value("name", "Graduate", {"id": "eduQual"})[0] is False


def test_edge_verify_clears_contaminated_pincode(tmp_path):
    page = tmp_path / "verify.html"
    page.write_text(
        """<!DOCTYPE html><html><body>
        <label for="fname">First Name</label>
        <input id="fname" name="fname" type="text" value="SHIV">
        <label for="pincode">Pin Code</label>
        <input id="pincode" name="pincode" type="text" value="SINGH">
        <label for="otp">OTP</label>
        <input id="otp" name="otp" type="text" value="">
        </body></html>
        """,
        encoding="utf-8",
    )
    browser = BrowserSession()
    try:
        browser.open(page.as_uri())
        report = browser.verify_filled_fields(
            browser._page,
            [
                {"id": "fname", "profile_key": "name", "value": FIXTURE_NAME, "type": "text"},
                {"id": "pincode", "profile_key": "pincode", "value": FIXTURE_PIN, "type": "text"},
                {"id": "otp", "profile_key": "otp", "value": "999999", "type": "text"},
            ],
        )
        values = browser._page.evaluate(
            """() => ({
                fname: document.getElementById("fname").value,
                pincode: document.getElementById("pincode").value,
                otp: document.getElementById("otp").value
            })"""
        )
        assert report["verified"] == ["fname"]
        assert report["mismatched"][0]["id"] == "pincode"
        assert "value" not in report["mismatched"][0]
        assert any(row["reason"] == "blocked_control" for row in report["skipped"])
        assert values["fname"] == FIXTURE_NAME
        assert values["pincode"] == ""
        assert values["otp"] == ""
        # Fixture-only PII checks — never assert live secrets beyond fixtures.
        assert readback_matches("pincode", FIXTURE_PIN, FIXTURE_SURNAME, {"id": "pincode"})[0] is False
    finally:
        browser.close()


def test_edge_fill_and_verify_safe_fields_on_local_form(tmp_path):
    page = tmp_path / "fill_verify.html"
    page.write_text(
        """<!DOCTYPE html><html><body>
        <label for="fname">First Name</label>
        <input id="fname" name="fname" type="text">
        <label for="mobileNumber">Mobile Number</label>
        <input id="mobileNumber" name="mobileNumber" type="text">
        <label for="pincode">Pin Code</label>
        <input id="pincode" name="pincode" type="text">
        <label for="otp">OTP</label>
        <input id="otp" name="otp" type="text">
        <label for="licenceFromRTO">Licence From RTO</label>
        <select id="licenceFromRTO" name="licenceFromRTO">
          <option value="">Select</option>
          <option value="UP16">UP16</option>
        </select>
        </body></html>
        """,
        encoding="utf-8",
    )
    profile = {
        "name": "SHIV SINGH",
        "mobile": FIXTURE_MOBILE,
        "pincode": FIXTURE_PIN,
        "district": "Fatehpur",
    }
    browser = BrowserSession()
    try:
        browser.open(page.as_uri())
        report = browser.fill_and_verify_safe_fields(browser._page, profile)
        values = browser._page.evaluate(
            """() => ({
                fname: document.getElementById("fname").value,
                mobile: document.getElementById("mobileNumber").value,
                pincode: document.getElementById("pincode").value,
                otp: document.getElementById("otp").value,
                rto: document.getElementById("licenceFromRTO").value
            })"""
        )
        assert report["filled_attempted"] is True
        assert report["handoff"] is False
        assert report["mismatched_count"] == 0
        assert values["fname"] == FIXTURE_NAME
        assert values["mobile"] == FIXTURE_MOBILE
        assert values["pincode"] == FIXTURE_PIN
        assert values["otp"] == ""
        assert values["rto"] == ""
        assert report["verified_count"] >= 1
    finally:
        browser.close()
