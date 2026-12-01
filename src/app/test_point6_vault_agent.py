"""Point 6: the live Generic Agent uses the existing vault only after a page click."""

import io
import os
import sqlite3
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from PIL import Image

from app.browser import BrowserSession
from app.form_attachments import plan_attachments, review_file_field
from app.form_workflow import WorkflowSession, plan_page
from app.gemini_semantic_provider import enabled_provider
from app.safety_controller import classify_action


FORM = """<!DOCTYPE html>
<html><body>
<form method="post" action="/submit-form">
<label for="applicant">Applicant Name</label>
<input id="applicant" name="applicant" type="text" style="width:240px;height:32px">
<label for="photo">Photograph</label>
<input id="photo" name="photo" type="file" style="width:240px;height:32px">
<label for="signature">Signature</label>
<input id="signature" name="signature" type="file" style="width:240px;height:32px">
<label for="papers">Photograph Signature</label>
<input id="papers" name="papers" type="file" style="width:240px;height:32px">
<button type="button" id="next" onclick="window.nextClicks=(window.nextClicks||0)+1">Next</button>
<button type="submit" id="send" onclick="window.submitClicks=(window.submitClicks||0)+1">Submit</button>
</form>
</body></html>
"""

PROFILE = {
    "name": "Asha Singh",
    "father_name": "Ajit Singh",
    "dob": "1998-04-12",
    "address": "12 Lake Road",
    "category": "General",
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
        def do_GET(self):
            body = FORM.encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_POST(self):
            length = int(self.headers.get("Content-Length") or 0)
            requests.append(self.path)
            self.rfile.read(length)
            self.send_response(204)
            self.end_headers()

        def log_message(self, format, *args):
            return

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()

    def stop():
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)

    return f"http://127.0.0.1:{server.server_port}", requests, stop


def _vault(tmp_path, monkeypatch, photo_bytes):
    from app import document_vault

    database = tmp_path / "vault.db"
    storage = tmp_path / "vault-files"
    storage.mkdir()
    monkeypatch.setattr(document_vault, "DB_PATH", str(database))
    monkeypatch.setattr(document_vault, "STORAGE_DIR", str(storage))
    assert Path(document_vault.DB_PATH).resolve() == database.resolve()
    document_vault.init_db()
    owned = storage / "face.png"
    other = storage / "other.png"
    signature = storage / "sign.png"
    owned.write_bytes(photo_bytes)
    other.write_bytes(photo_bytes)
    signature.write_bytes(photo_bytes)
    connection = sqlite3.connect(database)
    connection.executemany(
        """
        INSERT INTO documents (
            profile_id, doc_type, original_filename, storage_path,
            verified, created_at, updated_at, document_reference
        ) VALUES (?, ?, ?, ?, ?, 't', 't', ?)
        """,
        [
            (1, "photo", "face.png", str(owned), 1, "DOC-POINT6-OWNED"),
            (2, "photo", "other.png", str(other), 1, "DOC-POINT6-OTHER"),
            (1, "signature", "sign.png", str(signature), 0, "DOC-POINT6-SIGN"),
        ],
    )
    connection.commit()
    connection.close()
    return owned, other, signature


def _state(browser):
    return browser._page.evaluate(
        """() => {
            const count = (id) => {
                const node = document.getElementById(id);
                return node && node.files ? node.files.length : 0;
            };
            return {
                name: (document.getElementById("applicant") || {}).value || "",
                photo: count("photo"),
                signature: count("signature"),
                papers: count("papers"),
                allow: !!document.getElementById("formbharat-attachment-allow"),
                nextClicks: window.nextClicks || 0,
                submitClicks: window.submitClicks || 0
            };
        }"""
    )


def test_review_rejects_wrong_owner_unverified_and_ambiguous_files():
    photo = {"id": 1, "profile_id": 1, "doc_type": "photo", "verified": True}
    other = {"id": 2, "profile_id": 2, "doc_type": "photo", "verified": True}
    unsigned = {"id": 3, "profile_id": 1, "doc_type": "signature", "verified": False}
    assert review_file_field(_field("photo", "Photograph"), [photo], 1)["status"] == "offer"
    assert review_file_field(_field("photo", "Photograph"), [other], 1)["status"] == "wrong_owner"
    assert review_file_field(_field("signature", "Signature"), [unsigned], 1)["status"] == "unverified"
    assert review_file_field(_field("papers", "Photograph Signature"), [photo], 1)["status"] == "ambiguous"
    assert review_file_field(_field("otp", "Enter OTP"), [photo], 1)["status"] == "protected"
    assert review_file_field(_field("photo", "Photograph"), [photo, dict(photo, id=4)], 1)["status"] == "ambiguous"


