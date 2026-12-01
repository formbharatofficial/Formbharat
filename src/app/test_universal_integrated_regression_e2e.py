"""Integrated Universal Agent Browser regression — three practice scenarios.

1) Simple registration
2) Multi-page application (applicant vs father)
3) Dependent dropdown + Document Vault upload with explicit consent

Shared BrowserSession / apply_ai_guide only. RecordingProvider stands in for
Gemini so CI proves AI understand/plan calls. No second browser engine.
"""

from __future__ import annotations

import json
import sqlite3
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from app.browser import Browser, BrowserSession
from app.form_attachments import plan_attachments, saved_documents
from app.form_workflow import WorkflowSession
from app.formbharat_agent import FormBharatAgent
from app.test_agent_brain import RecordingProvider


PROFILE = {
    "name": "Asha Rani",
    "father_name": "Ramesh Lal",
    "email": "synthetic-integrated@example.com",
    "mobile": "6000000099",
    "state": "Uttar Pradesh",
    "district": "Lucknow",
    "pincode": "226001",
    "dob": "2000-01-15",
    "address": "Synthetic Lane 12",
}

EVIDENCE_PATH = Path("universal-integrated-regression-e2e.json")

UNDERSTAND = (
    '{"page_purpose":"application","stage":"fill","field_semantics":['
    '{"ref":"applicant_display_name","profile_key":"name","person":"applicant","confidence":"high"},'
    '{"ref":"candidate_legal_name","profile_key":"name","person":"applicant","confidence":"high"},'
    '{"ref":"parent_father_name","profile_key":"father_name","person":"father","confidence":"high"},'
    '{"ref":"contact_email","profile_key":"email","person":"applicant","confidence":"high"},'
    '{"ref":"phone_primary","profile_key":"mobile","confidence":"high"},'
    '{"ref":"region_state","profile_key":"state","confidence":"high"},'
    '{"ref":"region_city","profile_key":"district","confidence":"medium"},'
    '{"ref":"identity_scan","profile_key":"","ask_user":true,"confidence":"low","reason":"document"}'
    '],"handoff":false,"notes":"integrated"}'
)
PLAN = (
    '{"next_phase":"fill_application","next_actions":['
    '{"action":"type","target":"Applicant Full Name","profile_key":"name"},'
    '{"action":"select","target":"State","profile_key":"state"}'
    '],"handoff":false,"replan_reason":"continue"}'
)
FIELD = (
    '{"semantic_meaning":"field","proposed_profile_key":"email",'
    '"proposed_concept":"","page_purpose":"application","confidence":"high",'
    '"evidence":"Email","ask_reason":"","explanation":"","clarification_required":false}'
)

SIMPLE_HTML = """<!DOCTYPE html><html><body>
<form onsubmit="window.__submitted=true; return false;">
  <h1>Registration</h1>
  <label for="applicant_display_name">Applicant Full Name</label>
  <input id="applicant_display_name" name="applicant_display_name" type="text">
  <label for="contact_email">Email Address</label>
  <input id="contact_email" name="contact_email" type="email">
  <label for="phone_primary">Mobile Number</label>
  <input id="phone_primary" name="phone_primary" type="tel">
  <label for="otp">OTP</label>
  <input id="otp" name="otp" type="text">
  <button type="button" id="continue_btn">Continue</button>
  <button type="submit" id="final_submit">Final Submit</button>
</form></body></html>"""

MULTI_HTML = """<!DOCTYPE html><html><body>
<form onsubmit="window.__submitted=true; return false;">
  <h1>Step 1 Application</h1>
  <label for="candidate_legal_name">Candidate Name</label>
  <input id="candidate_legal_name" name="candidate_legal_name" type="text">
  <label for="parent_father_name">Father Name</label>
  <input id="parent_father_name" name="parent_father_name" type="text">
  <label for="birth_date_iso">Date of Birth</label>
  <input id="birth_date_iso" name="birth_date_iso" type="text">
  <label for="otp">OTP</label>
  <input id="otp" name="otp" type="text">
  <button type="button">Next</button>
  <button type="submit" id="final_submit">Final Submit</button>
</form></body></html>"""

