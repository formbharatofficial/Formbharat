"""Choose a saved document for an ordinary file field.

Password, OTP, CAPTCHA, payment, capture/crop controls, and final submit
stay with the user. The original stored file is not changed.
"""

import hashlib
import json
import os
import re
import sqlite3
from pathlib import Path

from app.document_fit import fit_image_copy


_WORDS = re.compile(r"[^a-z0-9]+")
_DOC_WORDS = {
    "photo": {"photo", "photograph"},
    "signature": {"signature", "sign"},
    "aadhaar": {"aadhaar", "aadhar"},
    "pan": {"pan"},
    "10th": {"10th", "tenth", "matric"},
    "12th": {"12th", "twelfth"},
    "graduation": {"graduation", "degree"},
    "identity": {"identity"},
    "domicile": {"domicile"},
    "income": {"income"},
    "category": {"category", "caste"},
}
_BLOCKED = {"otp", "captcha", "password", "payment", "fee", "fees", "payable", "upi", "cvv"}


def _tokens(*parts):
    tokens = []
    for part in parts:
        tokens.extend(token for token in _WORDS.split(str(part or "").lower()) if token)
    return tokens


def _blocked_text(*parts):
    tokens = set(_tokens(*parts))
    compact = "".join(_tokens(*parts))
    if tokens & _BLOCKED:
        return True
    return "cardnumber" in compact or "debitcard" in compact or "creditcard" in compact


def _accepts(accept, kind):
    text = str(accept or "").strip().lower()
    if not text:
        return True
    tokens = [part.strip() for part in text.split(",") if part.strip()]
    if kind == "jpeg":
        return any(
            token in {".jpg", ".jpeg", "image/jpg", "image/jpeg", "image/*"}
            for token in tokens
        )
    if kind == "pdf":
        return any("pdf" in token for token in tokens)
    return False


def _limit_for(field, default):
    raw = field.get("max_bytes")
    if isinstance(raw, int) and not isinstance(raw, bool) and raw > 0:
        return raw
    return default


def _attachable(document):
    """A file may be offered when it is user-reviewed or already marked verified.

    User review is not government or official verification. documents.verified
    stays a separate flag and is not set by a review confirmation.
    """
    if not isinstance(document, dict):
        return False
    return document.get("verified") is True or document.get("user_reviewed") is True


def _doc_type_for_field(field):
    tokens = set(_tokens(
        field.get("label"),
        field.get("name"),
        field.get("id"),
        field.get("placeholder"),
    ))
    for doc_type, words in _DOC_WORDS.items():
        if tokens & words:
            return doc_type
    return None


def review_file_field(field, documents, profile_id):
    """Decide whether one live file field has a single verified file to offer.

    This does not copy a file or record consent.
    """
    if not isinstance(field, dict) or str(field.get("type") or "").lower() != "file":
        return {"status": "ignored"}
    if _blocked_text(
        field.get("label"), field.get("name"), field.get("id"), field.get("placeholder"),
    ) or str(field.get("capture") or "").strip():
        return {"status": "protected"}
    types = _matching_doc_types(field)
    if len(types) != 1:
        return {"status": "ambiguous" if types else "missing"}
    doc_type = types[0]
    same_type = [
        doc for doc in documents or []
        if str(doc.get("doc_type") or "").strip().lower() == doc_type
    ]
    owned = [doc for doc in same_type if doc.get("profile_id") == profile_id]
    verified = [doc for doc in owned if _attachable(doc)]
    if len(verified) == 1:
        chosen = verified[0]
        return {
            "status": "offer",
            "doc_type": doc_type,
            "document_id": chosen.get("id"),
            "user_reviewed": chosen.get("user_reviewed") is True,
            "document_verified": chosen.get("verified") is True,
        }
    if len(verified) > 1:
        return {"status": "ambiguous", "doc_type": doc_type}
    if owned:
        return {"status": "unverified", "doc_type": doc_type}
    if same_type:
        return {"status": "wrong_owner", "doc_type": doc_type}
    return {"status": "missing", "doc_type": doc_type}


def attachment_question(field, decision):
    """A user question for a file field. An offer is not consent."""
    status = str((decision or {}).get("status") or "")
    if status in {"ignored", "protected"}:
        return None
    label = str((field or {}).get("label") or "this file")
    if status == "offer" and (decision or {}).get("user_reviewed") and not (decision or {}).get("document_verified"):
        text = (
            f'Allow your reviewed document {(decision or {}).get("document_id")} '
            f'to be attached to "{label}" for this profile and page only? '
            "This review is not government or official verification."
        )
    elif status == "offer":
        text = (
            f'Allow verified document {(decision or {}).get("document_id")} '
            f'to be attached to "{label}" for this profile and page only?'
        )
    elif status == "ambiguous":
        text = f'The file field "{label}" is ambiguous. Which document should be used?'
    elif status == "unverified":
        text = f'The file for "{label}" is not verified. Nothing was attached.'
    elif status == "wrong_owner":
        text = f'The file for "{label}" belongs to another profile. Nothing was attached.'
    else:
        text = f'No verified document is available for "{label}". Nothing was attached.'
    return {
        "field_key": str((field or {}).get("id") or (field or {}).get("name") or label),
        "kind": "attachment",
        "profile_key": "",
        "en": text,
        "hi": text,
        "ask": True,
    }


