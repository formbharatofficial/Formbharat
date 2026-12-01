"""Versioned document and sensitive-text encryption.

Files use the FBDOC1 envelope. Text fields (OCR, profile values, verified
profile JSON, field-check comparison values) use the FBTEXT1: prefix and the
same FORMBHARAT_DOCUMENT_KEY material (32 bytes as 64 hex or url-safe base64).

Old files without FBDOC1 stay readable and are not rewritten in place.
Legacy plaintext database text is sealed by sensitive_data_migration when a
valid key is present. A missing or lost key cannot be recovered. A new key
does not decrypt values written with a previous key, and those values are
not re-encrypted automatically.

When FORMBHARAT_REQUIRE_DOCUMENT_ENCRYPTION is set, missing/invalid keys
reject new writes — plaintext is never saved as a fallback. OCR uses a
temporary plaintext file outside document storage and deletes it afterwards.
Downloads are decrypted in memory. Nothing here prints keys or raw PII.
"""

import base64
import binascii
import os
import stat
import tempfile
from pathlib import Path

from cryptography.hazmat.primitives.ciphers.aead import AESGCM


MAGIC = b"FBDOC1"
TEXT_PREFIX = "FBTEXT1:"
_FILE_AAD = b"formbharat-document-v1"
_TEXT_AAD = b"formbharat-text-v1"
_INVALID = object()


class DocumentStorageError(Exception):
    """A safe storage error. The message never includes key material."""


def encryption_required():
    value = os.environ.get("FORMBHARAT_REQUIRE_DOCUMENT_ENCRYPTION", "")
    return value.strip().lower() in {"1", "true", "yes", "on"}


def _key_material():
    raw = os.environ.get("FORMBHARAT_DOCUMENT_KEY", "").strip()
    if not raw:
        return None
    try:
        if len(raw) == 64 and all(char in "0123456789abcdefABCDEF" for char in raw):
            key = bytes.fromhex(raw)
        else:
            padded = raw + ("=" * (-len(raw) % 4))
            key = base64.urlsafe_b64decode(padded.encode("ascii"))
        if len(key) != 32:
            return _INVALID
        return key
    except (binascii.Error, UnicodeError, ValueError):
        return _INVALID


def encryption_status():
    key = _key_material()
    required = encryption_required()
    if key is _INVALID:
        new_uploads = "rejected"
        reason = "The document key is not valid. New uploads are not saved."
        enabled = False
    elif key is None and required:
        new_uploads = "rejected"
        reason = (
            "Document encryption is required and the key is not available. "
            "New uploads are not saved."
        )
        enabled = False
    elif key is None:
        new_uploads = "plaintext"
        reason = (
            "No document key is configured. New uploads stay plaintext "
            "unless encryption is required. Existing files are not rewritten."
        )
        enabled = False
    else:
        new_uploads = "encrypted"
        reason = (
            "New document uploads and sensitive text fields are encrypted. "
            "Existing files without the FBDOC1 header stay readable and are "
            "not rewritten. Legacy plaintext database text is migrated to "
            "FBTEXT1 when a valid key is present. A lost key cannot be "
            "recovered, and changing the key does not decrypt older values."
        )
        enabled = True
    return {
        "enabled": enabled,
        "required": required,
        "existing_files": "unchanged",
        "new_uploads": new_uploads,
        "sensitive_text": new_uploads,
        "reason": reason,
    }


def _reject_if_unusable(key):
    if key is _INVALID:
        raise DocumentStorageError(
            "Document encryption key is not valid. The upload was not saved."
        )
    if key is None and encryption_required():
        raise DocumentStorageError(
            "Document encryption key is not available. The upload was not saved."
        )


def _encrypt(payload, key, aad):
    nonce = os.urandom(12)
    ciphertext = AESGCM(key).encrypt(nonce, payload, aad)
    return nonce + ciphertext


def _decrypt(payload, key, aad):
    if len(payload) < 13:
        raise DocumentStorageError("Stored file could not be read.")
    nonce, ciphertext = payload[:12], payload[12:]
    try:
        return AESGCM(key).decrypt(nonce, ciphertext, aad)
    except Exception as error:
        raise DocumentStorageError("Stored file could not be read.") from error


def store_bytes(data):
    """Return bytes to write. Legacy files are never passed through here."""
    if not isinstance(data, (bytes, bytearray)):
        raise DocumentStorageError("The upload was not saved.")
    key = _key_material()
    _reject_if_unusable(key)
    if key is None:
        return bytes(data)
    return MAGIC + _encrypt(bytes(data), key, _FILE_AAD)