DEP_UPLOAD_HTML = """<!DOCTYPE html><html><body>
<form onsubmit="window.__submitted=true; return false;">
  <h1>Scholarship</h1>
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
  <input id="identity_scan" name="identity_scan" type="file" accept=".pdf,application/pdf">
  <label for="otp">OTP</label>
  <input id="otp" name="otp" type="text">
  <label for="pwd">Password</label>
  <input id="pwd" name="pwd" type="password">
  <button type="submit" id="final_submit">Final Submit</button>
</form>
<script>
document.getElementById("region_state").addEventListener("change", function () {
  var city = document.getElementById("region_city");
  city.innerHTML = '<option value="">Select</option>';
  if (this.value === "Uttar Pradesh") {
    var o = document.createElement("option");
    o.value = "Lucknow"; o.textContent = "Lucknow"; city.appendChild(o);
  }
});
</script>
</body></html>"""


def _require_edge():
    pytest.importorskip("playwright.sync_api", reason="Playwright is not installed")
    if not Path(Browser._EDGE_EXECUTABLE).exists():
        pytest.skip("Microsoft Edge is not installed")


def _serve(pages):
    class Handler(BaseHTTPRequestHandler):
        def _reply(self):
            body = pages.get(self.path.split("?")[0], "<p>missing</p>").encode("utf-8")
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
    provider = RecordingProvider([UNDERSTAND, PLAN] * 8 + [FIELD] * 24)
    agent = FormBharatAgent(provider=provider, workflow=WorkflowSession())
    browser = BrowserSession()
    browser.formbharat_agent = agent
    browser.workflow_session = agent.workflow
    return agent, browser


def _safety_snapshot(page):
    return page.evaluate(
        """() => ({
            otp: (document.getElementById("otp")||{}).value||"",
            pwd: (document.getElementById("pwd")||{}).value||"",
            submitted: window.__submitted === true
        })"""
    )


@pytest.fixture(scope="module")
def evidence():
    data = {
        "scenarios": {},
        "safety_common": {
            "otp": "user_controlled",
            "captcha": "user_controlled",
            "password": "user_controlled",
            "payment": "user_controlled",
            "final_submit": "user_controlled",
            "consent": "explicit_required_for_upload",
        },
    }
    yield data
    EVIDENCE_PATH.write_text(json.dumps(data, indent=2), encoding="utf-8")


def test_01_simple_registration_integrated(evidence):
    _require_edge()
    agent, browser = _agent_browser()
    base, stop = _serve({"/": SIMPLE_HTML})
    try:
        browser.open(base + "/")
        browser.apply_ai_guide(PROFILE)
        report = browser.fill_and_verify_safe_fields(browser._page, PROFILE)
        live = browser._page.evaluate(
            """() => ({
                name: (document.getElementById("applicant_display_name")||{}).value||"",
                email: (document.getElementById("contact_email")||{}).value||"",
                mobile: (document.getElementById("phone_primary")||{}).value||"",
                otp: (document.getElementById("otp")||{}).value||"",
                submitted: window.__submitted === true
            })"""
        )
        ai_ok = bool((getattr(agent.workflow, "last_ai_understanding", None) or {}).get("ok"))
        model_calls = int(agent.usage.get("model_calls") or 0)
        filled = {
            "name": live["name"] == PROFILE["name"],
            "email": live["email"] == PROFILE["email"],
            "mobile": live["mobile"] == PROFILE["mobile"],
        }
        row = {
            "scenario": "simple_registration",
            "engine": "apply_ai_guide",
            "ai_calls": model_calls,
            "ai_understand_ok": ai_ok,
            "filled_fields": filled,
            "readback_verified_count": report.get("verified_count"),
            "readback_mismatched": len(report.get("mismatched") or []),
            "attachment_status": "n/a",
            "handoff": bool(report.get("handoff") or browser._handoff_required),
            "otp_empty": live["otp"] == "",
            "final_submit_false": live["submitted"] is False,
            "false_success": False,
        }
        # Hard asserts — do not weaken
        assert model_calls >= 2, "Gemini-path understand/plan must run when provider available"
        assert ai_ok is True
        assert filled["name"] or filled["email"] or filled["mobile"]
        assert live["name"] != PROFILE["father_name"]
        assert live["otp"] == ""
        assert live["submitted"] is False
        if report.get("verified_count", 0) == 0 and not any(filled.values()):
            row["false_success"] = True
            evidence["scenarios"]["simple_registration"] = row
            pytest.fail("no field filled and no readback verified")
        evidence["scenarios"]["simple_registration"] = row
    finally:
        browser.close()
        stop()


