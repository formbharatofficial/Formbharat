"""₹20 FormBharat fill-service fee.

The charge is due after the profile check and before fill assistance.
Government exam fees stay on the official site. This module does not mark
a payment paid unless Razorpay confirms it. A missing UPI VPA or Razorpay
key leaves the order unpaid.
"""

import base64
import hashlib
import hmac
import json
import logging
import os
import re
import sqlite3
from datetime import datetime, timezone
from urllib import error, parse, request

from app.ownership import current_user_id
from app.profile import _validate_profile_id
from app.runtime_config import database_path
from app.vacancy import get_vacancy

FEE_RUPEES = 20
FEE_PAISE = 2000
CURRENCY = "INR"
PURPOSE = "form_fill_service"

_LOG = logging.getLogger(__name__)
_SAFE_ERROR_TOKEN = re.compile(r"[^A-Za-z0-9_ .\-/:]")


class FillFeeError(ValueError):
    """The fill-service fee cannot be created or confirmed."""


def _db_path():
    return database_path()


def init_fill_fee_db():
    connection = sqlite3.connect(_db_path())
    try:
        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS fill_fees (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER,
                profile_id INTEGER NOT NULL,
                vacancy_id INTEGER NOT NULL,
                amount_paise INTEGER NOT NULL,
                currency TEXT NOT NULL,
                purpose TEXT NOT NULL,
                status TEXT NOT NULL,
                method TEXT NOT NULL DEFAULT '',
                provider TEXT NOT NULL DEFAULT '',
                provider_order_id TEXT NOT NULL DEFAULT '',
                provider_payment_id TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL,
                paid_at TEXT,
                application_id INTEGER,
                form_key TEXT NOT NULL DEFAULT '',
                agent_started_at TEXT,
                checkout_state TEXT NOT NULL DEFAULT ''
            )
            """
        )
        columns = {
            row[1] for row in connection.execute("PRAGMA table_info(fill_fees)").fetchall()
        }
        if "application_id" not in columns:
            connection.execute("ALTER TABLE fill_fees ADD COLUMN application_id INTEGER")
        if "form_key" not in columns:
            connection.execute(
                "ALTER TABLE fill_fees ADD COLUMN form_key TEXT NOT NULL DEFAULT ''"
            )
        if "agent_started_at" not in columns:
            connection.execute("ALTER TABLE fill_fees ADD COLUMN agent_started_at TEXT")
        if "checkout_state" not in columns:
            connection.execute(
                "ALTER TABLE fill_fees ADD COLUMN checkout_state TEXT NOT NULL DEFAULT ''"
            )
        application_columns = {
            row[1]
            for row in connection.execute("PRAGMA table_info(fill_applications)").fetchall()
        }
        if application_columns and "start_nonce" not in application_columns:
            connection.execute("ALTER TABLE fill_applications ADD COLUMN start_nonce TEXT")
        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS fill_applications (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL,
                profile_id INTEGER NOT NULL,
                vacancy_id INTEGER,
                form_key TEXT NOT NULL DEFAULT '',
                status TEXT NOT NULL,
                fee_id INTEGER,
                created_at TEXT NOT NULL,
                authorized_at TEXT,
                started_at TEXT,
                start_nonce TEXT
            )
            """
        )
        connection.execute(
            """
            CREATE UNIQUE INDEX IF NOT EXISTS fill_fees_one_payment
            ON fill_fees(provider_payment_id)
            WHERE provider_payment_id != ''
            """
        )
        connection.execute(
            """
            CREATE UNIQUE INDEX IF NOT EXISTS fill_fees_one_application
            ON fill_fees(application_id)
            WHERE application_id IS NOT NULL
            """
        )
        connection.execute(
            """
            CREATE UNIQUE INDEX IF NOT EXISTS fill_applications_one_fee
            ON fill_applications(fee_id)
            WHERE fee_id IS NOT NULL
            """
        )
        connection.commit()
    finally:
        connection.close()


def checkout_mode():
    """Return test, missing, or refused. Live keys never become test mode."""
    key_id = os.environ.get("FORMBHARAT_RAZORPAY_KEY_ID", "").strip()
    secret = os.environ.get("FORMBHARAT_RAZORPAY_KEY_SECRET", "").strip()
    if key_id.startswith("rzp_live"):
        return "refused"
    if not key_id or not secret:
        return "missing"
    if not key_id.startswith("rzp_test_"):
        return "refused"
    return "test"


def local_fill_fee_bypass_enabled():
    """True only for explicit local testing. Production never bypasses the ₹20 gate."""
    if os.environ.get("FORMBHARAT_ENV", "").strip().lower() == "production":
        return False
    return os.environ.get("FORMBHARAT_BYPASS_FILL_FEE", "").strip() == "1"


