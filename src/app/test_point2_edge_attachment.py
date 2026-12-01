"""Point 2: real headed Edge attachment. Synthetic vault only."""

import io
import sqlite3
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from PIL import Image

from app.browser import BrowserSession
from app.form_attachments import plan_attachments, saved_documents
from app.form_workflow import WorkflowSession


FORM = """<!DOCTYPE html>
<html><body>
<form>
<label for="photo">Photograph</label>
<input id="photo" name="photo" type="file" style="width:240px;height:32px">
<label for="photo2">Photograph</label>
<input id="photo2" name="photo2" type="file" style="width:240px;height:32px">
<label for="signature">Signature</label>
<input id="signature" name="signature" type="file" style="width:240px;height:32px">
<label for="papers">Photograph Signature</label>
<input id="papers" name="papers" type="file" style="width:240px;height:32px">
</form>
</body></html>
"""

PROFILE = {"name": "Asha Singh"}


def _png():
    image = Image.new("RGB", (40, 40), "white")
    buffer = io.BytesIO()
    image.save(buffer, format="PNG")
    return buffer.getvalue()


def _field(field_id, label):
    return {
        "id": field_id,
        "name": field_id,
        "type": "file",
        "label": label,
    }


def _serve():
    requests = []
    body = FORM.encode("utf-8")

    class Handler(BaseHTTPRequestHandler):
        def _reply(self):
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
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


def _files(browser):
    return browser._page.evaluate(
        """() => {
            const read = (id) => {
                const node = document.getElementById(id);
                const files = node && node.files ? Array.from(node.files) : [];
                return {count: files.length, names: files.map((file) => file.name)};
            };
            return {
                photo: read("photo"),
                photo2: read("photo2"),
                signature: read("signature"),
                papers: read("papers")
            };
        }"""
    )


def _copies(directory):
    return [path for path in Path(directory).rglob("*") if path.is_file()]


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
    unverified = storage / "unverified.png"
    owned.write_bytes(photo_bytes)
    other.write_bytes(photo_bytes)
    unverified.write_bytes(photo_bytes)
    connection = sqlite3.connect(database)
    connection.executemany(
        """
        INSERT INTO documents (
            profile_id, doc_type, original_filename, storage_path,
            verified, created_at, updated_at, document_reference
        ) VALUES (?, ?, ?, ?, ?, 't', 't', ?)
        """,
        [
            (1, "photo", "face.png", str(owned), 1, "DOC-POINT2-OWNED"),
            (2, "photo", "other.png", str(other), 1, "DOC-POINT2-OTHER"),
            (1, "photo", "unverified.png", str(unverified), 0, "DOC-POINT2-UNVERIFIED"),
        ],
    )
    connection.commit()
    connection.close()
    return database, owned, other, unverified


def _plan(directory, fields, documents, session, url):
    return plan_attachments(
        fields,
        documents,
        directory,
        profile_id=1,
        page_url=url,
        consents=session.attachment_consents,
    )


