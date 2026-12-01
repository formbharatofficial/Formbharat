"""Encrypt profile field values at rest using document_encryption helpers.

Uses FORMBHARAT_DOCUMENT_KEY (same 32-byte material as documents). Values are
stored as FBTEXT1 ciphertext. Empty strings stay empty. Country may remain a
short plaintext default when it is only "in".
"""

from app.document_encryption import (
    DocumentStorageError,
    encryption_required,
    is_protected_text,
    protect_text,
    reveal_sensitive,
)
from app.profile import PROFILE_DEFAULTS, PROFILE_FIELDS

# Leave the default country token readable for empty-slot heuristics.
_PLAIN_FIELDS = frozenset({"country"})


def _allow_legacy_reads():
    # Until rows are migrated, still open old plaintext. New writes are sealed.
    return True


def seal_profile_value(field, value):
    """Return the DB form of one profile field."""
    text = "" if value is None else str(value).strip()
    if text == "":
        return ""
    if field in _PLAIN_FIELDS and text in {"", "in"}:
        return text
    return protect_text(text)


def reveal_profile_value(field, stored):
    """Return the application form of one stored profile field."""
    text = "" if stored is None else str(stored)
    if text == "":
        return ""
    if field in _PLAIN_FIELDS and text in {"", "in"}:
        return text
    if field in _PLAIN_FIELDS and not is_protected_text(text):
        return text
    return reveal_sensitive(text, allow_legacy=_allow_legacy_reads())


def seal_profile_mapping(values):
    """Seal every known profile field in a mapping."""
    if not isinstance(values, dict):
        raise ValueError("profile data must be a dictionary")
    sealed = {}
    for field in PROFILE_FIELDS:
        if field in values:
            sealed[field] = seal_profile_value(field, values.get(field))
        else:
            sealed[field] = seal_profile_value(field, PROFILE_DEFAULTS.get(field, ""))
    return sealed


def reveal_profile_mapping(row):
    """Reveal every known profile field from a DB row or mapping."""
    if row is None:
        return dict(PROFILE_DEFAULTS)
    revealed = dict(PROFILE_DEFAULTS)
    for field in PROFILE_FIELDS:
        try:
            stored = row[field]
        except (KeyError, IndexError, TypeError):
            stored = PROFILE_DEFAULTS.get(field, "")
        revealed[field] = reveal_profile_value(field, stored)
    return revealed


def seal_verified_payload(json_text):
    """Protect verified_profile.data JSON as one FBTEXT1 blob when possible."""
    text = "" if json_text is None else str(json_text)
    if text == "":
        return "{}"
    return protect_text(text)


def reveal_verified_payload(stored):
    """Reveal verified_profile.data back to JSON text."""
    text = "" if stored is None else str(stored)
    if text == "":
        return "{}"
    if not is_protected_text(text):
        return text if _allow_legacy_reads() or not encryption_required() else "{}"
    revealed = reveal_sensitive(text, allow_legacy=False)
    return revealed or "{}"


def require_encryption_for_write():
    """Raise when profile writes must not fall back to plaintext."""
    from app.document_encryption import encryption_status

    if not encryption_required():
        return
    status = encryption_status()
    if status.get("enabled"):
        return
    raise DocumentStorageError(
        "Document encryption key is not available. The profile was not saved."
    )