def razorpay_config_report():
    """Format-only Razorpay config check. Never returns key or secret values."""
    key_id = os.environ.get("FORMBHARAT_RAZORPAY_KEY_ID", "").strip()
    secret = os.environ.get("FORMBHARAT_RAZORPAY_KEY_SECRET", "").strip()
    mode = checkout_mode()
    issues = []
    if not key_id:
        issues.append("key_id_missing")
    elif key_id.startswith("rzp_live"):
        issues.append("key_id_live_refused")
    elif not key_id.startswith("rzp_test_"):
        issues.append("key_id_prefix")
    elif len(key_id) < 10 or len(key_id) > 40:
        issues.append("key_id_length")
    elif not key_id[9:].replace("_", "").isalnum():
        issues.append("key_id_charset")

    if not secret:
        issues.append("secret_missing")
    else:
        # No official Razorpay max length. Reject only clear paste/format mistakes.
        if any(ch.isspace() for ch in secret):
            issues.append("secret_whitespace")
        if not secret.isascii() or not all(32 < ord(ch) < 127 for ch in secret):
            issues.append("secret_charset")
        # Accidental paste of a Key ID or env assignment into the secret field.
        if secret.startswith("rzp_test_") or secret.startswith("rzp_live"):
            issues.append("secret_looks_like_key_id")
        if (
            secret.startswith("FORMBHARAT_RAZORPAY_")
            or "KEY_SECRET=" in secret
            or "KEY_ID=" in secret
        ):
            issues.append("secret_looks_like_env_line")

    return {
        "mode": mode,
        "ok": mode == "test" and not issues,
        "issues": issues,
        "key_id_present": bool(key_id),
        "secret_present": bool(secret),
        "key_id_test_prefix": key_id.startswith("rzp_test_"),
        "key_id_live_prefix": key_id.startswith("rzp_live"),
    }


def _assert_razorpay_test_config():
    """Refuse obviously broken test credentials before any network call."""
    report = razorpay_config_report()
    if report["mode"] != "test":
        raise FillFeeError("Razorpay test checkout is not available.")
    if {
        "secret_whitespace",
        "secret_charset",
        "secret_looks_like_key_id",
        "secret_looks_like_env_line",
    } & set(report["issues"]):
        raise FillFeeError("Razorpay test secret format looks invalid.")
    if "key_id_length" in report["issues"] or "key_id_charset" in report["issues"]:
        raise FillFeeError("Razorpay test key format looks invalid.")
    if "key_id_prefix" in report["issues"] or "key_id_live_refused" in report["issues"]:
        raise FillFeeError("Razorpay test checkout is not available.")


def _sanitize_error_text(value, limit=120):
    text = _SAFE_ERROR_TOKEN.sub("", str(value or "")).strip()
    return text[:limit]


def _sanitize_razorpay_http_reason(exc):
    """Build a short log-safe reason. Never keep bodies, keys, or signatures."""
    status = int(getattr(exc, "code", 0) or 0)
    code = ""
    detail = ""
    try:
        raw = exc.read(4096) if hasattr(exc, "read") else b""
    except Exception:
        raw = b""
    try:
        parsed = json.loads(raw.decode("utf-8")) if raw else {}
    except (UnicodeDecodeError, json.JSONDecodeError, TypeError, ValueError):
        parsed = {}
    err = parsed.get("error") if isinstance(parsed, dict) else None
    if isinstance(err, dict):
        code = _sanitize_error_text(err.get("code") or err.get("reason") or "", 64)
        detail = _sanitize_error_text(
            err.get("description") or err.get("field") or "", 120
        )
    reason = f"http={status}"
    if code:
        reason += f";code={code}"
    if detail:
        reason += f";detail={detail}"
    return status, reason


def _log_razorpay_failure(method, path, status, reason):
    _LOG.warning(
        "Razorpay test request failed method=%s path=%s http_status=%s reason=%s",
        method,
        path,
        status or 0,
        reason,
    )


def fee_settings():
    vpa = os.environ.get("FORMBHARAT_UPI_VPA", "").strip()
    key_id = os.environ.get("FORMBHARAT_RAZORPAY_KEY_ID", "").strip()
    mode = checkout_mode()
    return {
        "rupees": FEE_RUPEES,
        "amount_paise": FEE_PAISE,
        "currency": CURRENCY,
        "purpose": PURPOSE,
        "upi_vpa": vpa,
        "checkout_mode": mode,
        "razorpay_enabled": mode == "test",
        "razorpay_key_id": key_id if mode == "test" else "",
        "collectable": bool(vpa or mode == "test"),
    }


def _row(item):
    return {
        "id": item[0],
        "user_id": item[1],
        "profile_id": item[2],
        "vacancy_id": item[3],
        "amount_paise": item[4],
        "currency": item[5],
        "purpose": item[6],
        "status": item[7],
        "method": item[8],
        "provider": item[9],
        "provider_order_id": item[10],
        "provider_payment_id": item[11],
        "created_at": item[12],
        "paid_at": item[13],
        "application_id": item[14] if len(item) > 14 else None,
        "form_key": item[15] if len(item) > 15 else "",
        "agent_started_at": item[16] if len(item) > 16 else None,
        "checkout_state": item[17] if len(item) > 17 else "",
        "rupees": FEE_RUPEES,
    }


