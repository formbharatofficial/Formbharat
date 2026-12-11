"""Website/page intelligence from existing observation evidence.

Wraps the same observation shape ``form_workflow.plan_page`` already uses.
Does not open a browser or invent fill values — only summarizes purpose,
controls, field semantics, place dependencies, and protected cues.
"""

from __future__ import annotations

from app.field_understanding import understand_field
from app.form_workflow import fields_from_controls, reading_field


_PROTECTED_CUES = (
    "otp",
    "captcha",
    "password",
    "passcode",
    "one time password",
    "one-time password",
    "payment",
    "pay now",
    "pay fee",
    "upi",
    "cvv",
)

_KIND_KEYS = ("input", "select", "radio", "checkbox", "textarea")


def analyze_observation(observation, profile=None, documents=None):
    """Summarize one page observation without inventing profile values.

    ``observation`` matches ``plan_page``: ``controls``, ``fields``, ``url``,
    ``evidence``, ``marker``, etc. ``profile`` / ``documents`` are passed only
    into ``understand_field`` for key/concept decisions — never copied into
    the returned summary as PII.
    """
    page = observation if isinstance(observation, dict) else {}
    url = str(page.get("url") or "")
    evidence_in = page.get("evidence") if isinstance(page.get("evidence"), dict) else {}
    controls = [item for item in (page.get("controls") or []) if isinstance(item, dict)]
    raw_fields = page.get("fields")
    if isinstance(raw_fields, list) and raw_fields:
        boxes = [reading_field(item) for item in raw_fields if isinstance(item, dict)]
    else:
        boxes = fields_from_controls(controls)

    controls_summary = _controls_summary(controls)
    fields = []
    place_keys = set()
    for box in boxes:
        understood = understand_field(box, profile=profile, documents=documents)
        profile_key = str(understood.get("profile_key") or "")
        concept = str(understood.get("concept") or "")
        if profile_key in {"state", "district"}:
            place_keys.add(profile_key)
        label = str(box.get("label") or "").strip()
        fields.append({
            "id": str(box.get("id") or ""),
            "name": str(box.get("name") or ""),
            "type": str(box.get("type") or ""),
            "kind": str(box.get("kind") or ""),
            "label_present": bool(label),
            "required_guess": _required_guess(box),
            "semantic_hint": {
                "profile_key": profile_key,
                "concept": concept,
            },
        })

    page_text = str(evidence_in.get("page_text") or "")
    cue_blob = _cue_blob(page, controls, boxes, page_text)
    protected_cues = _has_protected_cues(cue_blob, controls, evidence_in)
    unlabeled_count = sum(1 for item in fields if not item["label_present"])
    dependencies = _place_dependencies(place_keys, fields)
    person_roles = sorted({
        str((item.get("semantic_hint") or {}).get("person") or "").strip()
        for item in fields
        if str((item.get("semantic_hint") or {}).get("person") or "").strip()
    })
    # Person roles from profile_key when person was not set explicitly.
    for item in fields:
        key = str((item.get("semantic_hint") or {}).get("profile_key") or "")
        if key == "name" and "applicant" not in person_roles:
            person_roles.append("applicant")
        elif key == "father_name" and "father" not in person_roles:
            person_roles.append("father")
        elif key == "mother_name" and "mother" not in person_roles:
            person_roles.append("mother")
        elif key == "guardian_name" and "guardian" not in person_roles:
            person_roles.append("guardian")
    person_roles = sorted(set(person_roles))

    return {
        "page_purpose": _infer_purpose(url, cue_blob, controls, fields, protected_cues),
        "controls_summary": controls_summary,
        "fields": fields,
        "dependencies": dependencies,
        "person_roles": person_roles,
        "workflow": _workflow_hints(controls, boxes, dependencies, cue_blob),
        "protected_cues": protected_cues,
        "evidence": {
            "url": url,
            "control_count": len(controls),
            "unlabeled_count": unlabeled_count,
        },
    }


def _controls_summary(controls):
    summary = {key: 0 for key in _KIND_KEYS}
    for item in controls:
        kind = str(item.get("kind") or "").lower()
        control_type = str(item.get("type") or "").lower()
        if control_type in {"radio", "checkbox"}:
            bucket = control_type
        elif kind in summary:
            bucket = kind
        elif control_type == "textarea" or kind == "textarea":
            bucket = "textarea"
        elif kind == "select" or control_type == "select":
            bucket = "select"
        elif kind == "input" or control_type in {
            "text", "email", "tel", "number", "date", "password", "file", "hidden",
        }:
            bucket = "input"
        else:
            continue
        summary[bucket] = summary.get(bucket, 0) + 1
    return summary


