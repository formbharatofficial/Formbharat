"""Group consecutive single-character boxes that are one logical value.

A group is kept only when the boxes agree. The same accessible name, the
same qualifying section, the same form, and document order are required.
A single box, a mixed length, or two different captions stay separate.
Nothing here is specific to one government form.
"""

import re


_CELL_TYPES = {"", "text", "tel", "number", "search", "input"}
_QUALIFYING = {
    "applicant", "father", "mother", "representative", "guardian", "spouse",
    "office", "residence", "residential",
}


def logical_caption(label, legend):
    """Join a section and a caption only when the section changes who or where."""
    caption = " ".join(str(label or "").split())
    section = " ".join(str(legend or "").split())
    tokens = {part for part in re.split(r"[^a-z0-9]+", section.casefold()) if part}
    if section and tokens & _QUALIFYING and section.casefold() not in caption.casefold():
        return f"{section} {caption}".strip()
    return caption


def cell_characters(value, count):
    """Compact characters for a clear group. None when they do not fit.

    Spaces are not turned into empty boxes. A longer value is not cut down.
    """
    chars = [char for char in str(value or "") if not char.isspace()]
    if count < 2 or not chars or len(chars) > count:
        return None
    return chars


def _cell(field):
    if not isinstance(field, dict):
        return False
    if str(field.get("maxlength") or "") != "1":
        return False
    return str(field.get("type") or "").lower() in _CELL_TYPES


def _caption(field):
    aria = " ".join(str(field.get("aria_label") or "").split())
    label = " ".join(str(field.get("label") or "").split())
    name = str(field.get("name") or "")
    if aria:
        caption = aria
    elif label and not (label == name and re.search(r"\d+$", name)):
        caption = label
    else:
        caption = ""
    return logical_caption(caption, field.get("legend"))


def _same_form(left, right):
    if "form_index" not in left or "form_index" not in right:
        return True
    return left.get("form_index") == right.get("form_index")


def collapse_character_cells(fields):
    """Replace one clear run with one field. Leave every other box alone."""
    if not isinstance(fields, list):
        return []
    items = [item for item in fields if isinstance(item, dict)]
    result = []
    index = 0
    while index < len(items):
        field = items[index]
        if not _cell(field):
            result.append(field)
            index += 1
            continue
        caption = _caption(field)
        group = [field]
        nxt = index + 1
        while nxt < len(items) and _cell(items[nxt]):
            other = items[nxt]
            if not caption or _caption(other) != caption or not _same_form(field, other):
                break
            group.append(other)
            nxt += 1
        if len(group) >= 2 and caption:
            logical = dict(group[0])
            logical["label"] = caption
            logical["legend"] = group[0].get("legend") or ""
            logical["cells"] = [
                {
                    "id": item.get("id") or "",
                    "name": item.get("name") or "",
                    "index": pos,
                }
                for pos, item in enumerate(group)
            ]
            logical["cell_count"] = len(group)
            logical["maxlength"] = "1"
            result.append(logical)
        else:
            for item in group:
                copy = dict(item)
                if len(group) >= 2 and not caption:
                    copy["character_group"] = "ambiguous"
                result.append(copy)
        index = nxt if len(group) >= 2 else index + 1
    return _collapse_choices(result)


def _choice_caption(field):
    return " ".join(str(field.get("aria_label") or field.get("label") or "").split())


def _collapse_choices(fields):
    """One radio group with a shared name is one question. Checkboxes stay separate."""
    result = []
    index = 0
    while index < len(fields):
        field = fields[index]
        kind = str(field.get("type") or "").lower()
        name = str(field.get("name") or "")
        legend = " ".join(str(field.get("legend") or "").split())
        if kind != "radio" or not name:
            result.append(field)
            index += 1
            continue
        group = [field]
        nxt = index + 1
        while nxt < len(fields):
            other = fields[nxt]
            if str(other.get("type") or "").lower() != "radio":
                break
            if str(other.get("name") or "") != name:
                break
            group.append(other)
            nxt += 1
        captions = [_choice_caption(item) for item in group]
        unique = {caption.casefold() for caption in captions if caption}
        short = all(len(caption) <= 48 for caption in captions if caption)
        if len(group) >= 2 and len(unique) == len(group) and short:
            logical = dict(group[0])
            # Prefer a shared short legend; ignore option captions mistaken as legends.
            legends = [
                " ".join(str(item.get("legend") or "").split())
                for item in group
            ]
            usable = [
                text for text in legends
                if text and len(text) <= 24 and text.casefold() not in unique
            ]
            group_label = usable[0] if usable else ""
            if not group_label or group_label.casefold() in unique:
                group_label = name.replace("_", " ").replace("-", " ")
            logical["label"] = group_label
            logical["kind"] = "radio"
            logical["legend"] = group_label
            logical["options"] = [
                {
                    "label": caption,
                    "value": item.get("value") or caption,
                    "id": item.get("id") or "",
                    "name": item.get("name") or "",
                }
                for item, caption in zip(group, captions)
            ]
            selected = ""
            for item, caption in zip(group, captions):
                if item.get("checked") is True:
                    selected = caption
                    break
            logical["value"] = selected
            logical["checked"] = bool(selected)
            result.append(logical)
            index = nxt
            continue
        result.extend(group)
        index = nxt
    return result