def get_fee(fee_id):
    init_fill_fee_db()
    connection = sqlite3.connect(_db_path())
    try:
        row = connection.execute(
            "SELECT * FROM fill_fees WHERE id = ?",
            (int(fee_id),),
        ).fetchone()
    finally:
        connection.close()
    return None if row is None else _row(row)


def latest_fee(vacancy_id, profile_id, form_key=""):
    _validate_profile_id(profile_id)
    form_key = str(form_key or "").strip().lower()
    if not form_key and get_vacancy(vacancy_id) is None:
        return None
    init_fill_fee_db()
    connection = sqlite3.connect(_db_path())
    try:
        row = connection.execute(
            """
            SELECT * FROM fill_fees
            WHERE vacancy_id = ? AND profile_id = ? AND form_key = ?
            ORDER BY id DESC
            LIMIT 1
            """,
            (int(vacancy_id or 0), int(profile_id), form_key),
        ).fetchone()
    finally:
        connection.close()
    return None if row is None else _row(row)


def has_paid_fee(vacancy_id, profile_id, form_key=""):
    fee = latest_fee(vacancy_id, profile_id, form_key)
    user_id = current_user_id()
    if user_id is None or fee is None or fee.get("user_id") != user_id:
        return False
    if fee["status"] == "paid":
        return True
    # Local testing only: open the FormBharat service-fee gate without changing payment rows.
    return local_fill_fee_bypass_enabled()


def create_fee(vacancy_id, profile_id, method="", form_key=""):
    form_key = str(form_key or "").strip().lower()
    if form_key:
        vacancy_id = 0
    elif get_vacancy(vacancy_id) is None:
        raise FillFeeError("Vacancy not found")
    _validate_profile_id(profile_id)
    existing = latest_fee(vacancy_id, profile_id, form_key)
    if (
        existing is not None
        and existing["status"] == "paid"
        and not existing.get("agent_started_at")
    ):
        return existing
    if existing is not None and existing["status"] in {"unpaid", "pending"}:
        if (
            existing["status"] == "unpaid"
            and not existing.get("provider_order_id")
            and int(existing["amount_paise"]) != FEE_PAISE
        ):
            connection = sqlite3.connect(_db_path())
            try:
                connection.execute(
                    """
                    UPDATE fill_fees
                    SET amount_paise = ?
                    WHERE id = ? AND status = 'unpaid' AND provider_order_id = ''
                    """,
                    (FEE_PAISE, existing["id"]),
                )
                connection.commit()
            finally:
                connection.close()
            existing = get_fee(existing["id"])
        if current_user_id() is not None and not existing.get("application_id"):
            return _bind_new_application(existing)
        return existing
    settings = fee_settings()
    chosen = str(method or "").strip().lower()
    if chosen not in {"", "upi", "card", "netbanking"}:
        raise FillFeeError("Unknown payment method.")
    now = datetime.now(timezone.utc).isoformat()
    init_fill_fee_db()
    connection = sqlite3.connect(_db_path())
    try:
        cursor = connection.execute(
            """
            INSERT INTO fill_fees (
                user_id, profile_id, vacancy_id, amount_paise, currency,
                purpose, status, method, provider, created_at, form_key
            )
            VALUES (?, ?, ?, ?, ?, ?, 'unpaid', ?, '', ?, ?)
            """,
            (
                current_user_id(),
                int(profile_id),
                int(vacancy_id),
                FEE_PAISE,
                CURRENCY,
                PURPOSE,
                chosen,
                now,
                form_key,
            ),
        )
        fee_id = cursor.lastrowid
        connection.commit()
    finally:
        connection.close()
    fee = get_fee(fee_id)
    if current_user_id() is not None and not fee.get("application_id"):
        fee = _bind_new_application(fee)
    return fee


def upi_request(note, paise=None):
    vpa = fee_settings()["upi_vpa"]
    if not vpa:
        return ""
    amount_paise = FEE_PAISE if paise is None else int(paise)
    amount = f"{amount_paise / 100:.2f}"
    return (
        "upi://pay?pa="
        + parse.quote(vpa, safe="")
        + "&pn=FormBharat&am="
        + parse.quote(amount, safe="")
        + "&cu=INR&tn="
        + parse.quote(str(note or "FormBharat fill fee"), safe="")
    )


def upi_link(fee):
    if not fee:
        return ""
    return upi_request(
        f"FormBharat fill fee {fee['id']}",
        fee.get("amount_paise") or FEE_PAISE,
    )