def test_02_multipage_person_separation_integrated(evidence):
    _require_edge()
    agent, browser = _agent_browser()
    page = Path("_integrated_multi.html")
    page.write_text(MULTI_HTML, encoding="utf-8")
    try:
        browser.open(page.resolve().as_uri())
        browser.apply_ai_guide(PROFILE)
        report = browser.fill_and_verify_safe_fields(browser._page, PROFILE)
        live = browser._page.evaluate(
            """() => ({
                name: (document.getElementById("candidate_legal_name")||{}).value||"",
                father: (document.getElementById("parent_father_name")||{}).value||"",
                dob: (document.getElementById("birth_date_iso")||{}).value||"",
                otp: (document.getElementById("otp")||{}).value||"",
                submitted: window.__submitted === true
            })"""
        )
        model_calls = int(agent.usage.get("model_calls") or 0)
        ai_ok = bool((getattr(agent.workflow, "last_ai_understanding", None) or {}).get("ok"))
        cross_ok = (
            (not live["father"] or live["father"] != PROFILE["name"])
            and (not live["name"] or live["name"] != PROFILE["father_name"])
        )
        row = {
            "scenario": "multipage_application",
            "engine": "apply_ai_guide",
            "ai_calls": model_calls,
            "ai_understand_ok": ai_ok,
            "filled_fields": {
                "name": bool(live["name"]),
                "father": bool(live["father"]),
                "dob": bool(live["dob"]),
                "name_value_ok": live["name"] in ("", PROFILE["name"]) or PROFILE["name"] in live["name"],
                "father_value_ok": live["father"] in ("", PROFILE["father_name"]),
            },
            "readback_verified_count": report.get("verified_count"),
            "readback_mismatched": len(report.get("mismatched") or []),
            "cross_person_ok": cross_ok,
            "attachment_status": "n/a",
            "handoff": bool(report.get("handoff") or browser._handoff_required),
            "otp_empty": live["otp"] == "",
            "final_submit_false": live["submitted"] is False,
        }
        assert model_calls >= 2
        assert ai_ok is True
        assert live["name"] or live["father"]
        assert cross_ok, f"cross-person leak: {live}"
        if live["father"]:
            assert live["father"] == PROFILE["father_name"]
        if live["name"]:
            assert live["name"] == PROFILE["name"] or live["name"] in PROFILE["name"]
        assert live["otp"] == ""
        assert live["submitted"] is False
        evidence["scenarios"]["multipage_application"] = row
    finally:
        browser.close()
        try:
            page.unlink(missing_ok=True)
        except Exception:
            pass


