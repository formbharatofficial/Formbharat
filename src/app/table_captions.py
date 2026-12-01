"""Caption a control from the table or heading around it.

A caption is used only when the structure points to that control. An
accessible label is never replaced here. Nothing in this module is specific
to one website.
"""

import re


_SKIP_TYPES = {"hidden", "submit", "button", "reset", "image"}
_HEADINGS = ("h1", "h2", "h3", "h4", "h5", "h6")


def clear_caption(value):
    """A short caption, or empty when the text is not one label."""
    text = " ".join(str(value or "").split())
    if not text or len(text) > 80:
        return ""
    if not re.search(r"[A-Za-z0-9\u0900-\u097f]", text):
        return ""
    return text


def _is_control(tag):
    if getattr(tag, "name", None) not in {"input", "select", "textarea"}:
        return False
    return str(tag.get("type") or "").lower() not in _SKIP_TYPES


def _parts(cell):
    parts = []

    def add_text(value):
        text = " ".join(str(value or "").split())
        if not text:
            return
        if parts and parts[-1][0] == "text":
            parts[-1] = ("text", " ".join((parts[-1][1], text)))
        else:
            parts.append(("text", text))

    def walk(node):
        for child in list(getattr(node, "children", []) or []):
            if isinstance(child, str):
                add_text(child)
                continue
            name = getattr(child, "name", None)
            if name in {"script", "style"}:
                continue
            if _is_control(child):
                parts.append(("control", child))
                continue
            walk(child)

    walk(cell)
    return parts


def _controls(parts):
    return [item for kind, item in parts if kind == "control"]


def _readonly(tag):
    """A companion box that cannot be edited, such as a character counter."""
    return bool(getattr(tag, "has_attr", lambda _name: False)("readonly"))


def _writers(controls):
    """Editable controls. Radios and readonly companions are not writers."""
    writers = []
    for item in controls:
        if str(item.get("type") or "").lower() == "radio":
            continue
        if _readonly(item):
            continue
        writers.append(item)
    return writers


def _pure_text(cell):
    parts = _parts(cell)
    if _controls(parts):
        return ""
    return clear_caption(" ".join(text for kind, text in parts if kind == "text"))


def _caption_before(cells, index):
    """The caption cell that applies to this cell, when it applies to no other."""
    start = None
    caption = ""
    for earlier in range(index - 1, -1, -1):
        if _controls(_parts(cells[earlier])):
            return ""
        text = _pure_text(cells[earlier])
        if text:
            caption = text
            start = earlier
            break
    if start is None:
        return ""
    following = []
    for later in cells[start + 1:]:
        if _pure_text(later):
            break
        if _controls(_parts(later)):
            following.append(later)
    if following != [cells[index]]:
        return ""
    return caption


def _same_cell_labels(parts):
    """Each control's own preceding text, or nothing when one text covers several."""
    pending = ""
    seen = []
    for kind, item in parts:
        if kind == "text":
            pending = " ".join(part for part in (pending, item) if part)
            continue
        seen.append((item, clear_caption(pending)))
        pending = ""
    if not seen or any(not text for _control, text in seen):
        return {}
    return {control: text for control, text in seen}


def _following_text(parts, control):
    found = False
    bits = []
    for kind, item in parts:
        if not found:
            if kind == "control" and item is control:
                found = True
            continue
        if kind == "control":
            break
        bits.append(item)
    return clear_caption(" ".join(bits))


def _nearest_heading(tag):
    for prev in tag.find_all_previous(_HEADINGS):
        text = clear_caption(prev.get_text(" ", strip=True))
        if text:
            return prev, text
    return None, ""


def _solo_heading(tag, heading):
    if heading is None:
        return ""
    text = clear_caption(heading.get_text(" ", strip=True))
    if not text:
        return ""
    controls = []
    for later in heading.find_all_next(["input", "select", "textarea"]):
        if later.find_previous(_HEADINGS) is not heading:
            break
        if _is_control(later):
            controls.append(later)
    if controls == [tag]:
        return text
    return ""


def context_for(tag):
    """Return label, radio question, and section for one control.

    ``label`` is empty when the surrounding caption is not unambiguous.
    """
    _heading, section = _nearest_heading(tag)
    found = {"label": "", "question": "", "section": section}
    cell = tag.find_parent(["td", "th"])
    row = tag.find_parent("tr")
    cells = []
    if cell is not None and row is not None:
        cells = [item for item in row.find_all(["td", "th"], recursive=False)]
    if cell is None or cell not in cells:
        found["label"] = _solo_heading(tag, _heading)
        return found
    parts = _parts(cell)
    controls = _controls(parts)
    if tag not in controls:
        return found
    caption = _caption_before(cells, cells.index(cell))
    radios = [item for item in controls if str(item.get("type") or "").lower() == "radio"]
    names = {str(item.get("name") or "") for item in radios}
    if radios and len(radios) == len(controls) and len(names) == 1 and names != {""} and caption:
        found["question"] = caption
        if all(_following_text(parts, radio) for radio in radios):
            found["label"] = _following_text(parts, tag)
        return found
    writers = _writers(controls)
    if (
        len(writers) == 1
        and writers[0] is tag
        and caption
        and all(item is writers[0] or _readonly(item) for item in controls)
    ):
        found["label"] = caption
        return found
    if len(controls) == 1 and controls[0] is tag and str(tag.get("type") or "").lower() != "radio":
        found["label"] = caption or _same_cell_labels(parts).get(tag, "")
    else:
        found["label"] = _same_cell_labels(parts).get(tag, "")
    if not found["label"]:
        found["label"] = _solo_heading(tag, _heading)
    return found
