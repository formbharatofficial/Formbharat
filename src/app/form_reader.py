import re

from bs4 import BeautifulSoup


_PERSON = {"relation", "father", "mother", "applicant", "guardian", "spouse", "husband", "wife"}
_PIECE = {"first", "middle", "last", "full", "name", "surname", "new"}


def _caption_text(value):
    return " ".join(str(value or "").split())


def _caption_tokens(value):
    return {
        part for part in re.split(r"[^a-z0-9\u0900-\u097f]+", _caption_text(value).lower())
        if part
    }


def _weak_caption(value):
    text = _caption_text(value)
    if not re.search(r"[a-z0-9\u0900-\u097f]", text, re.IGNORECASE):
        return True
    tokens = _caption_tokens(text)
    return bool(tokens) and tokens <= _PIECE


def _next_data_control(node):
    for later in node.find_all_next(["input", "select", "textarea"]):
        if str(later.get("type") or "").lower() in {"submit", "button", "reset", "image", "hidden"}:
            continue
        return later
    return ""


def _linked_label(tag):
    """The label element that belongs to this control.

    A ``for`` match is handled by the caller. This covers a label that
    wraps the control, and a label whose next control is this one.
    """
    parent = getattr(tag, "parent", None)
    if getattr(parent, "name", None) == "label":
        return _caption_text(parent.get_text(" ", strip=True))[:180]
    previous = tag.find_previous_sibling()
    while isinstance(previous, str) and not previous.strip():
        previous = previous.find_previous_sibling()
    if getattr(previous, "name", None) != "label":
        return ""
    if _next_data_control(previous) is not tag:
        return ""
    return _caption_text(previous.get_text(" ", strip=True))[:180]


def _same_row_caption(tag):
    row = tag.find_parent("tr")
    if row is None:
        return ""
    for cell in row.find_all(["th", "td"], recursive=False):
        if tag in cell.descendants:
            continue
        text = _caption_text(cell.get_text(" ", strip=True))
        if text and not _weak_caption(text):
            return text[:120]
    return ""


def _previous_caption(tag):
    for prev in tag.find_all_previous(string=True):
        parent = getattr(prev, "parent", None)
        if parent is not None and parent.name in {"script", "style", "option"}:
            continue
        text = _caption_text(prev)
        if not text or len(text) > 80 or _weak_caption(text):
            continue
        return text[:120]
    return ""


def _names_a_person(text):
    """English or Hindi captions that name a person or a relation row."""
    if _caption_tokens(text) & _PERSON:
        return True
    from app.field_understanding import is_person_choice, person_caption

    return is_person_choice(text) or person_caption(text)


def _group_for(tag, open_person):
    """Use the row caption, and carry Relation onto the name boxes beside it."""
    own = _same_row_caption(tag) or _previous_caption(tag)
    if own and not _weak_caption(own) and _names_a_person(own):
        open_person = own
    elif own and not _weak_caption(own):
        open_person = ""
    if _weak_caption(own) and open_person:
        return open_person, open_person
    return own, open_person


def _option_names_person(text):
    return _names_a_person(text)


def _row_relation(tag):
    """The relation chosen in a select beside this box, or empty when none is chosen."""
    row = tag.find_parent("tr")
    if row is None:
        return ""
    for select in row.find_all("select"):
        if select is tag:
            continue
        options = select.find_all("option")
        if not any(_option_names_person(option.get_text(" ", strip=True)) for option in options):
            continue
        chosen = [option for option in options if option.has_attr("selected")]
        return _caption_text(chosen[-1].get_text(" ", strip=True)) if chosen else ""
    return ""


def _user_controls(form):
    """Collect submit, button, and reset controls without treating them as data."""
    controls = []
    for tag in form.find_all(["input", "button"]):
        control_type = str(tag.get("type") or "").lower()
        if tag.name == "button":
            control_type = control_type or "submit"
        elif control_type not in {"submit", "button", "reset", "image"}:
            continue
        label = tag.get("value") or tag.get_text(strip=True)
        controls.append({
            "tag": tag.name,
            "type": control_type,
            "name": tag.get("name") or "",
            "id": tag.get("id") or "",
            "label": label,
            "control": "user",
        })
    return controls


