"""Local Profile–Document reconciliation.

Compares saved Profile fields with extracted document values using
document-type provenance. No Profile or document value is overwritten.
Personal values are not sent to Gemini or any other external service.
"""

from __future__ import annotations

import hashlib
import json
import re
import sqlite3
from datetime import datetime, timezone
from unicodedata import normalize as unicode_normalize

from app.profile import PROFILE_FIELDS, _validate_profile_id, get_profile, init_db


STATUS_MATCH = "match"
STATUS_MISMATCH = "mismatch"
STATUS_MISSING = "missing"
STATUS_UNREADABLE = "unreadable"
STATUS_NOT_APPLICABLE = "not_applicable"

CRITICAL_FIELDS = (
    "name",
    "dob",
    "father_name",
    "mother_name",
    "guardian_name",
)

COMPARABLE_FIELDS = CRITICAL_FIELDS + ("address", "category", "gender")

DOCUMENT_FIELDS = {
    "aadhaar": ("name", "dob", "address", "gender"),
    "pan": ("name",),
    "identity": ("name", "dob", "address", "gender"),
    "10th": (
        "name",
        "dob",
        "father_name",
        "mother_name",
        "tenth_roll_number",
        "tenth_passing_year",
    ),
    "12th": (
        "name",
        "dob",
        "father_name",
        "mother_name",
        "twelfth_roll_number",
        "twelfth_passing_year",
    ),
    "education": ("name", "dob", "father_name", "mother_name"),
    "graduation": (
        "name",
        "dob",
        "father_name",
        "graduation_roll_number",
        "graduation_passing_year",
    ),
    "category": ("name", "category"),
    "domicile": ("name", "dob", "address"),
    "income": ("name", "address", "father_name"),
    "photo": (),
    "signature": (),
    "other": (),
}

FIELD_LABELS = {
    "name": ("Name", "नाम"),
    "dob": ("Date of birth", "जन्म तिथि"),
    "father_name": ("Father's name", "पिता का नाम"),
    "mother_name": ("Mother's name", "माता का नाम"),
    "guardian_name": ("Guardian's name", "अभिभावक का नाम"),
    "address": ("Address", "पता"),
    "category": ("Category", "श्रेणी"),
    "gender": ("Gender", "लिंग"),
    "tenth_roll_number": ("10th roll number", "10वीं रोल नंबर"),
    "tenth_passing_year": ("10th passing year", "10वीं उत्तीर्ण वर्ष"),
    "twelfth_roll_number": ("12th roll number", "12वीं रोल नंबर"),
    "twelfth_passing_year": ("12th passing year", "12वीं उत्तीर्ण वर्ष"),
    "graduation_roll_number": ("Graduation roll number", "स्नातक रोल नंबर"),
    "graduation_passing_year": ("Graduation passing year", "स्नातक उत्तीर्ण वर्ष"),
}

STATUS_LABELS = {
    STATUS_MATCH: ("Match", "मेल"),
    STATUS_MISMATCH: ("Mismatch", "अंतर"),
    STATUS_MISSING: ("Missing information", "जानकारी नहीं मिली"),
    STATUS_UNREADABLE: ("Unreadable / low confidence", "पढ़ा नहीं गया / कम स्पष्ट"),
    STATUS_NOT_APPLICABLE: ("Not applicable", "लागू नहीं"),
}

DOC_TYPE_LABELS = {
    "aadhaar": "Aadhaar",
    "pan": "PAN",
    "identity": "Identity",
    "10th": "10th certificate",
    "12th": "12th certificate",
    "education": "Educational certificate",
    "graduation": "Graduation certificate",
    "category": "Category certificate",
    "domicile": "Domicile",
    "income": "Income certificate",
    "photo": "Photograph",
    "signature": "Signature",
    "other": "Other document",
}