def test_consent_is_invalid_when_url_field_document_or_profile_changes(tmp_path):
    field = _field("photo", "Photograph")
    other_field = _field("photo2", "Photograph")
    document = {"id": 7, "profile_id": 1, "doc_type": "photo", "verified": True, "filename": "face.png", "data": _png()}
    session = WorkflowSession()
    session.grant_attachment("http://127.0.0.1/form", field, 7, 1)
    assert session.attachment_consent("http://127.0.0.1/form", field, 7, 1) is True
    assert session.attachment_consent("http://127.0.0.1/other", field, 7, 1) is False
    assert session.attachment_consent("http://127.0.0.1/form", other_field, 7, 1) is False
    assert session.attachment_consent("http://127.0.0.1/form", field, 8, 1) is False
    assert session.attachment_consent("http://127.0.0.1/form", field, 7, 2) is False
    refused = plan_attachments(
        [field], [document], tmp_path, profile_id=1,
        page_url="http://127.0.0.1/other", consents=session.attachment_consents,
    )
    assert refused[0]["status"] == "needs_user"
    assert list(Path(tmp_path).rglob("*.jpg")) == []


def test_text_plan_and_safety_boundaries_stay_closed():
    plan = plan_page(
        {"url": "http://127.0.0.1/form", "fields": [
            {"id": "applicant", "label": "Applicant Name", "type": "text"},
        ]},
        PROFILE,
        [],
        WorkflowSession(),
    )
    assert plan["fills"][0]["value"] == "Asha Singh"
    assert enabled_provider() is None
    assert os.environ.get("FORMBHARAT_SEMANTIC_PROVIDER") != "1"
    for action, control in (
        ({"action": "click", "target": "Submit"}, {"kind": "button", "type": "submit", "label": "Submit"}),
        ({"action": "type", "target": "otp", "value": "123456"}, {"kind": "input", "type": "text", "label": "Enter OTP", "id": "otp"}),
        ({"action": "type", "target": "captcha", "value": "abcd"}, {"kind": "input", "type": "text", "label": "CAPTCHA", "id": "captcha"}),
        ({"action": "type", "target": "password", "value": "secret"}, {"kind": "input", "type": "password", "label": "Password", "id": "password"}),
        ({"action": "type", "target": "upi", "value": "pay"}, {"kind": "input", "type": "text", "label": "UPI payment", "id": "upi"}),
    ):
        allowed, _reason = classify_action(action, control)
        assert allowed is False


def test_edge_attaches_photo_only_after_the_allow_button(tmp_path, monkeypatch):
    photo_bytes = _png()
    owned, other, signature = _vault(tmp_path, monkeypatch, photo_bytes)
    owned_stamp = owned.stat().st_mtime_ns
    other_stamp = other.stat().st_mtime_ns
    signature_stamp = signature.stat().st_mtime_ns
    base, requests, stop = _serve()
    browser = BrowserSession()
    try:
        browser.open(base + "/form")
        browser.apply_ai_guide(PROFILE, profile_id=1)
        waiting = _state(browser)
        assert waiting["name"] == "Asha Singh"
        assert waiting["photo"] == 0
        assert waiting["signature"] == 0
        assert waiting["papers"] == 0
        assert waiting["allow"] is True
        assert waiting["nextClicks"] == 0
        assert waiting["submitClicks"] == 0
        assert requests == []

        browser._page.click("#formbharat-attachment-allow")
        browser.apply_ai_guide(PROFILE, profile_id=1)
        attached = _state(browser)
        assert attached["name"] == "Asha Singh"
        assert attached["photo"] == 1
        assert attached["signature"] == 0
        assert attached["papers"] == 0
        assert attached["allow"] is False
        assert attached["nextClicks"] == 0
        assert attached["submitClicks"] == 0
        assert requests == []

        browser.open(base + "/other")
        browser.apply_ai_guide(PROFILE, profile_id=1)
        moved = _state(browser)
        assert moved["photo"] == 0
        assert moved["allow"] is True
        assert requests == []
        assert owned.stat().st_mtime_ns == owned_stamp
        assert other.stat().st_mtime_ns == other_stamp
        assert signature.stat().st_mtime_ns == signature_stamp
    finally:
        browser.close()
        stop()