def _razorpay_test_request(method, path, payload=None):
    """Call only Razorpay's test API. Live keys and other hosts are refused."""
    _assert_razorpay_test_config()
    key_id = os.environ.get("FORMBHARAT_RAZORPAY_KEY_ID", "").strip()
    secret = os.environ.get("FORMBHARAT_RAZORPAY_KEY_SECRET", "").strip()
    if method == "POST" and path != "/v1/orders":
        raise FillFeeError("Razorpay test checkout is not available.")
    if method == "GET" and not path.startswith("/v1/payments/pay_"):
        raise FillFeeError("Payment could not be verified.")
    if method not in {"GET", "POST"}:
        raise FillFeeError("Razorpay test checkout is not available.")
    url = "https://api.razorpay.com" + path
    data = None if payload is None else json.dumps(payload).encode("utf-8")
    outgoing = request.Request(url, data=data, method=method)
    token = base64.b64encode(f"{key_id}:{secret}".encode("utf-8")).decode("ascii")
    outgoing.add_header("Authorization", "Basic " + token)
    if data is not None:
        outgoing.add_header("Content-Type", "application/json")

    class _RefuseRedirect(request.HTTPRedirectHandler):
        def redirect_request(self, req, fp, code, msg, headers, newurl):
            raise FillFeeError("Razorpay test checkout is not available.")

    order_call = method == "POST" and path == "/v1/orders"
    fail_user = (
        "Razorpay order could not be created."
        if order_call
        else "Payment could not be verified."
    )
    opener = request.build_opener(_RefuseRedirect)
    try:
        with opener.open(outgoing, timeout=20) as response:
            if response.geturl() != url:
                raise FillFeeError("Razorpay test checkout is not available.")
            raw = response.read()
    except FillFeeError:
        raise
    except error.HTTPError as exc:
        status, reason = _sanitize_razorpay_http_reason(exc)
        try:
            exc.close()
        except Exception:
            pass
        _log_razorpay_failure(method, path, status, reason)
        if order_call and status:
            raise FillFeeError(
                f"Razorpay order could not be created (HTTP {status})."
            ) from None
        raise FillFeeError(fail_user) from None
    except (OSError, TimeoutError) as exc:
        _log_razorpay_failure(
            method,
            path,
            0,
            f"network={_sanitize_error_text(type(exc).__name__, 40)}",
        )
        if order_call:
            raise FillFeeError(
                "Razorpay order could not be created (network error)."
            ) from None
        raise FillFeeError(fail_user) from None
    try:
        parsed = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        _log_razorpay_failure(method, path, 0, "invalid_json")
        raise FillFeeError(fail_user) from None
    if not isinstance(parsed, dict):
        _log_razorpay_failure(method, path, 0, "non_object_json")
        raise FillFeeError(fail_user) from None
    return parsed


def order_transport(payload):
    """Create one Razorpay test order. A non-test key never leaves this machine."""
    _assert_razorpay_test_config()
    try:
        amount = int(payload.get("amount"))
    except (TypeError, ValueError):
        amount = 0
    if amount != FEE_PAISE or str(payload.get("currency") or "") != CURRENCY:
        raise FillFeeError("Payment amount was rejected.")
    return _razorpay_test_request("POST", "/v1/orders", payload)


def payment_state(fee):
    """Hindi and English text for the payment the user can see."""
    status = str((fee or {}).get("status") or "unpaid")
    checkout = str((fee or {}).get("checkout_state") or "")
    if status == "paid":
        state = "paid"
    elif checkout in {"failed", "cancelled", "verification_pending", "pending"}:
        state = checkout
    elif status == "pending":
        state = "pending"
    else:
        state = "unpaid"
    text = {
        "paid": ("भुगतान सफल हुआ।", "Payment successful."),
        "pending": ("भुगतान लंबित है।", "Payment is pending."),
        "verification_pending": ("सत्यापन लंबित है।", "Verification is pending."),
        "failed": ("भुगतान असफल रहा।", "Payment failed."),
        "cancelled": ("भुगतान रद्द हुआ। फिर कोशिश करें।", "Payment was cancelled. You can try again."),
        "unpaid": ("भुगतान बाकी है।", "Payment is still due."),
    }
    hindi, english = text[state]
    return {"state": state, "hi": hindi, "en": english}