_LOW_CONFIDENCE = {"low", "poor", "unreadable", "failed", "weak"}
_PUNCT = re.compile(r"[.,'’`\"()\[\]/\\:;|_+-]+")
_MULTI_SPACE = re.compile(r"\s+")
_DATE_FORMATS = (
    "%Y-%m-%d",
    "%d-%m-%Y",
    "%d/%m/%Y",
    "%d.%m.%Y",
    "%Y/%m/%d",
    "%d-%m-%y",
    "%d/%m/%y",
)
_GENDER_ALIASES = {
    "m": "male",
    "male": "male",
    "पुरुष": "male",
    "f": "female",
    "female": "female",
    "महिला": "female",
    "other": "other",
    "trans": "other",
    "अन्य": "other",
}
_CATEGORY_ALIASES = {
    "general": "general",
    "gen": "general",
    "ur": "general",
    "obc": "obc",
    "o.b.c": "obc",
    "sc": "sc",
    "st": "st",
    "ews": "ews",
}


def _db_path():
    from app import profile

    return profile.DB_PATH


def _documents_db_path():
    from app import document_vault

    return document_vault.DB_PATH


def _now():
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def _safe_connect(path):
    if path is None:
        return None
    try:
        from app.runtime_config import is_repository_database

        if os_env_pytest() and is_repository_database(path):
            return None
    except Exception:
        pass
    try:
        connection = sqlite3.connect(path)
        connection.row_factory = sqlite3.Row
        return connection
    except (sqlite3.Error, RuntimeError, TypeError, ValueError, OSError):
        return None


def os_env_pytest():
    import os

    return bool(os.environ.get("PYTEST_CURRENT_TEST"))


def init_verification_db(db_path=None):
    """Create verification tables next to the Profile database."""
    init_db()
    connection = _safe_connect(db_path or _db_path())
    if connection is None:
        return
    try:
        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS profile_document_verification (
                profile_id INTEGER PRIMARY KEY,
                owner_user_id INTEGER,
                fingerprint TEXT NOT NULL DEFAULT '',
                summary TEXT NOT NULL DEFAULT '{}',
                critical INTEGER NOT NULL DEFAULT 0,
                updated_at TEXT NOT NULL
            )
            """
        )
        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS profile_document_field_checks (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                profile_id INTEGER NOT NULL,
                owner_user_id INTEGER,
                document_id INTEGER NOT NULL,
                document_type TEXT NOT NULL,
                document_name TEXT NOT NULL DEFAULT '',
                field_key TEXT NOT NULL,
                status TEXT NOT NULL,
                profile_value TEXT NOT NULL DEFAULT '',
                document_value TEXT NOT NULL DEFAULT '',
                reason_en TEXT NOT NULL DEFAULT '',
                reason_hi TEXT NOT NULL DEFAULT '',
                critical INTEGER NOT NULL DEFAULT 0,
                provenance TEXT NOT NULL DEFAULT '',
                updated_at TEXT NOT NULL,
                UNIQUE(profile_id, document_id, field_key)
            )
            """
        )
        connection.commit()
    finally:
        connection.close()


def normalize_text(value):
    text = unicode_normalize("NFKC", str(value or ""))
    text = _PUNCT.sub(" ", text)
    text = _MULTI_SPACE.sub(" ", text).strip()
    return text.casefold()


def parse_date(value):
    text = " ".join(str(value or "").split())
    if not text:
        return None
    candidates = [text, text.replace("/", "-").replace(".", "-")]
    seen = []
    for candidate in candidates:
        if candidate in seen:
            continue
        seen.append(candidate)
        for fmt in _DATE_FORMATS:
            try:
                parsed = datetime.strptime(candidate, fmt)
            except ValueError:
                continue
            year = parsed.year
            if year < 100:
                year += 1900 if year >= 30 else 2000
            try:
                return datetime(year, parsed.month, parsed.day).date()
            except ValueError:
                return None
    return None


