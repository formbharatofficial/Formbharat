"""Consent gate for a future attachment. It does not copy or upload a file."""

from app.form_attachments import attachment_permission


def _photo(**extra):
    document = {
        "id": 4,
        "profile_id": 1,
        "doc_type": "photo",
        "verified": True,
        "filename": "face.jpg",
    }
    document.update(extra)
    return document


def _field():
    return {"id": "photo", "name": "photo", "type": "file", "label": "Photograph"}


def test_verified_owned_document_needs_explicit_consent():
    allowed = attachment_permission(_field(), _photo(), 1, consent=True)
    refused = attachment_permission(_field(), _photo(), 1, consent=False)

    assert allowed["allowed"] is True
    assert allowed["doc_type"] == "photo"
    assert refused == {"allowed": False, "reason": "consent_required"}


def test_unverified_or_other_profile_documents_are_refused():
    unverified = attachment_permission(_field(), _photo(verified=False), 1, consent=True)
    other = attachment_permission(_field(), _photo(profile_id=2), 1, consent=True)
    wrong_type = attachment_permission(_field(), _photo(doc_type="pan"), 1, consent=True)

    assert unverified["reason"] == "unverified"
    assert other["reason"] == "wrong_owner"
    assert wrong_type["reason"] == "type_mismatch"


def test_signature_document_attaches_only_to_a_signature_field():
    signature = {
        "id": 8,
        "profile_id": 1,
        "doc_type": "signature",
        "verified": True,
        "filename": "sign.png",
    }
    field = {"id": "signature", "name": "signature", "type": "file", "label": "Signature"}

    allowed = attachment_permission(field, signature, 1, consent=True)
    photo_field = attachment_permission(_field(), signature, 1, consent=True)
    no_consent = attachment_permission(field, signature, 1, consent=False)

    assert allowed == {"allowed": True, "reason": "verified_owned_and_consented", "doc_type": "signature"}
    assert photo_field["reason"] == "type_mismatch"
    assert no_consent["reason"] == "consent_required"


def test_protected_file_labels_are_never_attachable():
    decision = attachment_permission(
        {"id": "otp", "name": "otp", "type": "file", "label": "OTP upload"},
        _photo(doc_type="identity"),
        1,
        consent=True,
    )

    assert decision == {"allowed": False, "reason": "protected"}
