"""DOM first, then an optional visual reading of the same page.

A vision adapter may only suggest the words on a control that is already
on the page. It cannot click by coordinates, and a paid model is not called
from here. The suggestion is checked against the fresh page before use.
"""


_PROTECTED = (
    "otp", "captcha", "password", "passcode", "cvv", "upi",
    "payment", "pay now", "pay fee", "submit", "final",
)


def page_marker(url, controls):
    """A fingerprint of the page the screenshot belongs to."""
    rows = []
    for item in controls or []:
        if not isinstance(item, dict):
            continue
        identity = str(item.get("id") or "")
        if identity.startswith("formbharat-"):
            continue
        rows.append((
            identity,
            str(item.get("name") or ""),
            str(item.get("label") or ""),
            str(item.get("kind") or ""),
        ))
    return repr((str(url or ""), tuple(rows)))


def _label(control):
    return " ".join(str(
        (control or {}).get("label")
        or (control or {}).get("text")
        or (control or {}).get("group")
        or (control or {}).get("row")
        or ""
    ).split())


def _protected(text):
    folded = " ".join(str(text or "").split()).lower()
    return any(word in folded for word in _PROTECTED)


def needs_vision(controls):
    """True only when a visible control has no readable label."""
    unlabeled = False
    for item in controls or []:
        if not isinstance(item, dict):
            continue
        kind = str(item.get("kind") or item.get("type") or "").lower()
        if kind not in {"input", "textarea", "select", "button", "a"}:
            continue
        if _label(item):
            continue
        unlabeled = True
    return unlabeled


def _fail(reason):
    return {
        "used": True,
        "ok": False,
        "reason": reason,
        "suggestions": [],
    }


def apply_vision(controls, screenshot, fresh, reader):
    """Suggest labels for unlabeled controls. Fail closed on doubt."""
    current = controls or []
    if not needs_vision(current):
        return {"used": False, "ok": True, "reason": "", "suggestions": []}, list(current)
    if not isinstance(screenshot, dict) or screenshot.get("readable") is not True:
        return _fail("vision_unreadable"), list(current)
    if not isinstance(fresh, dict):
        return _fail("vision_stale"), list(current)
    if screenshot.get("marker") != fresh.get("marker") or screenshot.get("url") != fresh.get("url"):
        return _fail("vision_stale"), list(current)
    if not callable(reader):
        return _fail("vision_unavailable"), list(current)
    try:
        reading = reader(screenshot.get("image"), fresh.get("marker"))
    except Exception:
        return _fail("vision_failed"), list(current)
    if not isinstance(reading, dict) or reading.get("readable") is not True:
        return _fail("vision_unreadable"), list(current)
    suggestions = reading.get("suggestions") or []
    if not isinstance(suggestions, list) or not suggestions:
        return _fail("vision_ambiguous"), list(current)
    by_id = {}
    for item in suggestions:
        if not isinstance(item, dict):
            return _fail("vision_ambiguous"), list(current)
        identity = str(item.get("id") or "")
        text = _label(item)
        if not identity or not text or str(item.get("confidence") or "") != "high":
            return _fail("vision_ambiguous"), list(current)
        if identity in by_id:
            return _fail("vision_ambiguous"), list(current)
        if _protected(text):
            return _fail("vision_protected"), list(current)
        by_id[identity] = text
    updated = []
    used = set()
    for control in current:
        if not isinstance(control, dict):
            continue
        copy = dict(control)
        identity = str(copy.get("id") or "")
        existing = _label(copy)
        if identity and identity in by_id:
            if existing and existing.casefold() != by_id[identity].casefold():
                return _fail("vision_mismatch"), list(current)
            if not existing:
                copy["label"] = by_id[identity]
                used.add(identity)
        updated.append(copy)
    if used != set(by_id):
        return _fail("vision_ambiguous"), list(current)
    return {"used": True, "ok": True, "reason": "", "suggestions": suggestions}, updated


def observe(dom, screenshot=None, fresh=None, reader=None):
    """One page observation. DOM labels win. Vision only fills blanks."""
    page = dom if isinstance(dom, dict) else {}
    controls = list(page.get("controls") or [])
    vision, controls = apply_vision(controls, screenshot, fresh or page, reader)
    from app.form_workflow import fields_from_controls, reading_field

    # Same shaped boxes brief+understand / HTML fill use (label/placeholder/id/name).
    # Row/group captions such as "Applicant Name" become label when label is empty.
    fields = [
        item for item in fields_from_controls(controls)
        if _label(item) or str(item.get("placeholder") or item.get("aria_label") or "").strip()
    ]
    # File inputs are kept for attachment review; fields_from_controls skips them.
    for item in controls:
        if not isinstance(item, dict):
            continue
        kind = str(item.get("kind") or "").lower()
        control_type = str(item.get("type") or "").lower()
        if kind not in {"input", "textarea", "select"} and control_type != "file":
            continue
        if control_type != "file":
            continue
        shaped = reading_field({
            "label": item.get("label") or item.get("text") or "",
            "placeholder": item.get("placeholder") or "",
            "aria_label": item.get("aria_label") or "",
            "id": item.get("id") or "",
            "name": item.get("name") or "",
            "type": "file",
            "kind": kind or "input",
            "group": item.get("row") or item.get("group") or "",
            "legend": item.get("legend") or "",
            "section": item.get("section") or "",
        })
        if _label(shaped):
            fields.append(shaped)
    observation = {
        "url": page.get("url") or "",
        "marker": page.get("marker") or page_marker(page.get("url"), controls),
        "controls": controls,
        "fields": fields,
        "evidence": page.get("evidence") or {"read": False},
        "vision": vision,
    }
    if vision.get("used") and not vision.get("ok"):
        observation["evidence"] = dict(observation["evidence"])
        observation["evidence"]["read"] = False
        observation["vision_stop"] = vision.get("reason") or "vision_failed"
    return observation