def values_equal(field, profile_value, document_value):
    if field == "dob":
        profile_date = parse_date(profile_value)
        document_date = parse_date(document_value)
        if profile_date and document_date:
            return profile_date == document_date
        return normalize_text(profile_value) == normalize_text(document_value)
    if field == "gender":
        left = _alias(_GENDER_ALIASES, profile_value)
        right = _alias(_GENDER_ALIASES, document_value)
        if left and right:
            return left == right
        return normalize_text(profile_value) == normalize_text(document_value)
    if field == "category":
        left = _alias(_CATEGORY_ALIASES, profile_value) or normalize_text(profile_value)
        right = _alias(_CATEGORY_ALIASES, document_value) or normalize_text(
            document_value
        )
        return bool(left) and left == right
    return normalize_text(profile_value) == normalize_text(document_value)


def _alias(mapping, value):
    folded = normalize_text(value).replace(" ", "")
    return mapping.get(folded, "")


def _display(value):
    return " ".join(str(value or "").split())


def _field_labels(field):
    return FIELD_LABELS.get(field, (field.replace("_", " ").title(), field))


def _status_labels(status):
    return STATUS_LABELS.get(status, (status, status))


def _doc_label(doc_type):
    key = str(doc_type or "").strip().lower()
    return DOC_TYPE_LABELS.get(key, str(doc_type or "Document"))


def supported_fields_for(doc_type, extracted):
    key = str(doc_type or "").strip().lower()
    if key in {"photo", "signature"}:
        return ()
    declared = DOCUMENT_FIELDS.get(key)
    if declared:
        return declared
    data = extracted if isinstance(extracted, dict) else {}
    return tuple(
        field for field in COMPARABLE_FIELDS if _display(data.get(field))
    )


def _confidence_is_low(extracted, field=None):
    if not isinstance(extracted, dict):
        return True
    numeric = extracted.get("ocr_confidence", extracted.get("confidence"))
    if isinstance(numeric, (int, float)) and numeric < 0.55:
        return True
    if isinstance(numeric, str) and numeric.strip().lower() in _LOW_CONFIDENCE:
        return True
    per_field = extracted.get("field_confidence")
    if field and isinstance(per_field, dict):
        item = per_field.get(field)
        if isinstance(item, (int, float)) and item < 0.55:
            return True
        if isinstance(item, str) and item.strip().lower() in _LOW_CONFIDENCE:
            return True
    return False


def _extracted_payload(raw):
    from app.document_encryption import reveal_text

    text = reveal_text(raw or "")
    if not str(text or "").strip():
        return {}, True
    try:
        data = json.loads(text)
    except (TypeError, json.JSONDecodeError):
        return {}, True
    if not isinstance(data, dict):
        return {}, True
    return data, False


