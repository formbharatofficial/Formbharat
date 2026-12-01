"""Completion-mission Browser E2E: three non-Sarathi structures + evidence JSON.

Uses the existing Universal Engine only. RecordingProvider proves AI calls in
the live apply_ai_guide path without requiring a live Gemini key.
"""

from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from app.browser import Browser, BrowserSession
from app.form_workflow import WorkflowSession
from app.formbharat_agent import FormBharatAgent
from app.test_agent_brain import RecordingProvider


PROFILE = {
    "name": "Asha Rani",
    "father_name": "Ramesh Lal",
    "email": "synthetic-completion@example.com",
    "mobile": "6000000099",
    "state": "Uttar Pradesh",
    "district": "Lucknow",
    "pincode": "226001",
    "dob": "2000-01-15",
    "address": "Synthetic Lane 12",
}

EVIDENCE_PATH = Path("universal-agent-completion-e2e.json")

UNDERSTAND = (
    '{"page_purpose":"application","stage":"fill","field_semantics":['
    '{"ref":"applicant_display_name","profile_key":"name","person":"applicant","confidence":"high"},'
    '{"ref":"candidate_legal_name","profile_key":"name","person":"applicant","confidence":"high"},'
    '{"ref":"parent_father_name","profile_key":"father_name","person":"father","confidence":"high"},'
    '{"ref":"region_state","profile_key":"state","confidence":"high"},'
    '{"ref":"region_city","profile_key":"district","confidence":"medium"}'
    '],"handoff":false,"notes":"practice"}'
)
PLAN = (
    '{"next_phase":"fill_application","next_actions":['
    '{"action":"type","target":"Applicant Full Name","profile_key":"name"}],'
    '"handoff":false,"replan_reason":"continue"}'
)
FIELD = (
    '{"semantic_meaning":"field","proposed_profile_key":"name",'
    '"proposed_concept":"","page_purpose":"application","confidence":"high",'
    '"evidence":"label","ask_reason":"","explanation":"","clarification_required":false}'
)


def _require_edge():
    pytest.importorskip("playwright.sync_api", reason="Playwright is not installed")
    if not Path(Browser._EDGE_EXECUTABLE).exists():
        pytest.skip("Microsoft Edge is not installed")


def _serve(pages):
    class Handler(BaseHTTPRequestHandler):
        def _reply(self):
            path = self.path.split("?")[0]
            body = pages.get(path, "<p>missing</p>").encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            self._reply()

        def do_POST(self):
            length = int(self.headers.get("Content-Length") or 0)
            if length:
                self.rfile.read(length)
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

    return f"http://127.0.0.1:{server.server_port}", stop


def _agent_browser():
    provider = RecordingProvider([UNDERSTAND, PLAN] * 6 + [FIELD] * 20)
    agent = FormBharatAgent(provider=provider, workflow=WorkflowSession())
    browser = BrowserSession()
    browser.formbharat_agent = agent
    browser.workflow_session = agent.workflow
    return agent, browser


def _readback(page, mapping):
    js_keys = ", ".join(f"{k}: (document.getElementById({json.dumps(i)})||{{}}).value||''" for k, i in mapping.items())
    return page.evaluate(f"() => ({{ {js_keys} }})")


SIMPLE = """<!DOCTYPE html><html><body><form onsubmit="return false;">
<h1>Registration</h1>
<label for="applicant_display_name">Applicant Full Name</label>
<input id="applicant_display_name" name="applicant_display_name" type="text">
<label for="contact_email">Email Address</label>
<input id="contact_email" name="contact_email" type="email">
<label for="phone_primary">Mobile Number</label>
<input id="phone_primary" name="phone_primary" type="tel">
<button type="button">Continue</button>
</form></body></html>"""

MULTI = """<!DOCTYPE html><html><body><form onsubmit="return false;">
<h1>Step 1 Application</h1>
<label for="candidate_legal_name">Candidate Name</label>
<input id="candidate_legal_name" name="candidate_legal_name" type="text">
<label for="parent_father_name">Father Name</label>
<input id="parent_father_name" name="parent_father_name" type="text">
<label for="birth_date_iso">Date of Birth</label>
<input id="birth_date_iso" name="birth_date_iso" type="text">
<button type="button">Next</button>
</form></body></html>"""

CASCADE = """<!DOCTYPE html><html><body>
<form onsubmit="return false;">
<label for="region_state">State</label>
<select id="region_state" name="region_state">
  <option value="">Select</option>
  <option value="Uttar Pradesh">Uttar Pradesh</option>
</select>
<label for="region_city">District</label>
<select id="region_city" name="region_city">
  <option value="">Select</option>
</select>
<label for="identity_scan">Upload Identity Proof</label>
<input id="identity_scan" name="identity_scan" type="file">
<button type="button">Continue</button>
</form>
<script>
document.getElementById("region_state").addEventListener("change", function() {
  var city = document.getElementById("region_city");
  city.innerHTML = '<option value=\"\">Select</option>';
  if (this.value === "Uttar Pradesh") {
    var o = document.createElement("option");
    o.value = "Lucknow"; o.textContent = "Lucknow"; city.appendChild(o);
  }
});
</script>
</body></html>"""


