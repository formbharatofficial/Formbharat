"""Attach one vault file to the local grievance form only after consent.

The page, database, and file stay on this machine. No government site is opened.
"""

import io
import sqlite3
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from PIL import Image

from app.browser import BrowserSession
from app.form_attachments import plan_attachments, review_file_field
from app.form_workflow import WorkflowSession


PAGE = """<!DOCTYPE html>
<html><body>
<h1>Local grievance fixture</h1>
<form method="post" action="/submit" onsubmit="window.__submitted=true; return false;">
<table>
<tr><td>Officer Name</td><td><input id="officer" name="officer" style="width:240px;height:28px"></td></tr>
<tr><td>Mobile Number</td><td><input id="mobile" name="mobile" style="width:240px;height:28px"></td></tr>
<tr><td>Email</td><td><input id="email" name="email" style="width:240px;height:28px"></td></tr>
<tr><td>Address</td><td>
  <textarea id="address" name="address" style="width:240px;height:48px"></textarea>
  <input id="address_count" name="address_count" readonly style="width:48px;height:28px">
</td></tr>
<tr><td>Photograph</td><td><input id="proof" name="proof" type="file" accept="image/jpeg,.jpg,.jpeg" style="width:240px;height:28px"></td></tr>
<tr><td>Photograph Signature</td><td><input id="papers" name="papers" type="file" style="width:240px;height:28px"></td></tr>
<tr><td></td><td>
  <button type="submit" id="submit_btn" style="width:120px;height:32px">Submit</button>
  <button type="reset" id="reset_btn" style="width:120px;height:32px">Reset</button>
</td></tr>
</table>
</form>
</body></html>
"""

PROFILE = {
    "name": "Asha Rani",
    "mobile": "6000000099",
    "email": "synthetic-profile@example.com",
    "address": "Synthetic Lane",
}


def _png():
    image = Image.new("RGB", (40, 40), "white")
    buffer = io.BytesIO()
    image.save(buffer, format="PNG")
    return buffer.getvalue()


def _field(field_id, label):
    return {"id": field_id, "name": field_id, "label": label, "type": "file"}


def _serve():
    requests = []

    class Handler(BaseHTTPRequestHandler):
        def _reply(self):
            body = PAGE.encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            requests.append(("GET", self.path.split("?", 1)[0]))
            self._reply()

        def do_POST(self):
            length = int(self.headers.get("Content-Length") or 0)
            if length:
                self.rfile.read(length)
            requests.append(("POST", self.path.split("?", 1)[0]))
            self._reply()

        def log_message(self, *_args):
            return

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()

    def stop():
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)

    return f"http://127.0.0.1:{server.server_port}/", requests, stop


def _vault(tmp_path, monkeypatch, photo_bytes):
    from app import document_vault

    database = tmp_path / "vault.db"
    storage = tmp_path / "vault-files"
    storage.mkdir()
    monkeypatch.setattr(document_vault, "DB_PATH", str(database))
    monkeypatch.setattr(document_vault, "STORAGE_DIR", str(storage))
    document_vault.init_db()
    owned = storage / "face.png"
    other = storage / "other.png"
    unsigned = storage / "sign.png"
    owned.write_bytes(photo_bytes)
    other.write_bytes(photo_bytes)
    unsigned.write_bytes(photo_bytes)
    connection = sqlite3.connect(database)
    connection.executemany(
        """
        INSERT INTO documents (
            profile_id, doc_type, original_filename, storage_path,
            verified, created_at, updated_at, document_reference
        ) VALUES (?, ?, ?, ?, ?, 't', 't', ?)
        """,
        [
            (1, "photo", "face.png", str(owned), 1, "DOC-LOCAL-OWNED"),
            (2, "photo", "other.png", str(other), 1, "DOC-LOCAL-OTHER"),
            (1, "signature", "sign.png", str(unsigned), 0, "DOC-LOCAL-SIGN"),
        ],
    )
    connection.commit()
    connection.close()
    return database, storage, owned