def saved_documents(profile_id):
    """Read one profile slot's saved files. Missing vault data returns nothing."""
    from app import document_vault
    from app.document_encryption import DocumentStorageError, read_bytes

    if not os.path.exists(document_vault.DB_PATH):
        return []
    document_vault.refresh_document_reviews()
    connection = sqlite3.connect(document_vault.DB_PATH)
    try:
        try:
            try:
                rows = connection.execute(
                    """
                    SELECT id, profile_id, doc_type, original_filename, storage_path,
                           verified, user_reviewed, file_hash
                    FROM documents
                    WHERE profile_id = ?
                    ORDER BY id
                    """,
                    (profile_id,),
                ).fetchall()
                reviewed_column = True
            except sqlite3.OperationalError:
                rows = connection.execute(
                    """
                    SELECT id, profile_id, doc_type, original_filename, storage_path, verified
                    FROM documents
                    WHERE profile_id = ?
                    ORDER BY id
                    """,
                    (profile_id,),
                ).fetchall()
                reviewed_column = False
        except sqlite3.OperationalError:
            return []
    finally:
        connection.close()

    items = []
    for row in rows:
        document_id, owner_id, doc_type, filename, storage_path, verified = row[:6]
        user_reviewed = row[6] if reviewed_column else 0
        file_hash = row[7] if len(row) > 7 else ""
        stored = document_vault._path_inside_storage(storage_path)
        if stored is None:
            continue
        try:
            data = read_bytes(stored)
        except (DocumentStorageError, OSError):
            continue
        reviewed = user_reviewed == 1
        if reviewed and hashlib.sha256(data).hexdigest() != str(file_hash or ""):
            reviewed = False
        items.append({
            "id": document_id,
            "profile_id": owner_id,
            "doc_type": str(doc_type or "").strip().lower(),
            "filename": filename,
            "data": data,
            "file_hash": str(file_hash or ""),
            "verified": verified == 1,
            "user_reviewed": reviewed,
        })
    return items


def document_facts(profile_id):
    """Names and dates already extracted for one profile. File bytes stay local."""
    from app import document_vault
    from app.document_encryption import reveal_text

    if isinstance(profile_id, bool) or not isinstance(profile_id, int):
        return []
    if not os.path.exists(document_vault.DB_PATH):
        return []
    try:
        connection = sqlite3.connect(document_vault.DB_PATH)
        connection.row_factory = sqlite3.Row
        try:
            rows = connection.execute(
                """
                SELECT extracted_data
                FROM documents
                WHERE profile_id = ?
                ORDER BY id
                """,
                (profile_id,),
            ).fetchall()
        finally:
            connection.close()
    except sqlite3.Error:
        return []
    facts = []
    for row in rows:
        raw = reveal_text(row["extracted_data"] or "")
        try:
            data = json.loads(raw) if str(raw or "").strip() else None
        except json.JSONDecodeError:
            data = None
        if isinstance(data, dict):
            facts.append({"extracted_data": data})
    return facts


def _matching_doc_types(field):
    tokens = set(_tokens(
        field.get("label"), field.get("name"), field.get("id"), field.get("placeholder"),
    ))
    return [doc_type for doc_type, words in _DOC_WORDS.items() if tokens & words]