def _compare_field(field, profile_value, document_value, extracted, processing_status):
    english, hindi = _field_labels(field)
    profile_text = _display(profile_value)
    document_text = _display(document_value)
    failed = str(processing_status or "").strip().lower() in {"failed", "error"}
    if failed or _confidence_is_low(extracted, field):
        return {
            "status": STATUS_UNREADABLE,
            "reason_en": f"{english} could not be read reliably from this document.",
            "reason_hi": f"इस दस्तावेज़ से {hindi} विश्वसनीय रूप से नहीं पढ़ा गया।",
            "action_en": "Review the document or upload a clearer copy.",
            "action_hi": "दस्तावेज़ जाँचें या साफ़ प्रति अपलोड करें।",
        }
    if not document_text:
        return {
            "status": STATUS_MISSING,
            "reason_en": f"This document did not provide {english}. Absence is not a mismatch.",
            "reason_hi": f"इस दस्तावेज़ में {hindi} नहीं मिला। जानकारी न होना अंतर नहीं है।",
            "action_en": "No correction is required for this field unless you expected it on this document.",
            "action_hi": "जब तक आप इस दस्तावेज़ पर यह जानकारी नहीं चाहते, सुधार आवश्यक नहीं है।",
        }
    if not profile_text:
        return {
            "status": STATUS_MISSING,
            "reason_en": f"Profile {english} is empty while the document has a value.",
            "reason_hi": f"प्रोफ़ाइल में {hindi} खाली है, दस्तावेज़ में मान है।",
            "action_en": "Edit the Profile if this document belongs to you.",
            "action_hi": "यदि यह दस्तावेज़ आपका है तो प्रोफ़ाइल भरें।",
        }
    if values_equal(field, profile_text, document_text):
        return {
            "status": STATUS_MATCH,
            "reason_en": f"{english} matches this document.",
            "reason_hi": f"{hindi} इस दस्तावेज़ से मेल खाता है।",
            "action_en": "No action required.",
            "action_hi": "कोई कार्रवाई आवश्यक नहीं।",
        }
    return {
        "status": STATUS_MISMATCH,
        "reason_en": f"{english} on the Profile does not match this document.",
        "reason_hi": f"प्रोफ़ाइल का {hindi} इस दस्तावेज़ से मेल नहीं खाता।",
        "action_en": "Edit the Profile or replace the document. FormBharat will not choose a value for you.",
        "action_hi": "प्रोफ़ाइल संपादित करें या दस्तावेज़ बदलें। FormBharat स्वयं कोई मान नहीं चुनेगा।",
    }


def compare_document(profile, document):
    """Compare one owned document against the saved Profile."""
    if not isinstance(profile, dict):
        raise ValueError("profile data must be a dictionary")
    if not isinstance(document, dict):
        raise ValueError("document must be a dictionary")
    doc_type = str(document.get("doc_type") or "").strip().lower()
    extracted, broken = _extracted_payload(document.get("extracted_data"))
    processing = str(document.get("processing_status") or "processed")
    fields = supported_fields_for(doc_type, extracted)
    checks = []
    if not fields:
        checks.append(
            {
                "field_key": "",
                "status": STATUS_NOT_APPLICABLE,
                "profile_value": "",
                "document_value": "",
                "reason_en": "This document type is not compared against Profile identity fields.",
                "reason_hi": "इस दस्तावेज़ प्रकार की प्रोफ़ाइल पहचान से तुलना नहीं होती।",
                "action_en": "No action required.",
                "action_hi": "कोई कार्रवाई आवश्यक नहीं।",
                "critical": False,
                "provenance": doc_type or "unknown",
            }
        )
        return checks
    if broken:
        extracted = {}
        processing = "failed"
    for field in fields:
        if field not in PROFILE_FIELDS and field not in COMPARABLE_FIELDS:
            continue
        document_value = extracted.get(field, "")
        result = _compare_field(
            field,
            profile.get(field, ""),
            document_value,
            extracted,
            processing,
        )
        result.update(
            {
                "field_key": field,
                "profile_value": _display(profile.get(field, "")),
                "document_value": _display(document_value),
                "critical": result["status"] == STATUS_MISMATCH
                and field in CRITICAL_FIELDS,
                "provenance": f"{doc_type}:{field}",
            }
        )
        checks.append(result)
    return checks


def _load_documents(profile_id):
    connection = _safe_connect(_documents_db_path())
    if connection is None:
        return []
    try:
        found = connection.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='documents'"
        ).fetchone()
        if found is None:
            return []
        columns = {
            row[1] for row in connection.execute("PRAGMA table_info(documents)")
        }
        select = ["id", "doc_type"]
        for name in (
            "original_filename",
            "extracted_data",
            "processing_status",
            "file_hash",
            "document_reference",
        ):
            if name in columns:
                select.append(name)
        rows = connection.execute(
            f"""
            SELECT {", ".join(select)}
            FROM documents
            WHERE profile_id = ?
            ORDER BY id
            """,
            (profile_id,),
        ).fetchall()
        documents = []
        for row in rows:
            item = {key: row[key] for key in row.keys()}
            item.setdefault("original_filename", "")
            item.setdefault("extracted_data", "")
            item.setdefault("processing_status", "processed")
            item.setdefault("file_hash", "")
            item.setdefault("document_reference", "")
            documents.append(item)
        latest = {}
        for item in documents:
            key = str(item.get("doc_type") or "").strip().lower()
            previous = latest.get(key)
            if previous is None or int(item.get("id") or 0) > int(previous.get("id") or 0):
                latest[key] = item
        return list(latest.values())
    except (sqlite3.Error, RuntimeError):
        return []
    finally:
        connection.close()


