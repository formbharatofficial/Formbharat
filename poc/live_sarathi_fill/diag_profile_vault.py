"""Shape-only profile/vault diagnostic — no PII values printed."""

from __future__ import annotations

import json
from pathlib import Path

from app.form_attachments import document_facts, saved_documents
from app.fill_profile import with_saved_identity
from app.profile_document_verification import filling_gate
from app.profile_ui import get_profile
from app.verified_profile import PROFILE_FIELDS, get_verified_profile


def _shape(data):
    if not isinstance(data, dict):
        return {"type": type(data).__name__, "present": data is not None}
    out = {}
    for key, value in data.items():
        if value is None or value == "":
            out[key] = "empty"
        elif isinstance(value, str):
            out[key] = {"present": True, "len": len(value)}
        elif isinstance(value, (int, float, bool)):
            out[key] = {"present": True, "type": type(value).__name__}
        elif isinstance(value, dict):
            out[key] = {"dict_keys": sorted(map(str, value.keys()))[:40], "n": len(value)}
        elif isinstance(value, list):
            out[key] = {"list_n": len(value)}
        else:
            out[key] = type(value).__name__
    return out


def main():
    profile_id = 1
    stored = get_verified_profile(profile_id)
    raw = get_profile(profile_id)
    gate = filling_gate(profile_id)
    docs = saved_documents(profile_id)
    facts = document_facts(profile_id)
    fill_from = with_saved_identity(stored, profile_id) if stored is not None else None

    keys = sorted((fill_from or {}).keys())
    identity_keys = [
        key
        for key in keys
        if any(
            token in key.casefold()
            for token in ("father", "mother", "name", "applicant", "guardian", "spouse")
        )
    ]

    report = {
        "profile_id": profile_id,
        "expected_profile_fields": list(PROFILE_FIELDS)[:50] if PROFILE_FIELDS else [],
        "verified_present": stored is not None,
        "verified_shape": _shape(stored or {}),
        "raw_present": raw is not None,
        "raw_shape": _shape(raw or {}),
        "fill_from_shape": _shape(fill_from or {}),
        "identity_related_keys": identity_keys,
        "filling_gate_blocked": bool(gate),
        "filling_gate_keys": sorted((gate or {}).keys())[:30] if isinstance(gate, dict) else type(gate).__name__,
        "saved_documents": [],
        "document_facts_shape": _shape(facts) if isinstance(facts, dict) else {"list_n": len(facts or [])},
        "notes": [],
    }

    for index, doc in enumerate(docs or []):
        if not isinstance(doc, dict):
            continue
        report["saved_documents"].append({
            "i": index,
            "doc_type": str(doc.get("doc_type") or doc.get("kind") or "")[:40],
            "has_extracted_text": bool(doc.get("extracted_text") or doc.get("text")),
            "extracted_text_len": len(str(doc.get("extracted_text") or doc.get("text") or "")),
            "has_extracted_data": bool(doc.get("extracted_data") or doc.get("data")),
            "verified": doc.get("verified"),
            "processing_status": str(doc.get("processing_status") or "")[:40],
            "keys": sorted(doc.keys())[:25],
        })

    if isinstance(facts, list):
        report["document_facts_items"] = []
        for index, fact in enumerate(facts[:20]):
            if isinstance(fact, dict):
                report["document_facts_items"].append({
                    "i": index,
                    "keys": sorted(fact.keys())[:20],
                    "has_label": bool(fact.get("label") or fact.get("field")),
                    "has_value": bool(str(fact.get("value") or "").strip()),
                })

    if not any(d.get("doc_type") in {"aadhaar", "dl", "pan", "voter"} for d in report["saved_documents"]):
        report["notes"].append("vault_has_no_identity_docs_only_photo_signature_likely")
    if "father_name" in (fill_from or {}) and "name" in (fill_from or {}):
        report["notes"].append("fill_from_has_separate_name_and_father_name_keys")
    if gate:
        report["notes"].append("filling_gate_would_block_apply_ai_guide")

    out = Path(__file__).resolve().parent / "evidence" / "diag_profile_vault.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
    print(json.dumps(report, indent=2, ensure_ascii=False))
    print("WROTE", out)


if __name__ == "__main__":
    main()
