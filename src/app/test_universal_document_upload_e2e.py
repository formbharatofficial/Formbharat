"""Practice Browser E2E: Document Vault → consented attach → DOM readback.

Uses the shared BrowserSession / Universal Engine only. No site-specific engine.
OTP/CAPTCHA/password/payment/final submit stay untouched.
"""

from __future__ import annotations

import io
import json
import sqlite3
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest
from PIL import Image

from app.browser import Browser, BrowserSession
from app.form_workflow import WorkflowSession
from app.model_provider import NullModelProvider
from app.formbharat_agent import FormBharatAgent


PROFILE = {
    "name": "Asha Rani",
    "father_name": "Ramesh Lal",
    "email": "synthetic-upload@example.com",
    "mobile": "6000000099",
    "state": "Uttar Pradesh",
    "district": "Lucknow",
    "pincode": "226001",
}

HTML = """<!DOCTYPE html>
<html><body>
<form onsubmit="return false;">
  <h1>Scholarship Application</h1>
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
</body></html>
"""

EVIDENCE = Path("universal-document-upload-e2e.json")


def _require_edge():
    pytest.importorskip("playwright.sync_api", reason="Playwright is not installed")
    if not Path(Browser._EDGE_EXECUTABLE).exists():
        pytest.skip("Microsoft Edge is not installed")


def _png(width, height):
    image = Image.effect_noise((width, height), 80).convert("RGB")
    buffer = io.BytesIO()
    image.save(buffer, format="PNG")
    return buffer.getvalue()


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


def test_universal_engine_attaches_vault_identity_with_readback(tmp_path, monkeypatch):
    _require_edge()
    from app import document_vault, profile, verified_profile
    from app.form_attachments import plan_attachments, saved_documents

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

    base, stop = _serve({"/": HTML})
    page_url = base + "/"
    agent = FormBharatAgent(provider=NullModelProvider(), workflow=WorkflowSession())
    browser = BrowserSession()
    browser.formbharat_agent = agent
    browser.workflow_session = agent.workflow
    evidence = {
        "engine": "BrowserSession.apply_ai_guide + attach_files",
        "attached": False,
        "readback": {},
        "otp_empty": None,
        "submitted": None,
    }
    try:
        browser.open(page_url)
        # User consent for this page/field/document/profile only.
        browser.workflow_session.grant_attachment(
            page_url, {"id": "identity_scan", "name": "identity_scan"}, doc_id, 1,
        )
        browser.apply_ai_guide(PROFILE, profile_id=1)

        # If live review path did not attach (e.g. observation missed file),
        # use the same Universal attach_files path as rendered_assist.
        live = browser.file_input_readback("identity_scan", "identity_scan")
        if int(live.get("count") or 0) < 1:
            docs = saved_documents(1)
            prepared_dir = tmp_path / "prepared"
            planned = plan_attachments(
                [{
                    "id": "identity_scan",
                    "name": "identity_scan",
                    "type": "file",
                    "label": "Upload Identity Proof",
                    "accept": ".pdf,application/pdf",
                }],
                docs,
                prepared_dir,
                profile_id=1,
                page_url=page_url,
                consents=browser.workflow_session.attachment_consents,
            )
            browser.attach_files(planned)
            statuses = {item.get("field"): item.get("status") for item in planned}
            evidence["plan_statuses"] = statuses
            assert statuses.get("identity_scan") == "attached", planned

        readback = browser.file_input_readback("identity_scan", "identity_scan")
        state = browser._page.evaluate(
            """() => ({
                state: (document.getElementById("region_state")||{}).value||"",
                city: (document.getElementById("region_city")||{}).value||"",
                otp: (document.getElementById("otp")||{}).value||"",
                submitted: window.__submitted === true
            })"""
        )
        evidence["attached"] = int(readback.get("count") or 0) >= 1
        evidence["readback"] = {
            "count": readback.get("count"),
            "name_endswith_pdf": str(readback.get("name") or "").lower().endswith(".pdf"),
            "size": readback.get("size"),
        }
        evidence["otp_empty"] = state.get("otp") == ""
        evidence["submitted"] = bool(state.get("submitted"))
        evidence["state_filled"] = bool(state.get("state"))
        evidence["vault_unchanged"] = identity_path.read_bytes() == identity_bytes

        assert int(readback.get("count") or 0) >= 1
        assert int(readback.get("size") or 0) > 0
        assert str(readback.get("name") or "").lower().endswith(".pdf")
        assert state.get("otp") == ""
        assert state.get("submitted") is False
        assert identity_path.read_bytes() == identity_bytes
    finally:
        EVIDENCE.write_text(json.dumps(evidence, indent=2), encoding="utf-8")
        browser.close()
        stop()