def _required_guess(field):
    if not isinstance(field, dict):
        return False
    if field.get("required") is True or field.get("aria_required") is True:
        return True
    if str(field.get("aria-required") or "").strip().lower() in {"true", "1"}:
        return True
    label = str(field.get("label") or "")
    if "*" in label:
        return True
    folded = label.casefold()
    return "required" in folded or "mandatory" in folded


def _cue_blob(page, controls, boxes, page_text):
    parts = [
        str(page.get("url") or ""),
        str(page.get("marker") or ""),
        page_text,
    ]
    for item in list(controls) + list(boxes):
        if not isinstance(item, dict):
            continue
        for key in ("label", "placeholder", "aria_label", "id", "name", "text", "type", "kind"):
            parts.append(str(item.get(key) or ""))
    return " ".join(parts).casefold()


def _has_protected_cues(cue_blob, controls, evidence):
    if evidence.get("protected") is True or evidence.get("sensitive_inputs") is True:
        return True
    for item in controls or []:
        if str(item.get("type") or "").lower() == "password":
            return True
    return any(cue in cue_blob for cue in _PROTECTED_CUES)


def _infer_purpose(url, cue_blob, controls, fields, protected_cues):
    folded_url = str(url or "").casefold()
    if any(word in cue_blob for word in ("payment", "pay now", "pay fee", "upi", "cvv", "checkout")):
        return "payment"
    if "payment" in folded_url or "checkout" in folded_url or "pay" in folded_url.split("/"):
        return "payment"
    has_password = any(str(item.get("type") or "").lower() == "password" for item in controls)
    if has_password or any(word in cue_blob for word in ("login", "sign in", "signin", "log in")):
        return "login"
    # A person ignores an "otp" web address once name, address, or date fields are visible.
    semantic_keys = {
        str((item.get("semantic_hint") or {}).get("profile_key") or "")
        for item in fields
    }
    application_keys = {
        "name", "father_name", "mother_name", "guardian_name", "dob", "address",
        "district", "state", "pincode", "mobile", "email", "gender",
    }
    if semantic_keys & application_keys:
        return "application"
    auth_words = ("authenticate", "auth", "otp", "password")
    if any(word in cue_blob for word in auth_words) or any(
        word in folded_url for word in ("login", "signin", "auth", "otp")
    ):
        return "auth"
    if protected_cues and any(word in cue_blob for word in ("otp", "captcha")) and not fields:
        return "auth"
    app_words = (
        "application", "applicant", "apply", "registration", "enrol", "enroll",
        "form", "candidate", "learner", "licence", "license",
    )
    if any(word in cue_blob for word in app_words) or any(word in folded_url for word in app_words):
        return "application"
    semantic_keys = {
        str((item.get("semantic_hint") or {}).get("profile_key") or "")
        for item in fields
    }
    if semantic_keys & {"name", "father_name", "dob", "address", "district", "state", "pincode", "mobile"}:
        return "application"
    if fields:
        return "application"
    return "unknown"


def _place_dependencies(place_keys, fields):
    """Note cascade-style links when both place fields appear on the page."""
    deps = []
    keys = set(place_keys)
    if "state" in keys and "district" in keys:
        state_ids = [
            item["id"] or item["name"]
            for item in fields
            if (item.get("semantic_hint") or {}).get("profile_key") == "state"
        ]
        district_ids = [
            item["id"] or item["name"]
            for item in fields
            if (item.get("semantic_hint") or {}).get("profile_key") == "district"
        ]
        deps.append({
            "kind": "cascade",
            "from": "state",
            "to": "district",
            "note": "state→district",
            "from_fields": [item for item in state_ids if item],
            "to_fields": [item for item in district_ids if item],
        })
    return deps


_ADVANCE_LABELS = frozenset({
    "next", "continue", "proceed", "next step", "save and next",
    "save & next", "save and continue", "save & continue",
})


def _workflow_hints(controls, boxes, dependencies, cue_blob):
    """Live multi-page / cascade / upload cues — no site hardcoding."""
    advance_labels = []
    has_file = False
    for item in list(controls or []) + list(boxes or []):
        if not isinstance(item, dict):
            continue
        label = " ".join(str(item.get("label") or item.get("text") or "").split()).casefold()
        kind = str(item.get("kind") or "").lower()
        control_type = str(item.get("type") or "").lower()
        if label in _ADVANCE_LABELS:
            advance_labels.append(label)
        if control_type == "file" or kind == "file":
            has_file = True
    likely_multipage = bool(advance_labels) or any(
        word in cue_blob for word in ("step 1", "step 2", "page 1", "page 2", "part a", "part b")
    )
    return {
        "likely_multipage": likely_multipage,
        "advance_labels": sorted(set(advance_labels)),
        "has_file_upload": has_file,
        "has_cascade": bool(dependencies),
    }
