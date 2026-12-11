"""Real assist_verified_profile fill on a local HTTP page, judged by DOM readback.

Login and the Rs 20 confirm path stay in place. The page is served on 127.0.0.1
so the App Fill path reaches apply_ai_guide. OTP, captcha, payment, and final
submit stay empty.
"""

import http.server
import threading
from pathlib import Path

import pytest

PAGE = """<!DOCTYPE html>
<html><body>
<form onsubmit="window.__submitted = true; return false;">
  <label for="applicant">Applicant Name</label>
  <input id="applicant" name="applicant" type="text">
  <label for="father_name">Father Name</label>
  <input id="father_name" name="father_name" type="text">
  <label for="dateOfBirth">Date of Birth</label>
  <input id="dateOfBirth" name="dateOfBirth" type="text">
  <label for="dob_iso">DOB</label>
  <input id="dob_iso" name="dob_iso" type="date">
  <label for="presDistrict">District</label>
  <select id="presDistrict" name="presDistrict">
    <option value="">Select</option>
    <option value="Fatehpur">Fatehpur</option>
  </select>
  <label for="licenceFromRTO">RTO</label>
  <select id="licenceFromRTO" name="licenceFromRTO">
    <option value="">Select</option>
    <option value="RTO Fatehpur">RTO Fatehpur</option>
    <option value="ARTO Fatehpur">ARTO Fatehpur</option>
  </select>
  <label for="otp">OTP</label>
  <input id="otp" name="otp" type="text">
  <label for="captcha">Captcha</label>
  <input id="captcha" name="captcha" type="text">
  <label for="fee">Payment</label>
  <input id="fee" name="fee" type="text">
  <button type="submit" id="submit_application">Submit</button>
</form>
</body></html>
"""

PROFILE = {
    "name": "Asha Singh",
    "father_name": "Ajit Singh",
    "dob": "1994-04-13",
    "email": "asha@example.com",
    "mobile": "6000000099",
    "address": "House 12",
    "state": "Uttar Pradesh",
    "district": "Fatehpur",
    "pincode": "226001",
}


def _readback(page):
    return page.evaluate(
        """() => {
            const value = (id) => {
                const node = document.getElementById(id);
                return node ? node.value : null;
            };
            return {
                applicant: value("applicant"),
                father_name: value("father_name"),
                dateOfBirth: value("dateOfBirth"),
                dob_iso: value("dob_iso"),
                district: value("presDistrict"),
                rto: value("licenceFromRTO"),
                otp: value("otp"),
                captcha: value("captcha"),
                fee: value("fee"),
                submitted: window.__submitted === true
            };
        }"""
    )


def test_app_fill_readback_keeps_people_dates_and_human_gates(tmp_path, monkeypatch):
    pytest.importorskip("playwright.sync_api", reason="Playwright is not installed")
    from app.browser import Browser

    if not Path(Browser._EDGE_EXECUTABLE).exists():
        pytest.fail("Microsoft Edge is not installed; this browser regression did not run")

    from app import document_vault, profile, verified_profile
    from app.browser import BrowserSession
    from app.rendered_assist import assist_verified_profile
    from app.test_payment_support import grant_paid, signed_in

    database = tmp_path / "formbharat.db"
    storage = tmp_path / "documents"
    storage.mkdir()
    monkeypatch.setattr(profile, "DB_PATH", database)
    monkeypatch.setattr(verified_profile, "DB_PATH", database)
    monkeypatch.setattr(document_vault, "DB_PATH", str(database))
    monkeypatch.setattr(document_vault, "STORAGE_DIR", str(storage))
    document_vault.init_db()
    verified_profile.save_verified_profile(PROFILE, profile_id=1, verified=True)

    class _Quiet(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            body = PAGE.encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, format, *args):
            return

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Quiet)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    page_url = f"http://127.0.0.1:{server.server_address[1]}/application.html"
    session = BrowserSession()
    login = signed_in(1)
    login.__enter__()
    try:
        application_id = grant_paid(monkeypatch, database)
        result = assist_verified_profile(
            session,
            page_url,
            1,
            application_id=application_id,
            vacancy_id=1,
        )
        live = _readback(session._page)
    finally:
        login.__exit__(None, None, None)
        session.close()
        server.shutdown()

    assert result["verified_profile"] is True
    assert result["submitted"] is False
    assert result.get("execution_path") == "agent_loop.run_cycle"
    assert live["applicant"] == "Asha Singh"
    assert live["father_name"] == "Ajit Singh"
    assert live["applicant"] != live["father_name"]
    assert live["dateOfBirth"] == "13-04-1994"
    assert live["dob_iso"] == "1994-04-13"
    assert live["district"] == "Fatehpur"
    assert live["rto"] == ""
    assert live["otp"] == ""
    assert live["captcha"] == ""
    assert live["fee"] == ""
    assert live["submitted"] is False
    assert result.get("blocked") is not True