class FormReader:

    def __init__(self):
        print("Form Reader Ready")

    def read(self, html):
        print("Reading HTML Form...")

        soup = BeautifulSoup(html, "html.parser")

        fields = []
        open_person = ""
        open_relation = ""

        for tag in soup.find_all(["input", "textarea", "select"]):
            if str(tag.get("type") or "").lower() in {
                "submit", "button", "reset", "image"
            }:
                continue

            field = {
    "name": tag.get("name", ""),
    "id": tag.get("id", ""),
    "type": tag.get("type", ""),
    "capture": tag.get("capture", "") or "",
    "accept": tag.get("accept", "") or "",
    "max_bytes": int(tag["data-max-bytes"]) if str(tag.get("data-max-bytes") or "").isdigit() else None,
    "placeholder": tag.get("placeholder", ""),
    "maxlength": str(tag.get("maxlength") or ""),
    "aria_label": tag.get("aria-label", "") or "",
    "value": tag.get("value", ""),
"checked": tag.has_attr("checked"),
"disabled": tag.has_attr("disabled"),
"readonly": tag.has_attr("readonly"),
"label": "",
"options": []
}

            if tag.name == "select":
                for option in tag.find_all("option"):
                    field["options"].append({
    "value": option.get("value", ""),
    "label": option.get_text(strip=True),
    "selected": option.has_attr("selected")
})

            if field["id"]:
                lbl = soup.find("label", attrs={"for": field["id"]})
                if lbl:
                    field["label"] = lbl.get_text(strip=True)

            from app.table_captions import context_for

            context = context_for(tag)
            linked = _linked_label(tag)
            if not field["label"]:
                field["label"] = field["aria_label"] or linked or field["placeholder"] or context["label"]
            field["caption_context"] = context

            group, open_person = _group_for(tag, open_person)
            field["group"] = group
            relation = _row_relation(tag)
            if not open_person:
                open_relation = ""
            elif relation:
                open_relation = relation
            field["relation"] = relation or (open_relation if group and group == open_person else "")

            fieldset = tag.find_parent("fieldset")
            legend = ""
            if fieldset is not None:
                legend_tag = fieldset.find("legend")
                if legend_tag is not None:
                    legend = legend_tag.get_text(strip=True)
            field["legend"] = legend
            if not field["legend"]:
                field["legend"] = context["question"] or (
                    context["section"] if context["section"] != field["label"] else ""
                )
            field["section"] = context["section"]

            parent_form = tag.find_parent("form")
            forms = soup.find_all("form")
            if parent_form is None:
                field["form_index"] = None
                field["form_action"] = ""
                field["form_method"] = ""
            else:
                field["form_index"] = forms.index(parent_form)
                field["form_action"] = parent_form.get("action") or ""
                field["form_method"] = (
                    parent_form.get("method") or "get"
                ).lower()
            field["required"] = tag.has_attr("required")

            fields.append(field)

        from app.character_groups import collapse_character_cells

        return collapse_character_cells(fields)

    def read_structure(self, html):
        """Detect each form and the fields that belong to it.

        Submit controls stay outside the field list. Final submit is
        user-controlled and is not treated as data to understand or fill.
        """
        fields = self.read(html)
        soup = BeautifulSoup(html, "html.parser")
        forms = []

        for index, form in enumerate(soup.find_all("form")):
            forms.append({
                "form_index": index,
                "action": form.get("action") or "",
                "method": (form.get("method") or "get").lower(),
                "submit_control": "user",
                "user_controls": _user_controls(form),
                "fields": [
                    field for field in fields
                    if field.get("form_index") == index
                ],
            })

        return {
            "forms": forms,
            "unattached_fields": [
                field for field in fields
                if field.get("form_index") is None
            ],
        }