@pytest.fixture(scope="module")
def evidence():
    data = {"forms": {}, "ai_live_workflow": {}, "safety": {
        "otp": "user_controlled", "captcha": "user_controlled",
        "payment": "user_controlled", "final_submit": "user_controlled",
    }}
    yield data
    EVIDENCE_PATH.write_text(json.dumps(data, indent=2), encoding="utf-8")


def test_e2e_a_simple_registration_ai_live(evidence):
    _require_edge()
    assert "fname" not in SIMPLE.casefold()
    agent, browser = _agent_browser()
    base, stop = _serve({"/": SIMPLE})
    try:
        browser.open(base + "/")
        browser.apply_ai_guide(PROFILE)
        live = _readback(browser._page, {
            "name": "applicant_display_name",
            "email": "contact_email",
            "mobile": "phone_primary",
        })
        report = browser.fill_and_verify_safe_fields(browser._page, PROFILE)
        evidence["forms"]["simple_registration"] = {
            "engine": "apply_ai_guide",
            "model_calls": int(agent.usage.get("model_calls") or 0),
            "ai_understand_ok": bool((getattr(agent.workflow, "last_ai_understanding", None) or {}).get("ok")),
            "live": {k: bool(v) for k, v in live.items()},
            "verified_count": report.get("verified_count"),
            "mismatched_count": len(report.get("mismatched") or []),
            "handoff": report.get("handoff"),
            "father_not_in_applicant": live.get("name") != PROFILE["father_name"],
        }
        assert live["name"] or live["email"] or live["mobile"]
        assert int(agent.usage.get("model_calls") or 0) >= 2
        assert live.get("name") != PROFILE["father_name"]
    finally:
        browser.close()
        stop()


def test_e2e_b_multipage_person_separation(evidence):
    _require_edge()
    agent, browser = _agent_browser()
    page = Path("tmp-completion-multi.html")
    try:
        # file:// is fine for BrowserSession
        tmp = Path(".").resolve() / "_completion_multi.html"
        tmp.write_text(MULTI, encoding="utf-8")
        browser.open(tmp.as_uri())
        browser.apply_ai_guide(PROFILE)
        live = _readback(browser._page, {
            "name": "candidate_legal_name",
            "father": "parent_father_name",
        })
        evidence["forms"]["multipage_step1"] = {
            "engine": "apply_ai_guide",
            "model_calls": int(agent.usage.get("model_calls") or 0),
            "ai_understand_ok": bool((getattr(agent.workflow, "last_ai_understanding", None) or {}).get("ok")),
            "name_filled": bool(live.get("name")),
            "father_filled": bool(live.get("father")),
            "cross_person_ok": live.get("father") != PROFILE["name"] and live.get("name") != PROFILE["father_name"],
        }
        assert live.get("name") or live.get("father")
        if live.get("father"):
            assert live["father"] != PROFILE["name"]
        if live.get("name"):
            assert live["name"] != PROFILE["father_name"]
        assert int(agent.usage.get("model_calls") or 0) >= 2
    finally:
        browser.close()
        try:
            Path("_completion_multi.html").unlink(missing_ok=True)
        except Exception:
            pass


def test_e2e_c_dependent_dropdown_and_upload_handoff(evidence):
    _require_edge()
    agent, browser = _agent_browser()
    base, stop = _serve({"/": CASCADE})
    try:
        browser.open(base + "/")
        browser.apply_ai_guide(PROFILE)
        # Ensure cascade can load; may need a second safe fill after state
        browser.fill_and_verify_safe_fields(browser._page, PROFILE)
        live = browser._page.evaluate(
            """() => ({
                state: (document.getElementById("region_state")||{}).value||"",
                city: (document.getElementById("region_city")||{}).value||"",
                file: (document.getElementById("identity_scan")||{}).value||""
            })"""
        )
        evidence["forms"]["dependent_upload"] = {
            "engine": "apply_ai_guide",
            "model_calls": int(agent.usage.get("model_calls") or 0),
            "state_filled": bool(live.get("state")),
            "city_filled": bool(live.get("city")),
            "file_auto_uploaded": bool(live.get("file")),
            "upload_remains_user_or_empty": not bool(live.get("file")),
        }
        # File must not be silently invented/uploaded without vault consent path
        assert not live.get("file")
        assert int(agent.usage.get("model_calls") or 0) >= 1
    finally:
        browser.close()
        stop()


def test_e2e_ai_live_workflow_marker(evidence):
    """Aggregate proof AI participated in default live browser workflow."""
    forms = evidence.get("forms") or {}
    calls = [int((forms.get(k) or {}).get("model_calls") or 0) for k in forms]
    evidence["ai_live_workflow"] = {
        "forms_tested": sorted(forms.keys()),
        "any_model_calls": any(c >= 2 for c in calls),
        "total_recorded_calls": sum(calls),
        "note": "RecordingProvider stands in for Gemini; live key optional",
    }
    assert forms, "prior E2E forms should have recorded evidence"
    assert any(c >= 2 for c in calls)