def read_bytes(path):
    """Read one stored file without changing it."""
    blob = Path(path).read_bytes()
    if not blob.startswith(MAGIC):
        return blob
    key = _key_material()
    if key is None or key is _INVALID:
        raise DocumentStorageError("Stored file could not be read.")
    return _decrypt(blob[len(MAGIC):], key, _FILE_AAD)


def key_backup_procedure():
    """Operational steps. This text never contains key material."""
    return (
        "Keep the document key in an offline backup outside the database "
        "and the repository. Restoring that same key makes FBDOC1 files "
        "readable again. If the backup is gone, the files stay encrypted "
        "and cannot be recovered. Do not create a replacement key, do not "
        "store a key in the database, and do not rewrite the files."
    )


def recovery_state(path, *, permanent=False):
    """Classify one file without rewriting it or inventing a key.

    permanent=True is an operator statement that the offline backup is
    gone. It does not decrypt the file.
    """
    blob = Path(path).read_bytes()
    if not blob.startswith(MAGIC):
        return {
            "state": "not_encrypted",
            "recoverable": True,
            "plaintext_fallback": False,
        }
    key = _key_material()
    if key is None or key is _INVALID:
        return {
            "state": "key_permanently_lost" if permanent else "key_temporarily_unavailable",
            "recoverable": False,
            "plaintext_fallback": False,
        }
    try:
        _decrypt(blob[len(MAGIC):], key, _FILE_AAD)
    except DocumentStorageError:
        return {
            "state": "authentication_failed",
            "recoverable": False,
            "plaintext_fallback": False,
        }
    return {
        "state": "readable",
        "recoverable": True,
        "plaintext_fallback": False,
    }


def is_protected_text(stored):
    """True when a value already uses the FBTEXT1 envelope."""
    return isinstance(stored, str) and stored.startswith(TEXT_PREFIX)


def protect_text(text):
    """Protect sensitive text (OCR, profile fields, comparison values).

    Empty input stays empty. With a valid key the result is FBTEXT1 ciphertext.
    Plaintext mode (no key, encryption not required) returns the same text.
    A required-but-missing/invalid key raises DocumentStorageError — plaintext
    is never written in that case.
    """
    value = "" if text is None else str(text)
    if value == "":
        return ""
    if is_protected_text(value):
        return value
    key = _key_material()
    _reject_if_unusable(key)
    if key is None:
        return value
    token = base64.urlsafe_b64encode(
        _encrypt(value.encode("utf-8"), key, _TEXT_AAD)
    ).decode("ascii")
    return TEXT_PREFIX + token


def reveal_text(stored):
    """Reveal FBTEXT1 text. Required encryption does not return legacy plaintext.

    A missing or invalid key returns empty text. Plaintext is not decrypted
    and is not treated as ciphertext. Use reveal_sensitive(..., allow_legacy=True)
    while a migration is still catching up old rows.
    """
    return reveal_sensitive(stored, allow_legacy=not encryption_required())


def reveal_sensitive(stored, *, allow_legacy=False):
    """Reveal protected text. Optionally keep reading unmigrated plaintext."""
    if stored is None:
        return ""
    value = str(stored)
    if not is_protected_text(value):
        if allow_legacy:
            return value
        if encryption_required():
            return ""
        return value
    key = _key_material()
    if key is None or key is _INVALID:
        return ""
    try:
        payload = base64.urlsafe_b64decode(value[len(TEXT_PREFIX):].encode("ascii"))
        return _decrypt(payload, key, _TEXT_AAD).decode("utf-8")
    except (binascii.Error, UnicodeError, DocumentStorageError):
        return ""


def seal_legacy_text(stored):
    """Encrypt one legacy plaintext cell. Already-protected values are unchanged.

    Returns (stored_value, changed). Raises DocumentStorageError when a key is
    required but missing/invalid — the caller must not write plaintext.
    """
    if stored is None:
        return "", False
    value = str(stored)
    if value == "" or is_protected_text(value):
        return value, False
    return protect_text(value), True


def read_for_ocr(path, reader):
    """Give OCR a plaintext path, then delete any temporary file."""
    blob = Path(path).read_bytes()
    if not blob.startswith(MAGIC):
        return reader(path)
    plaintext = read_bytes(path)
    from app.document_ocr import readable_suffix

    descriptor, temporary = tempfile.mkstemp(
        prefix="fb-ocr-",
        suffix=readable_suffix(path) or ".bin",
    )
    try:
        os.write(descriptor, plaintext)
        os.close(descriptor)
        descriptor = None
        try:
            os.chmod(temporary, stat.S_IRUSR | stat.S_IWUSR)
        except OSError:
            pass
        return reader(temporary)
    finally:
        if descriptor is not None:
            os.close(descriptor)
        try:
            os.remove(temporary)
        except OSError:
            pass