def _fingerprint(profile, documents):
    payload = {
        "profile": {
            field: _display(profile.get(field, ""))
            for field in PROFILE_FIELDS
            if field in COMPARABLE_FIELDS
            or field.endswith("_roll_number")
            or field.endswith("_passing_year")
        },
        "documents": [
            {
                "id": item.get("id"),
                "doc_type": item.get("doc_type"),
                "file_hash": item.get("file_hash"),
                "processing_status": item.get("processing_status"),
                "extracted": _comparable_extracted(item.get("extracted_data")),
            }
            for item in documents
        ],
    }
    encoded = json.dumps(payload, ensure_ascii=False, sort_keys=True, default=str)
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def _comparable_extracted(raw):
    data, broken = _extracted_payload(raw)
    if broken:
        return {"__unreadable": True}
    cleaned = {}
    for key, value in data.items():
        if key == "raw_text":
            continue
        cleaned[key] = value
    return cleaned


def _empty_report(profile_id, owner_user_id=None):
    return {
        "profile_id": profile_id,
        "owner_user_id": owner_user_id,
        "overall": "no_documents",
        "overall_en": "No documents to compare.",
        "overall_hi": "तुलना के लिए दस्तावेज़ नहीं हैं।",
        "matched": 0,
        "conflicts": 0,
        "review": 0,
        "critical_count": 0,
        "document_count": 0,
        "checks": [],
        "critical": [],
        "blocked": False,
    }


def _summarize(profile_id, owner_user_id, documents, checks):
    matched = 0
    conflicts = 0
    review = 0
    critical = []
    for item in checks:
        status = item.get("status")
        if status == STATUS_MATCH:
            matched += 1
        elif status == STATUS_MISMATCH:
            conflicts += 1
            if item.get("critical"):
                critical.append(item)
        elif status in {STATUS_MISSING, STATUS_UNREADABLE}:
            review += 1
    if conflicts and critical:
        overall = "critical_mismatch"
        overall_en = "Critical identity mismatch detected."
        overall_hi = "महत्वपूर्ण पहचान अंतर मिला।"
    elif conflicts:
        overall = "mismatch"
        overall_en = "Profile and document values differ."
        overall_hi = "प्रोफ़ाइल और दस्तावेज़ के मान अलग हैं।"
    elif review:
        overall = "needs_review"
        overall_en = "Some fields need review. Missing or unreadable values are not mismatches."
        overall_hi = "कुछ फ़ील्ड जाँच की ज़रूरत है। खाली या अपठनीय मान अंतर नहीं हैं।"
    elif documents:
        overall = "match"
        overall_en = "Profile and documents match where compared."
        overall_hi = "जहाँ तुलना हुई, प्रोफ़ाइल और दस्तावेज़ मेल खाते हैं।"
    else:
        overall = "no_documents"
        overall_en = "No documents to compare."
        overall_hi = "तुलना के लिए दस्तावेज़ नहीं हैं।"
    return {
        "profile_id": profile_id,
        "owner_user_id": owner_user_id,
        "overall": overall,
        "overall_en": overall_en,
        "overall_hi": overall_hi,
        "matched": matched,
        "conflicts": conflicts,
        "review": review,
        "critical_count": len(critical),
        "document_count": len(documents),
        "checks": checks,
        "critical": critical,
        "blocked": bool(critical),
    }


