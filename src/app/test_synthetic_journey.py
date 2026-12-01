"""One isolated synthetic journey. No live payment, portal, or final submit."""

import hashlib
import hmac
import io
import json
import sqlite3
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from flask import Flask, session
from PIL import Image

from app import accounts, document_encryption, document_vault, fill_fee, profile, vacancy
from app.document_vault import REVIEW_STATEMENT
from app.eligibility import assess_eligibility
from app.form_attachments import attachment_permission, review_file_field, saved_documents
from app.request_guard import attach_csrf
from app.runtime_config import REPO_ROOT, apply_document_vault_paths
from app.test_local_recovery import SHIFT
from app.testing_access import bind_test_session
from app.verification import verify_profile_documents
from app.browser import BrowserSession


EMAIL = "synthetic-journey@example.com"
OTHER_EMAIL = "synthetic-other@example.com"
PASSWORD = "journey-pass-1"
PROFILE = {
    "name": "Asha Rani",
    "email": "synthetic-profile@example.com",
    "mobile": "6000000011",
    "dob": "2000-01-01",
    "address": "Synthetic Lane",
    "country": "in",
    "category": "General",
    "district": "North",
    "graduation_degree": "B.Sc",
}


def _png(color="white"):
    image = Image.new("RGB", (40, 40), color)
    buffer = io.BytesIO()
    image.save(buffer, format="PNG")
    return buffer.getvalue()


PHOTO = """<!DOCTYPE html>
<html><body>
<h1>Local photograph field</h1>
<table>
<tr><td>Email</td><td><input id="email" name="email" style="width:240px;height:28px"></td></tr>
<tr><td>Photograph</td><td><input id="proof" name="proof" type="file" accept="image/jpeg,.jpg,.jpeg" style="width:240px;height:28px"></td></tr>
</table>
</body></html>
"""


def _isolate(monkeypatch, tmp_path):
    database = tmp_path / "journey.db"
    storage = tmp_path / "journey-documents"
    storage.mkdir()
    monkeypatch.setenv("FORMBHARAT_DATABASE_PATH", str(database))
    monkeypatch.setenv("FORMBHARAT_STORAGE_DIR", str(storage))
    monkeypatch.delenv("FORMBHARAT_RAZORPAY_KEY_ID", raising=False)
    monkeypatch.setenv("FORMBHARAT_RAZORPAY_KEY_SECRET", "journey-test-secret")
    apply_document_vault_paths(document_vault)
    monkeypatch.setattr(document_encryption, "_key_material", lambda: None)
    vacancy.init_vacancy_db()
    fill_fee.init_fill_fee_db()
    app = Flask(__name__)
    app.config["TESTING"] = True
    app.secret_key = "journey-test"
    accounts.register_account_routes(app)
    from app.profile_ui import register_profile_ui
    register_profile_ui(app)
    document_vault.register_document_vault(app)
    return database, storage, attach_csrf(app.test_client())


def _sign(order_id, payment_id):
    secret = "journey-test-secret"
    return hmac.new(
        secret.encode("utf-8"),
        f"{order_id}|{payment_id}".encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()


def _captured(order_id, payment_id):
    return {
        "id": payment_id,
        "order_id": order_id,
        "amount": fill_fee.FEE_PAISE,
        "currency": "INR",
        "status": "captured",
    }


def _user_id(database, email):
    connection = sqlite3.connect(database)
    try:
        row = connection.execute(
            "SELECT id FROM users WHERE email = ?",
            (email,),
        ).fetchone()
    finally:
        connection.close()
    return None if row is None else row[0]


def _serve(page):
    requests = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            path = self.path.split("?", 1)[0]
            requests.append(("GET", path))
            body = page.encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_POST(self):
            length = int(self.headers.get("Content-Length") or 0)
            if length:
                self.rfile.read(length)
            requests.append(("POST", self.path.split("?", 1)[0]))
            self.send_response(204)
            self.end_headers()

        def log_message(self, *_args):
            return

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()

    def stop():
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)

    return f"http://127.0.0.1:{server.server_port}/shift", requests, stop


def _guard(browser):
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
    return outside