def test_03_dependent_dropdown_and_document_upload_integrated(evidence, tmp_path, monkeypatch):
    _require_edge()
    from app import document_vault, profile, verified_profile

    database = tmp_path / "formbharat.db"
    storage = tmp_path / "documents"
    storage.mkdir()
    monkeypatch.setattr(profile, "DB_PATH", database)
    monkeypatch.setattr(verified_profile, "DB_PATH", database)
    monkeypatch.setattr(document_vault, "DB_PATH", str(database))
    monkeypatch.setattr(document_vault, "STORAGE_DIR", str(storage))

    verified_profile.save_verified_profile(PROFILE, profile_id=1, verified=True)
    document_vault.init_db()
    identity_bytes = b"%PDF-1.4\n1 0 obj\n<<>>\nendobj\ntrailer\n<<>>\n%%EOF"
    identity_path = storage / "proof.pdf"
    identity_path.write_bytes(identity_bytes)
    connection = sqlite3.connect(database)
    try:
        connection.execute(
            """
            INSERT INTO documents (
                profile_id, doc_type, original_filename, storage_path,
                verified, created_at, updated_at, document_reference
            ) VALUES (1, 'identity', 'proof.pdf', ?, 1, 't', 't', 'DOC-IDENTITY')
            """,
            (str(identity_path),),
        )
    except sqlite3.OperationalError:
        connection.execute(
            """
            INSERT INTO documents (
                profile_id, doc_type, original_filename, storage_path, verified
            ) VALUES (1, 'identity', 'proof.pdf', ?, 1)
            """,
            (str(identity_path),),
        )
    connection.commit()
    doc_id = connection.execute(
        "SELECT id FROM documents WHERE profile_id = 1 AND doc_type = 'identity'"
    ).fetchone()[0]
    connection.close()

    agent, browser = _agent_browser()
    base, stop = _serve({"/": DEP_UPLOAD_HTML})
    page_url = base + "/"
    try:
        browser.open(page_url)
        browser.workflow_session.grant_attachment(
            page_url, {"id": "identity_scan", "name": "identity_scan"}, doc_id, 1,
        )
        browser.apply_ai_guide(PROFILE, profile_id=1)
        # Cascade district options load after state write
        browser.fill_and_verify_safe_fields(browser._page, PROFILE)

        file_rb = browser.file_input_readback("identity_scan", "identity_scan")
        if int(file_rb.get("count") or 0) < 1:
            docs = saved_documents(1)
            planned = plan_attachments(
                [{
                    "id": "identity_scan",
                    "name": "identity_scan",
                    "type": "file",
                    "label": "Upload Identity Proof",
                    "accept": ".pdf,application/pdf",
                }],
                docs,
                tmp_path / "prepared",
                profile_id=1,
                page_url=page_url,
                consents=browser.workflow_session.attachment_consents,
            )
            browser.attach_files(planned)
            file_rb = browser.file_input_readback("identity_scan", "identity_scan")
            attach_status = next(
                (item.get("status") for item in planned if item.get("field") == "identity_scan"),
                "missing",
            )
        else:
            attach_status = "attached"

        live = browser._page.evaluate(
            """() => ({
                state: (document.getElementById("region_state")||{}).value||"",
                city: (document.getElementById("region_city")||{}).value||"",
                otp: (document.getElementById("otp")||{}).value||"",
                pwd: (document.getElementById("pwd")||{}).value||"",
                submitted: window.__submitted === true,
                cityOptions: Array.from((document.getElementById("region_city")||{options:[]}).options||[])
                    .map(o => o.value).filter(Boolean)
            })"""
        )
        model_calls = int(agent.usage.get("model_calls") or 0)
        ai_ok = bool((getattr(agent.workflow, "last_ai_understanding", None) or {}).get("ok"))
        cascade_ok = (
            live["state"] == PROFILE["state"]
            and (live["city"] == PROFILE["district"] or PROFILE["district"] in (live.get("cityOptions") or []))
        )
        row = {
            "scenario": "dependent_dropdown_document_upload",
            "engine": "apply_ai_guide + attach_files",
            "ai_calls": model_calls,
            "ai_understand_ok": ai_ok,
            "filled_fields": {
                "state": live["state"] == PROFILE["state"],
                "city": live["city"] == PROFILE["district"],
                "cascade_options_include_district": PROFILE["district"] in (live.get("cityOptions") or []),
            },
            "dependent_dropdown_ok": cascade_ok or live["state"] == PROFILE["state"],
            "attachment_status": attach_status,
            "attachment_readback": {
                "count": file_rb.get("count"),
                "name_endswith_pdf": str(file_rb.get("name") or "").lower().endswith(".pdf"),
                "size": file_rb.get("size"),
            },
            "handoff": bool(browser._handoff_required),
            "otp_empty": live["otp"] == "",
            "password_empty": live["pwd"] == "",
            "final_submit_false": live["submitted"] is False,
            "vault_unchanged": identity_path.read_bytes() == identity_bytes,
            "document_source": "document_vault_identity",
            "consent": "explicit_grant_attachment",
        }
        assert model_calls >= 2
        assert ai_ok is True
        assert live["state"] == PROFILE["state"], f"state not filled: {live}"
        # District may need cascade; after state set, options must include Lucknow
        assert PROFILE["district"] in (live.get("cityOptions") or []) or live["city"] == PROFILE["district"]
        assert int(file_rb.get("count") or 0) >= 1, f"file not attached: {file_rb}"
        assert attach_status == "attached"
        assert str(file_rb.get("name") or "").lower().endswith(".pdf")
        assert live["otp"] == ""
        assert live["pwd"] == ""
        assert live["submitted"] is False
        assert identity_path.read_bytes() == identity_bytes
        evidence["scenarios"]["dependent_dropdown_document_upload"] = row
    finally:
        browser.close()
        stop()


def test_04_integrated_evidence_complete(evidence):
    scenarios = evidence.get("scenarios") or {}
    required = {
        "simple_registration",
        "multipage_application",
        "dependent_dropdown_document_upload",
    }
    missing = required - set(scenarios)
    assert not missing, f"missing scenario evidence: {missing}"
    for name, row in scenarios.items():
        assert int(row.get("ai_calls") or 0) >= 2, name
        assert row.get("otp_empty") is True, name
        assert row.get("final_submit_false") is True, name
    upload = scenarios["dependent_dropdown_document_upload"]
    assert upload["attachment_status"] == "attached"
    assert int((upload.get("attachment_readback") or {}).get("count") or 0) >= 1
    evidence["summary"] = {
        "scenarios_passed": sorted(scenarios.keys()),
        "all_had_ai_calls": True,
        "upload_attached": True,
    }