def test_edge_attaches_only_the_consented_owned_document(tmp_path, monkeypatch):
    photo_bytes = _png()
    profile = dict(PROFILE)
    database, owned, other_file, unverified_file = _vault(tmp_path, monkeypatch, photo_bytes)
    owned_stamp = owned.stat().st_mtime_ns
    selected = saved_documents(1)
    foreign = saved_documents(2)

    assert [item["id"] for item in selected] == [1, 3]
    assert selected[0]["verified"] is True
    assert selected[0]["profile_id"] == 1
    assert selected[0]["data"] == photo_bytes
    assert selected[1]["verified"] is False
    assert [item["profile_id"] for item in foreign] == [2]
    assert database.resolve() != Path("formbharat.db").resolve()

    base, requests, stop = _serve()
    browser = BrowserSession()
    session = WorkflowSession()
    photo = _field("photo", "Photograph")
    photo2 = _field("photo2", "Photograph")
    signature = _field("signature", "Signature")
    papers = _field("papers", "Photograph Signature")
    try:
        browser.open(base + "/form")
        assert browser._page is not None
        url = browser._page.url
        assert url.startswith("http://127.0.0.1")
        assert not str(browser.url).lower().startswith("file:")
        empty = _files(browser)
        assert all(item["count"] == 0 for item in empty.values())

        no_consent = _plan(tmp_path / "a-no-consent", [photo], selected, session, url)
        assert no_consent[0]["status"] == "needs_user"
        assert no_consent[0]["reason"] == "consent_required"
        assert "path" not in no_consent[0]
        assert _copies(tmp_path / "a-no-consent") == []
        assert browser.attach_files(no_consent) == []
        assert _files(browser)["photo"]["count"] == 0

        wrong_owner = _plan(tmp_path / "b-owner", [photo], foreign, session, url)
        session.grant_attachment(url, photo, foreign[0]["id"], 1)
        wrong_owner = _plan(tmp_path / "b-owner", [photo], foreign, session, url)
        assert wrong_owner[0]["reason"] == "wrong_owner"
        assert "path" not in wrong_owner[0]
        assert _copies(tmp_path / "b-owner") == []
        assert browser.attach_files(wrong_owner) == []

        session.grant_attachment(url, photo, 99, 1)
        wrong_id = _plan(tmp_path / "c-id", [photo], selected, session, url)
        assert wrong_id[0]["reason"] == "consent_required"
        assert "path" not in wrong_id[0]
        assert _copies(tmp_path / "c-id") == []
        assert browser.attach_files(wrong_id) == []

        session.grant_attachment(url, signature, selected[0]["id"], 1)
        wrong_field = _plan(tmp_path / "d-field", [photo], selected, session, url)
        assert wrong_field[0]["reason"] == "consent_required"
        assert "path" not in wrong_field[0]
        assert _copies(tmp_path / "d-field") == []
        assert browser.attach_files(wrong_field) == []
        assert _files(browser)["photo"]["count"] == 0
        assert _files(browser)["signature"]["count"] == 0

        stale = WorkflowSession()
        stale.grant_attachment(base + "/old", photo, selected[0]["id"], 1)
        old_page = _plan(tmp_path / "e-stale", [photo], selected, stale, url)
        assert old_page[0]["reason"] == "consent_required"
        assert _copies(tmp_path / "e-stale") == []
        assert browser.attach_files(old_page) == []

        ambiguous = _plan(tmp_path / "g-ambiguous", [papers], selected, session, url)
        assert ambiguous[0]["status"] == "needs_user"
        assert ambiguous[0]["reason"] == "the upload field is ambiguous"
        assert "path" not in ambiguous[0]
        assert _copies(tmp_path / "g-ambiguous") == []
        assert browser.attach_files(ambiguous) == []
        assert _files(browser)["papers"]["count"] == 0

        outside = tmp_path / "outside.jpg"
        outside.write_bytes(photo_bytes)
        traversal = [{
            "status": "ready",
            "id": "signature",
            "name": "signature",
            "field": "signature",
            "path": str(outside),
            "permission": "verified_owned_and_consented",
            "page_url": url,
            "prepared_dir": str(tmp_path / "prepared-only"),
            "document_id": 1,
            "profile_id": 1,
        }]
        assert browser.attach_files(traversal) == []
        assert traversal[0]["status"] == "needs_user"
        assert _files(browser)["signature"]["count"] == 0
        assert outside.read_bytes() == photo_bytes

        unverified = _plan(tmp_path / "i-unverified", [photo], [selected[1]], session, url)
        session.grant_attachment(url, photo, selected[1]["id"], 1)
        unverified = _plan(tmp_path / "i-unverified", [photo], [selected[1]], session, url)
        assert unverified[0]["reason"] == "unverified"
        assert "path" not in unverified[0]
        assert _copies(tmp_path / "i-unverified") == []
        assert browser.attach_files(unverified) == []

        allowed = WorkflowSession()
        allowed.grant_attachment(url, photo, selected[0]["id"], 1)
        assert allowed.attachment_consent(url, photo, selected[0]["id"], 1) is True
        assert allowed.attachment_consent(url, photo2, selected[0]["id"], 1) is False
        ready = _plan(tmp_path / "ready", [photo, photo2, signature], selected, allowed, url)
        photo_item = ready[0]
        assert photo_item["status"] == "ready"
        assert photo_item["document_id"] == selected[0]["id"]
        assert photo_item["profile_id"] == 1
        assert photo_item["permission"] == "verified_owned_and_consented"
        assert photo_item["page_url"] == url
        assert Path(photo_item["path"]).resolve().is_relative_to(Path(photo_item["prepared_dir"]).resolve())
        assert ready[1]["status"] == "needs_user"
        assert "path" not in ready[1]
        assert ready[2]["reason"] == "type_mismatch" or ready[2]["status"] == "needs_user"
        assert browser.attach_files(ready) == ["photo"]
        seen = _files(browser)
        assert seen["photo"] == {"count": 1, "names": [Path(photo_item["path"]).name]}
        assert seen["photo2"]["count"] == 0
        assert seen["signature"]["count"] == 0
        assert seen["papers"]["count"] == 0
        assert owned.read_bytes() == photo_bytes
        assert owned.stat().st_mtime_ns == owned_stamp
        assert other_file.read_bytes() == photo_bytes
        assert unverified_file.read_bytes() == photo_bytes
        assert profile == PROFILE
        assert selected[0]["data"] == photo_bytes

        browser.open(base + "/next")
        moved = browser._page.url
        assert moved != url
        assert _files(browser)["photo"]["count"] == 0
        photo_item["status"] = "ready"
        assert browser.attach_files([photo_item]) == []
        assert photo_item["status"] == "needs_user"
        assert _files(browser)["photo"]["count"] == 0
        moved_plan = _plan(tmp_path / "f-moved", [photo], selected, allowed, moved)
        assert moved_plan[0]["reason"] == "consent_required"
        assert _copies(tmp_path / "f-moved") == []
        assert browser.attach_files(moved_plan) == []
        assert not any(method == "POST" for method, _path in requests)
        assert allowed.attachment_consent(moved, photo, selected[0]["id"], 1) is False
    finally:
        browser.close()
        stop()