def test_synthetic_user_reaches_final_review_without_submit(monkeypatch, tmp_path):
    database, storage, client = _isolate(monkeypatch, tmp_path)
    assert Path(database).resolve() != (REPO_ROOT / "formbharat.db").resolve()
    assert document_encryption.encryption_status()["new_uploads"] == "plaintext"

    registered = client.post("/api/account/register", json={
        "email": EMAIL,
        "password": PASSWORD,
    })
    assert registered.status_code == 200
    assert registered.get_json()["claimed_slots"] == []
    assert client.get("/api/account/session").get_json()["authenticated_account"] is True
    assert client.post("/api/account/logout").status_code == 200
    assert client.get("/api/account/session").get_json()["authenticated_account"] is False
    logged_in = client.post("/api/account/login", json={
        "email": EMAIL,
        "password": PASSWORD,
    })
    assert logged_in.status_code == 200
    assert client.get("/profile").status_code == 200
    token = client.get("/api/csrf").get_json()["token"]

    saved = client.post(
        "/profile",
        data=PROFILE,
        headers={"X-FormBharat-Token": token},
        follow_redirects=True,
    )
    assert saved.status_code == 200, saved.get_data(as_text=True)[:400]
    stored = client.get("/api/profile/1").get_json()["profile"]
    assert stored["name"] == PROFILE["name"]
    assert stored["graduation_degree"] == "B.Sc"
    assert stored["district"] == "North"
    again = client.get("/api/profile/1").get_json()["profile"]
    assert again["email"] == PROFILE["email"]

    other = attach_csrf(client.application.test_client())
    assert other.post("/api/account/register", json={
        "email": OTHER_EMAIL,
        "password": PASSWORD,
    }).status_code == 200
    assert other.get("/api/profile/1").status_code == 403
    assert other.post("/api/profile/1", json={"name": "Stolen"}).status_code == 403

    face = _png()
    upload = client.post(
        "/api/documents/upload",
        data={
            "profile_id": "1",
            "doc_type": "photo",
            "capture_source": "file",
            "file": (io.BytesIO(face), "face.png"),
        },
        headers={"X-FormBharat-Token": token},
        content_type="multipart/form-data",
    )
    assert upload.status_code == 200, upload.get_data(as_text=True)
    body = upload.get_json()
    assert body["success"] is True
    documents = saved_documents(1)
    assert len(documents) == 1
    assert documents[0]["profile_id"] == 1
    assert documents[0]["verified"] is False
    assert documents[0]["user_reviewed"] is False
    listed = client.get("/api/documents/1").get_json()["documents"][0]
    assert listed["processing_status"] in {"processed", "failed"}
    assert listed["government_verified"] is False
    downloaded = client.get(
        f"/api/documents/file/{listed['id']}?profile_id=1"
    )
    assert downloaded.status_code == 200
    assert downloaded.data == face
    rejected = client.post(
        "/api/documents/upload",
        data={
            "profile_id": "1",
            "doc_type": "photo",
            "capture_source": "file",
            "file": (io.BytesIO(b"not-a-png"), "bad.png"),
        },
        headers={"X-FormBharat-Token": token},
        content_type="multipart/form-data",
    )
    assert rejected.status_code == 400
    confirmed = client.post(
        f"/api/documents/{listed['id']}/review",
        json={"profile_id": 1, "confirm": True, "statement": REVIEW_STATEMENT},
    )
    assert confirmed.status_code == 200
    assert confirmed.get_json()["user_reviewed"] is True
    assert confirmed.get_json()["verified"] == 0
    assert confirmed.get_json()["government_verified"] is False
    documents = saved_documents(1)
    assert documents[0]["user_reviewed"] is True
    connection = sqlite3.connect(database)
    try:
        stored_path = connection.execute(
            "SELECT storage_path FROM documents WHERE id = ?",
            (documents[0]["id"],),
        ).fetchone()[0]
    finally:
        connection.close()
    assert Path(stored_path).resolve().is_relative_to(storage.resolve())
    checked = verify_profile_documents(stored, 1, database)
    assert checked["documents"][0]["document_verified"] is False
    other_token = other.get("/api/csrf").get_json()["token"]
    denied_upload = other.post(
        "/api/documents/upload",
        data={
            "profile_id": "1",
            "doc_type": "photo",
            "capture_source": "file",
            "file": (io.BytesIO(_png()), "other.png"),
        },
        headers={"X-FormBharat-Token": other_token},
        content_type="multipart/form-data",
    )
    assert denied_upload.status_code == 403
    denied_review = other.post(
        f"/api/documents/{listed['id']}/review",
        json={"profile_id": 1, "confirm": True, "statement": REVIEW_STATEMENT},
    )
    assert denied_review.status_code == 403

    photo_url, photo_requests, stop_photo = _serve(PHOTO)
    photo_browser = BrowserSession()
    photo_outside = _guard(photo_browser)
    try:
        photo_browser.open(photo_url)
        photo_browser.apply_ai_guide(stored, profile_id=1, proposer=lambda _prompt: {"available": False})
        waiting = photo_browser._page.evaluate(
            "() => ({count: document.getElementById('proof').files.length, allow: !!document.getElementById('formbharat-attachment-allow')})"
        )
        assert waiting["count"] == 0
        assert waiting["allow"] is True
        photo_browser._page.click("#formbharat-attachment-allow")
        photo_browser.apply_ai_guide(stored, profile_id=1, proposer=lambda _prompt: {"available": False})
        attached = photo_browser._page.evaluate(
            "() => document.getElementById('proof').files.length"
        )
        assert attached == 1
        assert photo_requests == [("GET", "/shift")]
        assert photo_outside == []
    finally:
        photo_browser.close()
        stop_photo()

    form_url, requests, stop = _serve(SHIFT)
    try:
        vacancy_id = vacancy.create_vacancy(
            title="Synthetic local notice",
            organization="Local Fixture",
            official_link=form_url,
            application_url=form_url,
            qualification="B.Sc",
            minimum_age="18",
            maximum_age="40",
            application_end="2026-12-31",
            criteria=[{"field": "category", "equals": "General"}],
        )
        notice = vacancy.get_vacancy(vacancy_id)
        assert notice["official_link"] == form_url
        assert "127.0.0.1" in notice["application_url"]
        rules = notice["criteria"]
        if isinstance(rules, str):
            rules = json.loads(rules)
        eligible = assess_eligibility({**notice, "criteria": rules}, stored)
        missing = assess_eligibility(
            {**notice, "criteria": rules},
            {key: value for key, value in stored.items() if key != "category"},
        )
        ineligible = assess_eligibility(
            {**notice, "criteria": rules},
            {**stored, "category": "SC"},
        )
        structured = {**notice, "criteria": []}
        by_education = assess_eligibility(structured, stored)
        education_missing = assess_eligibility(
            structured,
            {key: value for key, value in stored.items() if key != "graduation_degree"},
        )
        assert eligible["status"] == "met"
        assert missing["status"] == "unknown"
        assert ineligible["status"] == "not_met"
        assert by_education["status"] == "met"
        assert education_missing["status"] == "unknown"

        owner = _user_id(database, EMAIL)
        with client.application.test_request_context("/"):
            bind_test_session(session, owner)
            fee = fill_fee.create_fee(vacancy_id, 1, "upi")
            fill_fee.remember_provider_order(fee["id"], "order_journey")
            paid = fill_fee.confirm_razorpay_payment(
                "order_journey",
                "pay_journey",
                _sign("order_journey", "pay_journey"),
                lookup=lambda _payment: _captured("order_journey", "pay_journey"),
            )
            repeated = fill_fee.confirm_razorpay_payment(
                "order_journey",
                "pay_journey",
                _sign("order_journey", "pay_journey"),
                lookup=lambda _payment: _captured("order_journey", "pay_journey"),
            )
            assert paid["status"] == "paid"
            assert paid["amount_paise"] == 2000
            assert paid["currency"] == "INR"
            assert repeated["id"] == paid["id"]
            started = fill_fee.claim_agent_start(paid["application_id"], 1, vacancy_id=vacancy_id)
            assert started["status"] == "started"
            try:
                fill_fee.claim_agent_start(paid["application_id"], 1, vacancy_id=vacancy_id)
            except fill_fee.FillFeeError as error:
                assert "already started" in str(error)
            else:
                raise AssertionError("the agent start was issued twice")
            second = fill_fee.create_fee(vacancy_id, 1, "upi")
            fill_fee.remember_provider_order(second["id"], "order_other")
            try:
                fill_fee.confirm_razorpay_payment(
                    "order_other",
                    "pay_journey",
                    _sign("order_other", "pay_journey"),
                    lookup=lambda _payment: _captured("order_other", "pay_journey"),
                )
            except fill_fee.FillFeeError as error:
                assert "already used" in str(error)
            else:
                raise AssertionError("a payment was reused")
        with client.application.test_request_context("/"):
            bind_test_session(session, _user_id(database, OTHER_EMAIL))
            try:
                fill_fee.confirm_razorpay_payment(
                    "order_journey",
                    "pay_journey",
                    _sign("order_journey", "pay_journey"),
                    lookup=lambda _payment: _captured("order_journey", "pay_journey"),
                )
            except fill_fee.FillFeeError as error:
                assert "matched" in str(error)
            else:
                raise AssertionError("another user confirmed the fee")

        photo = {"id": "proof", "label": "Photograph", "type": "file"}
        owned = saved_documents(1)[0]
        assert review_file_field(photo, [dict(owned, user_reviewed=False)], 1)["status"] == "unverified"
        assert attachment_permission(photo, dict(owned, user_reviewed=False), 1, consent=True)["reason"] == "unverified"
        assert attachment_permission(photo, owned, 1, consent=False)["reason"] == "consent_required"
        assert attachment_permission(photo, owned, 1, consent=True)["allowed"] is True
        Path(stored_path).write_bytes(_png("black"))
        tampered = saved_documents(1)[0]
        assert tampered["user_reviewed"] is False
        assert attachment_permission(photo, tampered, 1, consent=True)["reason"] == "unverified"
        foreign = dict(owned, profile_id=2, verified=True)
        assert review_file_field(photo, [foreign], 1)["status"] == "wrong_owner"
        assert attachment_permission(
            {"id": "sign", "label": "Signature", "type": "file"},
            dict(owned, verified=True),
            1,
            consent=True,
        )["reason"] == "type_mismatch"
        assert list(Path(tmp_path).glob("**/*.jpg")) == []

        browser = BrowserSession()
        outside = _guard(browser)
        try:
            browser.open(notice["application_url"])
            browser.apply_ai_guide(stored, profile_id=1, proposer=lambda _prompt: {"available": False})
            state = browser._page.evaluate(
                """() => ({
                    email: document.getElementById('email').value,
                    caption: document.getElementById('emailcap').textContent,
                    applicant: document.getElementById('applicant').value,
                    witness: document.getElementById('witness-name').value,
                    badge: document.getElementById('badge-number').value,
                    district: document.getElementById('district').selectedOptions[0].text,
                    next: window.fbNext || 0,
                    submitted: window.__submitted === true
                })"""
            )
            assert state["applicant"] == PROFILE["name"]
            assert state["email"] == PROFILE["email"]
            assert state["caption"] == "Remarks"
            assert state["badge"] == ""
            assert state["witness"] == ""
            assert state["district"] == "Select"
            assert state["next"] == 1
            assert state["submitted"] is False

            browser._page.evaluate("() => reveal()")
            browser.apply_ai_guide(stored, profile_id=1, proposer=lambda _prompt: {"available": False})
            review = browser._page.evaluate(
                """() => ({
                    email: document.getElementById('email').value,
                    applicant: document.getElementById('applicant').value,
                    otp: document.getElementById('otp').value,
                    captcha: document.getElementById('captcha').value,
                    password: document.getElementById('password').value,
                    payment: document.getElementById('payment').value,
                    visible: document.getElementById('challenge').style.display,
                    submit: document.getElementById('send').textContent,
                    submitted: window.__submitted === true,
                    next: window.fbNext || 0
                })"""
            )
            assert browser._actor == "human"
            assert browser._handoff_required is True
            assert review["visible"] == "block"
            assert review["submit"] == "Final Submit"
            assert review["otp"] == ""
            assert review["captcha"] == ""
            assert review["password"] == ""
            assert review["payment"] == ""
            assert review["applicant"] == PROFILE["name"]
            assert review["email"] == PROFILE["email"]
            assert review["submitted"] is False
            assert review["next"] == 1
            paused = browser.resume()
            assert paused["resumed"] is False
            assert paused["reason"] == "resume_not_confirmed"
            assert browser._actor == "human"
            assert browser._page.evaluate("() => document.getElementById('otp').value") == ""
            assert requests == [("GET", "/shift")]
            assert outside == []
            assert browser._submission_blocked is False
        finally:
            browser.close()
    finally:
        stop()