def _persist(report, fingerprint):
    init_verification_db()
    connection = _safe_connect(_db_path())
    if connection is None:
        return
    profile_id = report["profile_id"]
    owner = report.get("owner_user_id")
    now = _now()
    try:
        connection.execute(
            """
            INSERT INTO profile_document_verification
            (profile_id, owner_user_id, fingerprint, summary, critical, updated_at)
            VALUES (?, ?, ?, ?, ?, ?)
            ON CONFLICT(profile_id) DO UPDATE SET
                owner_user_id = excluded.owner_user_id,
                fingerprint = excluded.fingerprint,
                summary = excluded.summary,
                critical = excluded.critical,
                updated_at = excluded.updated_at
            """,
            (
                profile_id,
                owner,
                fingerprint,
                json.dumps(
                    {
                        "overall": report["overall"],
                        "overall_en": report["overall_en"],
                        "overall_hi": report["overall_hi"],
                        "matched": report["matched"],
                        "conflicts": report["conflicts"],
                        "review": report["review"],
                        "critical_count": report["critical_count"],
                        "document_count": report["document_count"],
                        "blocked": report["blocked"],
                    },
                    ensure_ascii=False,
                ),
                1 if report["blocked"] else 0,
                now,
            ),
        )
        from app.document_encryption import DocumentStorageError, protect_text

        sealed_checks = []
        for item in report["checks"]:
            sealed_checks.append(
                (
                    profile_id,
                    owner,
                    item.get("document_id") or 0,
                    item.get("document_type") or "",
                    item.get("document_name") or "",
                    item.get("field_key") or "",
                    item.get("status") or "",
                    protect_text(item.get("profile_value") or ""),
                    protect_text(item.get("document_value") or ""),
                    item.get("reason_en") or "",
                    item.get("reason_hi") or "",
                    1 if item.get("critical") else 0,
                    item.get("provenance") or "",
                    now,
                )
            )
        connection.execute(
            "DELETE FROM profile_document_field_checks WHERE profile_id = ?",
            (profile_id,),
        )
        for sealed in sealed_checks:
            connection.execute(
                """
                INSERT INTO profile_document_field_checks (
                    profile_id, owner_user_id, document_id, document_type,
                    document_name, field_key, status, profile_value,
                    document_value, reason_en, reason_hi, critical,
                    provenance, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                sealed,
            )
        connection.commit()
    except (sqlite3.Error, DocumentStorageError):
        connection.rollback()
    finally:
        connection.close()


def _cached(profile_id, fingerprint):
    connection = _safe_connect(_db_path())
    if connection is None:
        return None
    try:
        found = connection.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='profile_document_verification'"
        ).fetchone()
        if found is None:
            return None
        row = connection.execute(
            """
            SELECT summary, critical
            FROM profile_document_verification
            WHERE profile_id = ? AND fingerprint = ?
            """,
            (profile_id, fingerprint),
        ).fetchone()
        if row is None:
            return None
        checks = connection.execute(
            """
            SELECT document_id, document_type, document_name, field_key, status,
                   profile_value, document_value, reason_en, reason_hi, critical,
                   provenance
            FROM profile_document_field_checks
            WHERE profile_id = ?
            ORDER BY id
            """,
            (profile_id,),
        ).fetchall()
        try:
            summary = json.loads(row["summary"] or "{}")
        except json.JSONDecodeError:
            return None
        from app.document_encryption import reveal_sensitive

        items = []
        for check in checks:
            item = {key: check[key] for key in check.keys()}
            item["profile_value"] = reveal_sensitive(
                item.get("profile_value") or "", allow_legacy=True
            )
            item["document_value"] = reveal_sensitive(
                item.get("document_value") or "", allow_legacy=True
            )
            item["critical"] = bool(item.get("critical"))
            english, hindi = _field_labels(item.get("field_key") or "")
            item["field_en"] = english
            item["field_hi"] = hindi
            status_en, status_hi = _status_labels(item.get("status"))
            item["status_en"] = status_en
            item["status_hi"] = status_hi
            item["action_en"] = (
                "Edit the Profile or replace the document. FormBharat will not choose a value for you."
                if item.get("status") == STATUS_MISMATCH
                else "Review the document if needed."
            )
            item["action_hi"] = (
                "प्रोफ़ाइल संपादित करें या दस्तावेज़ बदलें। FormBharat स्वयं कोई मान नहीं चुनेगा।"
                if item.get("status") == STATUS_MISMATCH
                else "आवश्यक हो तो दस्तावेज़ जाँचें।"
            )
            item["document_label"] = _doc_label(item.get("document_type"))
            items.append(item)
        report = {
            "profile_id": profile_id,
            "overall": summary.get("overall") or "needs_review",
            "overall_en": summary.get("overall_en") or "",
            "overall_hi": summary.get("overall_hi") or "",
            "matched": int(summary.get("matched") or 0),
            "conflicts": int(summary.get("conflicts") or 0),
            "review": int(summary.get("review") or 0),
            "critical_count": int(summary.get("critical_count") or 0),
            "document_count": int(summary.get("document_count") or 0),
            "checks": items,
            "critical": [item for item in items if item.get("critical")],
            "blocked": bool(row["critical"] or summary.get("blocked")),
        }
        return report
    except (sqlite3.Error, RuntimeError):
        return None
    finally:
        connection.close()


def _current_owner(profile_id):
    try:
        from app.ownership import profile_owner

        return profile_owner(profile_id)
    except Exception:
        return None


def verify_profile_documents_now(profile_id, *, persist=True, force=False):
    """Compare the owned Profile with documents stored for that same slot."""
    _validate_profile_id(profile_id)
    profile = get_profile(profile_id)
    owner = _current_owner(profile_id)
    documents = _load_documents(profile_id)
    fingerprint = _fingerprint(profile, documents)
    if not force:
        cached = _cached(profile_id, fingerprint)
        if cached is not None:
            cached["owner_user_id"] = owner
            return cached
    checks = []
    for document in documents:
        for item in compare_document(profile, document):
            item["document_id"] = document.get("id")
            item["document_type"] = str(document.get("doc_type") or "")
            item["document_name"] = str(
                document.get("original_filename")
                or document.get("document_reference")
                or _doc_label(document.get("doc_type"))
            )
            item["document_label"] = _doc_label(document.get("doc_type"))
            english, hindi = _field_labels(item.get("field_key") or "")
            item["field_en"] = english
            item["field_hi"] = hindi
            status_en, status_hi = _status_labels(item.get("status"))
            item["status_en"] = status_en
            item["status_hi"] = status_hi
            checks.append(item)
    if not documents:
        report = _empty_report(profile_id, owner)
    else:
        report = _summarize(profile_id, owner, documents, checks)
    if persist:
        _persist(report, fingerprint)
    return report


def reverify_profile_documents(profile_id):
    """Invalidate stale results by recomputing after source data changes."""
    try:
        return verify_profile_documents_now(profile_id, persist=True, force=True)
    except Exception:
        return None


def filling_gate(profile_id):
    """Return the verification report when assisted filling must stop."""
    if isinstance(profile_id, bool) or not isinstance(profile_id, int):
        return None
    try:
        _validate_profile_id(profile_id)
    except ValueError:
        return None
    try:
        report = verify_profile_documents_now(profile_id, persist=True, force=False)
    except Exception:
        return None
    if report and report.get("blocked"):
        return report
    return None


def latest_report(profile_id):
    try:
        return verify_profile_documents_now(profile_id, persist=True, force=False)
    except Exception:
        return _empty_report(profile_id)