def test_edge_attaches_the_consented_owned_signature(tmp_path, monkeypatch):
    signature_bytes = _png()
    from app import document_vault

    database = tmp_path / "sign-vault.db"
    storage = tmp_path / "sign-files"
    storage.mkdir()
    monkeypatch.setattr(document_vault, "DB_PATH", str(database))
    monkeypatch.setattr(document_vault, "STORAGE_DIR", str(storage))
    document_vault.init_db()
    stored = storage / "sign.png"
    stored.write_bytes(signature_bytes)
    connection = sqlite3.connect(database)
    connection.execute(
        """
        INSERT INTO documents (
            profile_id, doc_type, original_filename, storage_path,
            verified, created_at, updated_at, document_reference
        ) VALUES (?, ?, ?, ?, ?, 't', 't', ?)
        """,
        (1, "signature", "sign.png", str(stored), 1, "DOC-POINT2-SIGN"),
    )
    connection.commit()
    connection.close()

    documents = saved_documents(1)
    assert documents[0]["doc_type"] == "signature"
    base, requests, stop = _serve()
    browser = BrowserSession()
    session = WorkflowSession()
    signature = _field("signature", "Signature")
    photo = _field("photo", "Photograph")
    try:
        browser.open(base + "/form")
        url = browser._page.url
        session.grant_attachment(url, signature, documents[0]["id"], 1)
        session.grant_attachment(url, photo, documents[0]["id"], 1)
        ready = _plan(tmp_path / "sign-ready", [signature, photo], documents, session, url)
        assert ready[0]["status"] == "ready"
        assert ready[0]["permission"] == "verified_owned_and_consented"
        assert ready[1]["status"] == "needs_user"
        assert "path" not in ready[1]
        assert browser.attach_files(ready) == ["signature"]
        seen = _files(browser)
        assert seen["signature"]["count"] == 1
        assert seen["photo"]["count"] == 0
        assert stored.read_bytes() == signature_bytes
        assert not any(method == "POST" for method, _path in requests)
    finally:
        browser.close()
        stop()