def plan_attachments(fields, documents, destination_dir, max_bytes=300 * 1024, *, profile_id=None, page_url="", consents=None):
    """Prepare copies only for a verified, owned, consented vault file."""
    if not isinstance(fields, list):
        raise ValueError("fields must be a list")
    if not isinstance(documents, list):
        raise ValueError("documents must be a list")
    directory = Path(destination_dir)
    directory.mkdir(parents=True, exist_ok=True)
    planned = []
    for field in fields:
        if not isinstance(field, dict):
            continue
        if str(field.get("type") or "").lower() != "file":
            continue
        label_parts = (
            field.get("label"),
            field.get("name"),
            field.get("id"),
            field.get("placeholder"),
        )
        item = {
            "field": field.get("name") or field.get("id"),
            "id": field.get("id") or "",
            "name": field.get("name") or "",
            "doc_type": None,
            "filename": "",
            "status": "missing",
            "reason": "no saved document matches this file field",
            "bytes": 0,
        }
        if _blocked_text(*label_parts) or str(field.get("capture") or "").strip():
            item["status"] = "needs_user"
            item["reason"] = "site asks the user to choose this file"
            planned.append(item)
            continue
        types = _matching_doc_types(field)
        if len(types) != 1:
            item["status"] = "needs_user"
            item["reason"] = "the upload field is ambiguous" if types else item["reason"]
            planned.append(item)
            continue
        doc_type = types[0]
        item["doc_type"] = doc_type
        matches = [doc for doc in documents if doc.get("doc_type") == doc_type]
        chosen = None
        decision = {"reason": "consent_required"}
        for doc in matches:
            decision = attachment_permission(
                field,
                doc,
                profile_id,
                consent=_consent_record(consents, page_url, field, doc.get("id"), profile_id),
            )
            if decision.get("allowed"):
                chosen = doc
                break
        if chosen is None:
            item["status"] = "needs_user"
            item["reason"] = decision.get("reason") or "consent_required"
            planned.append(item)
            continue
        data = chosen.get("data") or b""
        if chosen.get("user_reviewed") is True and chosen.get("file_hash"):
            expected_hash = str(chosen.get("file_hash"))
            if hashlib.sha256(data).hexdigest() != expected_hash:
                item["status"] = "needs_user"
                item["reason"] = "the stored file no longer matches the reviewed document"
                planned.append(item)
                continue
        item["filename"] = chosen.get("filename") or ""
        suffix = Path(str(chosen.get("filename") or "")).suffix.lower()
        target = directory / f"{len(planned)}-{doc_type}"
        limit = _limit_for(field, max_bytes)
        if data[:8].startswith(b"\x89PNG\r\n\x1a\n") or data[:3] == b"\xff\xd8\xff" or suffix in {".png", ".jpg", ".jpeg"}:
            if not _accepts(field.get("accept"), "jpeg"):
                item["status"] = "needs_user"
                item["reason"] = "this field does not accept the prepared file type"
                planned.append(item)
                continue
            output = target.with_suffix(".jpg")
            try:
                item["bytes"] = fit_image_copy(data, output, max_bytes=limit)
            except (OSError, ValueError):
                item["status"] = "needs_user"
                item["reason"] = "saved image could not be resized"
                planned.append(item)
                continue
            if item["bytes"] > limit:
                output.unlink(missing_ok=True)
                item["status"] = "needs_user"
                item["reason"] = "saved image is larger than this field allows"
                planned.append(item)
                continue
            _approve_copy(item, output, directory, page_url, chosen, profile_id, "resized copy is ready")
            planned.append(item)
            continue
        if data.startswith(b"%PDF") or suffix == ".pdf":
            if not _accepts(field.get("accept"), "pdf"):
                item["status"] = "needs_user"
                item["reason"] = "this field does not accept the prepared file type"
                planned.append(item)
                continue
            if len(data) > limit:
                item["status"] = "needs_user"
                item["reason"] = "saved PDF is larger than the upload limit"
                planned.append(item)
                continue
            output = target.with_suffix(".pdf")
            output.write_bytes(data)
            item["bytes"] = len(data)
            _approve_copy(item, output, directory, page_url, chosen, profile_id, "saved PDF copy is ready")
            planned.append(item)
            continue
        item["status"] = "needs_user"
        item["reason"] = "saved file is not a PDF or image the form can take"
        planned.append(item)
    return planned


def _consent_record(consents, page_url, field, document_id, profile_id):
    from app.form_workflow import WorkflowSession

    key = WorkflowSession.field_key(WorkflowSession(), page_url, field)
    record = consents.get(key) if isinstance(consents, dict) else None
    return bool(
        isinstance(record, dict)
        and record.get("url") == str(page_url or "")
        and record.get("document_id") == document_id
        and record.get("profile_id") == profile_id
    )


def _approve_copy(item, output, directory, page_url, chosen, profile_id, reason):
    item["status"] = "ready"
    item["reason"] = reason
    item["path"] = str(output)
    item["filename"] = output.name
    item["permission"] = "verified_owned_and_consented"
    item["page_url"] = page_url
    item["prepared_dir"] = str(directory)
    item["document_id"] = chosen.get("id")
    item["profile_id"] = profile_id


def attachment_permission(field, document, profile_id, consent=False):
    """Decide whether one vault file may be attached later.

    This does not read the vault or place a file on a page.
    plan_attachments calls it before copying. Consent must be true for
    the same page, field, document, and profile.
    """
    if consent is not True:
        return {"allowed": False, "reason": "consent_required"}
    if not isinstance(field, dict) or not isinstance(document, dict):
        return {"allowed": False, "reason": "missing_document"}
    if _blocked_text(
        field.get("label"), field.get("name"), field.get("id"), field.get("placeholder"),
    ) or str(field.get("capture") or "").strip():
        return {"allowed": False, "reason": "protected"}
    if not _attachable(document):
        return {"allowed": False, "reason": "unverified"}
    if document.get("profile_id") != profile_id:
        return {"allowed": False, "reason": "wrong_owner"}
    expected = _doc_type_for_field(field)
    actual = str(document.get("doc_type") or "").strip().lower()
    if not expected or actual != expected:
        return {"allowed": False, "reason": "type_mismatch"}
    return {"allowed": True, "reason": "verified_owned_and_consented", "doc_type": expected}


def public_attachments(attachments):
    """Return attachment results without local file paths."""
    visible = []
    for item in attachments:
        if not isinstance(item, dict):
            continue
        visible.append({
            "field": item.get("field"),
            "doc_type": item.get("doc_type"),
            "filename": item.get("filename") or "",
            "status": item.get("status"),
            "reason": item.get("reason") or "",
            "bytes": item.get("bytes") or 0,
        })
    return visible