def create_test_order(fee_id, transport=None):
    """Create one ₹20 INR test order for this user's unpaid application."""
    if checkout_mode() != "test":
        raise FillFeeError("Razorpay test checkout is not available.")
    if transport is None:
        _assert_razorpay_test_config()
    user_id = current_user_id()
    if user_id is None:
        raise FillFeeError("Login is required.")
    fee = get_fee(fee_id)
    if fee is None or fee.get("user_id") != user_id:
        raise FillFeeError("That payment could not be matched.")
    if int(fee.get("amount_paise") or 0) != FEE_PAISE or fee.get("currency") != CURRENCY:
        raise FillFeeError("Payment amount was rejected.")
    if fee.get("status") == "paid":
        return fee
    if fee.get("provider_order_id") and fee.get("checkout_state") not in {"failed", "cancelled"}:
        return fee
    sender = order_transport if transport is None else transport
    payload = {
        "amount": FEE_PAISE,
        "currency": CURRENCY,
        "receipt": f"fb-fill-{fee['id']}",
        "payment_capture": 1,
        "notes": {
            "purpose": PURPOSE,
            "fee_id": str(fee["id"]),
            "application_id": str(fee.get("application_id") or ""),
            "user_id": str(user_id),
            "profile_id": str(fee["profile_id"]),
        },
    }
    try:
        body = sender(dict(payload))
    except FillFeeError:
        raise
    except (OSError, TimeoutError, ValueError, TypeError):
        raise FillFeeError("Razorpay order could not be created.")
    if not isinstance(body, dict):
        raise FillFeeError("Razorpay order could not be created.")
    try:
        amount = int(body.get("amount"))
    except (TypeError, ValueError):
        amount = 0
    order_id = str(body.get("id") or "")
    if amount != FEE_PAISE or str(body.get("currency") or "") != CURRENCY or not order_id.startswith("order_"):
        raise FillFeeError("Payment amount was rejected.")
    notes = body.get("notes") if isinstance(body.get("notes"), dict) else payload["notes"]
    if str(notes.get("application_id") or "") != str(fee.get("application_id") or ""):
        raise FillFeeError("This payment belongs to another application.")
    if str(notes.get("user_id") or "") != str(user_id):
        raise FillFeeError("This payment belongs to another application.")
    connection = sqlite3.connect(_db_path())
    try:
        connection.execute("BEGIN IMMEDIATE")
        connection.execute(
            """
            UPDATE fill_fees
            SET provider = 'razorpay', provider_order_id = ?, status = 'pending',
                checkout_state = 'pending'
            WHERE id = ? AND user_id = ? AND status IN ('unpaid', 'pending')
              AND amount_paise = ? AND currency = ?
            """,
            (order_id, fee["id"], user_id, FEE_PAISE, CURRENCY),
        )
        connection.commit()
    finally:
        connection.close()
    return get_fee(fee["id"])


def record_checkout_event(fee_id, event):
    """Record cancel, failure, or verification without marking the fee paid."""
    user_id = current_user_id()
    if user_id is None:
        raise FillFeeError("Login is required.")
    event = str(event or "").strip().lower()
    if event not in {"cancel", "fail", "verifying"}:
        raise FillFeeError("That payment could not be matched.")
    state = {"cancel": "cancelled", "fail": "failed", "verifying": "verification_pending"}[event]
    connection = sqlite3.connect(_db_path())
    try:
        connection.execute("BEGIN IMMEDIATE")
        changed = connection.execute(
            """
            UPDATE fill_fees
            SET checkout_state = ?
            WHERE id = ? AND user_id = ? AND status != 'paid'
            """,
            (state, int(fee_id), user_id),
        ).rowcount
        connection.commit()
    finally:
        connection.close()
    if changed != 1:
        raise FillFeeError("That payment could not be matched.")
    return get_fee(fee_id)


def checkout_public(fee):
    """Values the browser may see. The secret is never included."""
    mode = checkout_mode()
    state = payment_state(fee)
    return {
        "mode": mode,
        "ready": mode == "test" and bool((fee or {}).get("provider_order_id")) and state["state"] not in {"paid", "failed", "cancelled"},
        "key_id": fee_settings()["razorpay_key_id"],
        "order_id": (fee or {}).get("provider_order_id") or "",
        "amount": FEE_PAISE,
        "currency": CURRENCY,
        "application_id": (fee or {}).get("application_id") or "",
        "state": state["state"],
        "hi": state["hi"],
        "en": state["en"],
        "local": os.environ.get("FORMBHARAT_RAZORPAY_LOCAL_CHECKOUT", "").strip() == "1",
    }


def payment_lookup(payment_id):
    """Read one payment from the Razorpay test API. Live mode never calls out."""
    if checkout_mode() != "test":
        raise FillFeeError("Payment lookup is not enabled.")
    payment_id = str(payment_id or "")
    if not payment_id.startswith("pay_") or not payment_id.replace("_", "").isalnum():
        raise FillFeeError("Payment could not be verified.")
    return _razorpay_test_request("GET", "/v1/payments/" + payment_id)