def _files(browser):
    return browser._page.evaluate(
        """() => {
            const count = (id) => {
                const node = document.getElementById(id);
                return node && node.files ? node.files.length : 0;
            };
            const name = (id) => {
                const node = document.getElementById(id);
                return node && node.files && node.files[0] ? node.files[0].name : "";
            };
            return {
                proof: count("proof"),
                papers: count("papers"),
                proofName: name("proof"),
                papersName: name("papers"),
                allow: !!document.getElementById("formbharat-attachment-allow"),
                submitted: window.__submitted === true,
                body: document.body.innerText || ""
            };
        }"""
    )


def test_grievance_file_rules_reject_the_unsafe_cases(tmp_path):
    photo = {"id": 7, "profile_id": 1, "doc_type": "photo", "verified": True, "filename": "face.png", "data": _png()}
    other = dict(photo, id=8, profile_id=2)
    unverified = dict(photo, id=9, verified=False)
    broken = dict(photo, data=b"not-a-real-image", filename="face.png")
    proof = _field("proof", "Photograph")
    papers = _field("papers", "Photograph Signature")
    generic = _field("proof", "File")
    other_field = _field("other_proof", "Photograph")

    assert review_file_field(proof, [photo], 1)["status"] == "offer"
    assert review_file_field(proof, [other], 1)["status"] == "wrong_owner"
    assert review_file_field(proof, [unverified], 1)["status"] == "unverified"
    assert review_file_field(papers, [photo], 1)["status"] == "ambiguous"
    assert review_file_field(generic, [photo], 1)["status"] == "missing"

    session = WorkflowSession()
    refused = plan_attachments(
        [proof], [photo], tmp_path / "no-consent", profile_id=1,
        page_url="http://127.0.0.1/form", consents=session.attachment_consents,
    )
    assert refused[0]["status"] == "needs_user"
    assert refused[0]["reason"] == "consent_required"
    assert list((tmp_path / "no-consent").rglob("*")) == []

    session.grant_attachment("http://127.0.0.1/form", proof, 7, 1)
    wrong_field = plan_attachments(
        [other_field], [photo], tmp_path / "wrong-field", profile_id=1,
        page_url="http://127.0.0.1/form", consents=session.attachment_consents,
    )
    assert wrong_field[0]["status"] == "needs_user"
    assert list((tmp_path / "wrong-field").rglob("*.jpg")) == []

    invalid = plan_attachments(
        [proof], [broken], tmp_path / "bad-signature", profile_id=1,
        page_url="http://127.0.0.1/form", consents=session.attachment_consents,
    )
    assert invalid[0]["status"] == "needs_user"
    assert invalid[0]["reason"] == "saved image could not be resized"
    assert list((tmp_path / "bad-signature").rglob("*.jpg")) == []


def test_edge_attaches_the_vault_photo_only_after_consent(tmp_path, monkeypatch):
    photo_bytes = _png()
    database, storage, owned = _vault(tmp_path, monkeypatch, photo_bytes)
    stamp = owned.stat().st_mtime_ns
    base, requests, stop = _serve()
    browser = BrowserSession()
    outside = []
    original = browser._guard_network_request

    def record(route):
        host = ""
        try:
            host = route.request.url.split("/")[2]
        except Exception:
            host = ""
        if host and not host.startswith("127.0.0.1"):
            outside.append(host)
        return original(route)

    browser._guard_network_request = record
    try:
        browser.open(base)
        browser.apply_ai_guide(PROFILE, profile_id=1, proposer=lambda _prompt: {"available": False})
        waiting = _files(browser)
        assert waiting["proof"] == 0
        assert waiting["papers"] == 0
        assert waiting["allow"] is True
        assert waiting["submitted"] is False
        assert "Photograph" in waiting["body"]
        assert str(storage) not in waiting["body"]
        assert database.name not in waiting["body"]

        browser._page.click("#formbharat-attachment-allow")
        browser.apply_ai_guide(PROFILE, profile_id=1, proposer=lambda _prompt: {"available": False})
        attached = _files(browser)
        assert attached["proof"] == 1
        assert attached["proofName"].endswith(".jpg")
        assert attached["papers"] == 0
        assert attached["papersName"] == ""
        assert attached["allow"] is False
        assert attached["submitted"] is False
        assert str(storage) not in attached["body"]
        assert not any(method == "POST" for method, _path in requests)
        assert outside == []
        assert browser._submission_blocked is False
        assert owned.stat().st_mtime_ns == stamp
        assert browser._page.url.startswith(base)
    finally:
        browser.close()
        stop()