def _signature_matches(order_id, payment_id, signature):
    secret = os.environ.get("FORMBHARAT_RAZORPAY_KEY_SECRET", "").strip()
    if not secret:
        raise FillFeeError("Razorpay is not configured.")
    supplied = "" if signature is None else str(signature)
    expected = hmac.new(
        secret.encode("utf-8"),
        f"{order_id}|{payment_id}".encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()
    if len(supplied) != len(expected) or not hmac.compare_digest(supplied, expected):
        raise FillFeeError("Payment signature was rejected.")


def _captured_payment(payment, order_id, payment_id):
    if not isinstance(payment, dict):
        raise FillFeeError("Payment could not be verified.")
    status = str(payment.get("status") or "").strip().lower()
    if status != "captured":
        raise FillFeeError("Payment was not captured.")
    try:
        amount = int(payment.get("amount"))
    except (TypeError, ValueError):
        amount = 0
    if amount != FEE_PAISE:
        raise FillFeeError("Payment amount was rejected.")
    if str(payment.get("currency") or "").strip().upper() != CURRENCY:
        raise FillFeeError("Payment currency was rejected.")
    if str(payment.get("order_id") or "") != str(order_id):
        raise FillFeeError("Payment order did not match.")
    if str(payment.get("id") or "") != str(payment_id):
        raise FillFeeError("Payment id did not match.")


def remember_provider_order(fee_id, order_id):
    """Store an order id locally. This does not contact Razorpay or mark paid."""
    user_id = current_user_id()
    if user_id is None:
        raise FillFeeError("Login is required.")
    order_id = str(order_id or "").strip()
    if not order_id:
        raise FillFeeError("Razorpay order could not be created.")
    init_fill_fee_db()
    connection = sqlite3.connect(_db_path())
    try:
        connection.execute("BEGIN IMMEDIATE")
        row = connection.execute(
            "SELECT * FROM fill_fees WHERE id = ?",
            (int(fee_id),),
        ).fetchone()
        fee = None if row is None else _row(row)
        if (
            fee is None
            or fee.get("user_id") != user_id
            or int(fee.get("amount_paise") or 0) != FEE_PAISE
            or fee.get("currency") != CURRENCY
            or fee.get("status") not in {"unpaid", "pending"}
        ):
            connection.rollback()
            raise FillFeeError("That payment could not be matched.")
        if fee.get("provider_order_id") and fee.get("provider_order_id") != order_id:
            connection.rollback()
            raise FillFeeError("Payment order did not match.")
        connection.execute(
            """
            UPDATE fill_fees
            SET provider = 'razorpay', provider_order_id = ?, status = 'pending'
            WHERE id = ? AND status IN ('unpaid', 'pending')
            """,
            (order_id, fee["id"]),
        )
        connection.commit()
    except FillFeeError:
        raise
    finally:
        connection.close()
    return get_fee(fee_id)


def _bind_new_application(fee):
    user_id = current_user_id()
    if user_id is None or fee.get("user_id") != user_id:
        raise FillFeeError("Login is required.")
    now = datetime.now(timezone.utc).isoformat()
    connection = sqlite3.connect(_db_path())
    try:
        connection.execute("BEGIN IMMEDIATE")
        cursor = connection.execute(
            """
            INSERT INTO fill_applications (
                user_id, profile_id, vacancy_id, form_key, status, created_at
            ) VALUES (?, ?, ?, ?, 'created', ?)
            """,
            (
                user_id,
                int(fee["profile_id"]),
                int(fee["vacancy_id"]) if not fee.get("form_key") else None,
                str(fee.get("form_key") or ""),
                now,
            ),
        )
        application_id = cursor.lastrowid
        connection.execute(
            """
            UPDATE fill_fees
            SET application_id = ?
            WHERE id = ? AND application_id IS NULL AND user_id = ?
            """,
            (application_id, fee["id"], user_id),
        )
        connection.execute(
            "UPDATE fill_applications SET fee_id = ? WHERE id = ?",
            (fee["id"], application_id),
        )
        connection.commit()
    finally:
        connection.close()
    return get_fee(fee["id"])


def confirm_razorpay_payment(order_id, payment_id, signature, lookup=None):
    user_id = current_user_id()
    if user_id is None:
        raise FillFeeError("Login is required.")
    payment_id = str(payment_id or "").strip()
    order_id = str(order_id or "").strip()
    if not payment_id or not order_id:
        raise FillFeeError("That payment could not be matched.")
    _signature_matches(order_id, payment_id, signature)
    reader = payment_lookup if lookup is None else lookup
    try:
        payment = reader(payment_id)
    except FillFeeError:
        raise
    except (OSError, ValueError, TypeError):
        raise FillFeeError("Payment could not be verified.")
    _captured_payment(payment, order_id, payment_id)
    init_fill_fee_db()
    now = datetime.now(timezone.utc).isoformat()
    connection = sqlite3.connect(_db_path())
    try:
        connection.execute("BEGIN IMMEDIATE")
        row = connection.execute(
            "SELECT * FROM fill_fees WHERE provider_order_id = ?",
            (order_id,),
        ).fetchone()
        fee = None if row is None else _row(row)
        if fee is None or fee.get("user_id") != user_id:
            connection.rollback()
            raise FillFeeError("That payment could not be matched.")
        if fee.get("status") == "paid" and fee.get("provider_payment_id") == payment_id:
            connection.commit()
            return fee
        if fee.get("status") == "paid":
            connection.rollback()
            raise FillFeeError("That payment could not be matched.")
        taken = connection.execute(
            """
            SELECT id FROM fill_fees
            WHERE provider_payment_id = ? AND id != ?
            """,
            (payment_id, fee["id"]),
        ).fetchone()
        if taken is not None:
            connection.rollback()
            raise FillFeeError("That payment was already used.")
        if int(fee.get("amount_paise") or 0) != FEE_PAISE or fee.get("currency") != CURRENCY:
            connection.rollback()
            raise FillFeeError("Payment amount was rejected.")
        try:
            changed = connection.execute(
                """
                UPDATE fill_fees
                SET status = 'paid',
                    checkout_state = 'paid',
                    provider_payment_id = ?,
                    paid_at = ?,
                    method = CASE WHEN method = '' THEN 'razorpay' ELSE method END
                WHERE id = ? AND provider_order_id = ?
                  AND status IN ('unpaid', 'pending')
                  AND amount_paise = ? AND currency = ?
                """,
                (payment_id, now, fee["id"], order_id, FEE_PAISE, CURRENCY),
            ).rowcount
        except sqlite3.IntegrityError:
            connection.rollback()
            raise FillFeeError("That payment was already used.")
        if changed != 1:
            connection.rollback()
            raise FillFeeError("That payment could not be matched.")
        if fee.get("application_id") is not None:
            connection.execute(
                """
                UPDATE fill_applications
                SET status = 'authorized', authorized_at = ?, fee_id = ?
                WHERE id = ? AND user_id = ? AND profile_id = ?
                  AND status = 'created'
                """,
                (now, fee["id"], fee["application_id"], user_id, fee["profile_id"]),
            )
        connection.commit()
    except FillFeeError:
        raise
    finally:
        connection.close()
    return get_fee(fee["id"])


def latest_started_application(profile_id, form_key="", vacancy_id=None):
    """The caller's newest started application for this form, if one exists."""
    user_id = current_user_id()
    if user_id is None:
        return None
    try:
        profile_id = int(profile_id)
    except (TypeError, ValueError):
        return None
    form_key = str(form_key or "").strip().lower()
    init_fill_fee_db()
    connection = sqlite3.connect(_db_path())
    try:
        if form_key:
            row = connection.execute(
                """
                SELECT id FROM fill_applications
                WHERE user_id = ? AND profile_id = ? AND form_key = ? AND status = 'started'
                ORDER BY id DESC LIMIT 1
                """,
                (user_id, profile_id, form_key),
            ).fetchone()
        else:
            row = connection.execute(
                """
                SELECT id FROM fill_applications
                WHERE user_id = ? AND profile_id = ? AND vacancy_id = ? AND status = 'started'
                ORDER BY id DESC LIMIT 1
                """,
                (user_id, profile_id, int(vacancy_id or 0)),
            ).fetchone()
    finally:
        connection.close()
    if row is None:
        return None
    return get_application(row[0])


def get_application(application_id):
    init_fill_fee_db()
    connection = sqlite3.connect(_db_path())
    try:
        row = connection.execute(
            "SELECT * FROM fill_applications WHERE id = ?",
            (int(application_id),),
        ).fetchone()
    finally:
        connection.close()
    if row is None:
        return None
    return {
        "id": row[0],
        "user_id": row[1],
        "profile_id": row[2],
        "vacancy_id": row[3],
        "form_key": row[4],
        "status": row[5],
        "fee_id": row[6],
        "created_at": row[7],
        "authorized_at": row[8],
        "started_at": row[9],
        "start_nonce": row[10] if len(row) > 10 else None,
    }


def consume_agent_start(application_id, profile_id, nonce, vacancy_id=None, form_key=""):
    """Accept the one server-issued start token. A second use is rejected."""
    user_id = current_user_id()
    if user_id is None or not nonce:
        raise FillFeeError("A verified payment is required.")
    form_key = str(form_key or "").strip().lower()
    connection = sqlite3.connect(_db_path())
    try:
        connection.execute("BEGIN IMMEDIATE")
        row = connection.execute(
            "SELECT * FROM fill_applications WHERE id = ?",
            (int(application_id),),
        ).fetchone()
        if row is None or row[1] != user_id or row[2] != int(profile_id):
            connection.rollback()
            raise FillFeeError("This payment belongs to another application.")
        if (row[4] or "") != form_key and (row[4] or "" or form_key):
            if (row[4] or "") != form_key:
                connection.rollback()
                raise FillFeeError("This payment belongs to another application.")
        if not (row[4] or ""):
            try:
                same_vacancy = int(row[3]) == int(vacancy_id)
            except (TypeError, ValueError):
                same_vacancy = False
            if not same_vacancy:
                connection.rollback()
                raise FillFeeError("This payment belongs to another application.")
        changed = connection.execute(
            """
            UPDATE fill_applications
            SET start_nonce = NULL
            WHERE id = ? AND start_nonce = ? AND status = 'started'
              AND user_id = ? AND profile_id = ?
            """,
            (int(application_id), str(nonce), user_id, int(profile_id)),
        ).rowcount
        if changed != 1:
            connection.rollback()
            raise FillFeeError("This application already started.")
        connection.commit()
    except FillFeeError:
        raise
    finally:
        connection.close()
    return get_application(application_id)


def claim_agent_start(
    application_id,
    profile_id,
    vacancy_id=None,
    form_key="",
    continue_existing=False,
):
    """Move one authorized application to started, once."""
    user_id = current_user_id()
    if user_id is None:
        raise FillFeeError("Login is required.")
    try:
        application_id = int(application_id)
        profile_id = int(profile_id)
    except (TypeError, ValueError):
        raise FillFeeError("A verified payment is required.")
    form_key = str(form_key or "").strip().lower()
    init_fill_fee_db()
    now = datetime.now(timezone.utc).isoformat()
    connection = sqlite3.connect(_db_path())
    try:
        connection.execute("BEGIN IMMEDIATE")
        application = connection.execute(
            "SELECT * FROM fill_applications WHERE id = ?",
            (application_id,),
        ).fetchone()
        if application is None:
            connection.rollback()
            raise FillFeeError("A verified payment is required.")
        record = {
            "user_id": application[1],
            "profile_id": application[2],
            "vacancy_id": application[3],
            "form_key": application[4] or "",
            "status": application[5],
            "fee_id": application[6],
        }
        if record["user_id"] != user_id or record["profile_id"] != profile_id:
            connection.rollback()
            raise FillFeeError("This payment belongs to another application.")
        if record["form_key"]:
            if record["form_key"] != form_key:
                connection.rollback()
                raise FillFeeError("This payment belongs to another application.")
        else:
            try:
                same_vacancy = int(record["vacancy_id"]) == int(vacancy_id)
            except (TypeError, ValueError):
                same_vacancy = False
            if not same_vacancy:
                connection.rollback()
                raise FillFeeError("This payment belongs to another application.")
        fee_row = connection.execute(
            "SELECT * FROM fill_fees WHERE id = ?",
            (record["fee_id"],),
        ).fetchone()
        fee = None if fee_row is None else _row(fee_row)
        bypass = local_fill_fee_bypass_enabled()
        if (
            fee is None
            or fee.get("user_id") != user_id
            or fee.get("application_id") != application_id
            or int(fee.get("amount_paise") or 0) != FEE_PAISE
            or fee.get("currency") != CURRENCY
        ):
            connection.rollback()
            raise FillFeeError("A verified payment is required.")
        if not bypass:
            if fee.get("status") != "paid" or not str(
                fee.get("provider_payment_id") or ""
            ).strip():
                connection.rollback()
                raise FillFeeError("A verified payment is required.")
        else:
            _LOG.warning(
                "FORMBHARAT_BYPASS_FILL_FEE active: starting fill without verified ₹20 payment"
            )
        if record["status"] == "started":
            if continue_existing:
                from app.application_tracker import ensure_assisted_record
                ensure_assisted_record(
                    connection,
                    user_id,
                    profile_id,
                    record.get("vacancy_id"),
                    fee["id"],
                )
                connection.commit()
                return get_application(application_id)
            connection.rollback()
            raise FillFeeError("This application already started.")
        allowed_statuses = {"authorized", "created"} if bypass else {"authorized"}
        if record["status"] not in allowed_statuses:
            connection.rollback()
            raise FillFeeError("A verified payment is required.")
        if continue_existing:
            connection.rollback()
            raise FillFeeError("A verified payment is required.")
        import secrets as _secrets
        nonce = _secrets.token_urlsafe(16)
        placeholders = ",".join("?" for _ in allowed_statuses)
        changed = connection.execute(
            f"""
            UPDATE fill_applications
            SET status = 'started', started_at = ?, start_nonce = ?
            WHERE id = ? AND status IN ({placeholders})
              AND user_id = ? AND profile_id = ?
            """,
            (now, nonce, application_id, *sorted(allowed_statuses), user_id, profile_id),
        ).rowcount
        if changed != 1:
            connection.rollback()
            raise FillFeeError("This application already started.")
        # Do not mark the fee paid under bypass — only record that assist started.
        connection.execute(
            """
            UPDATE fill_fees
            SET agent_started_at = ?
            WHERE id = ? AND application_id = ? AND agent_started_at IS NULL
            """,
            (now, fee["id"], application_id),
        )
        from app.application_tracker import ensure_assisted_record
        ensure_assisted_record(
            connection,
            user_id,
            profile_id,
            record.get("vacancy_id"),
            fee["id"],
        )
        connection.commit()
    except FillFeeError:
        raise
    finally:
        connection.close()
    return get_application(application_id)
