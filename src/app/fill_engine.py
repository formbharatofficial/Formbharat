import re

from bs4 import BeautifulSoup


SAFE_TEXT_TYPES = {"", "text", "email", "tel", "number", "date", "search", "url"}
UNSAFE_TYPES = {"submit", "button", "reset", "image", "file", "password"}


def _words(text):
    return [
        token for token in re.split(r"[^a-z0-9]+", str(text or "").lower())
        if token
    ]


def _is_security(*parts):
    tokens = []
    for part in parts:
        tokens.extend(_words(part))
    if not tokens:
        return False

    token_set = set(tokens)
    compact = "".join(tokens)
    if token_set & {"otp", "captcha", "verification", "payment", "fee", "fees", "payable", "upi", "cvv"}:
        return True
    if "cardnumber" in compact or "debitcard" in compact or "creditcard" in compact:
        return True
    if "otp" in compact or "captcha" in compact or "verification" in compact:
        return True
    if (
        "verificationcode" in compact
        or "securitycode" in compact
        or "onetimepassword" in compact
    ):
        return True
    if {"verification", "code"} <= token_set:
        return True
    if {"security", "code"} <= token_set:
        return True
    if {"one", "time", "password"} <= token_set:
        return True
    return False


def _skip(skipped, field, reason):
    skipped.append({
        "field": field.get("name") or field.get("id"),
        "reason": reason,
    })


def _field_security(field):
    return _is_security(
        field.get("name"),
        field.get("id"),
        field.get("label"),
        field.get("placeholder"),
        field.get("type"),
        field.get("purpose"),
    )


def _tag_security(tag, soup):
    label = ""
    tag_id = tag.get("id")
    if tag_id:
        lbl = soup.find("label", attrs={"for": tag_id})
        if lbl is not None:
            label = lbl.get_text(" ", strip=True)
    parent_label = tag.find_parent("label")
    if parent_label is not None:
        label = (label + " " + parent_label.get_text(" ", strip=True)).strip()
    return _is_security(
        tag.get("name"),
        tag.get("id"),
        tag.get("placeholder"),
        tag.get("type"),
        tag.get("aria-label"),
        label,
        tag.get_text(" ", strip=True) if tag.name == "button" else "",
    )


def _same_text(left, right):
    return str(left or "").strip().lower() == str(right or "").strip().lower()


def _find_tag(soup, field_id, field_name, field_type, value):
    if field_id:
        found = soup.find(id=field_id)
        if found is not None:
            return found
    if not field_name:
        return None
    if field_type in {"checkbox", "radio"}:
        for tag in soup.find_all("input", attrs={"name": field_name}):
            if str(tag.get("type") or "").lower() != field_type:
                continue
            if _same_text(tag.get("value"), value):
                return tag
        return None
    return soup.find(
        ["input", "textarea", "select"],
        attrs={"name": field_name},
    )


def _select_matching_option(tag, value):
    from app.profile_parts import fold_token

    matches = []
    folded = fold_token(value)
    for option in tag.find_all("option"):
        text = option.get_text(" ", strip=True)
        if _same_text(option.get("value", ""), value) or _same_text(text, value):
            matches.append(option)
    if len(matches) != 1 and len(folded) >= 4:
        matches = []
        for option in tag.find_all("option"):
            text = fold_token(option.get_text(" ", strip=True))
            if folded == text or folded in text or text in folded:
                matches.append(option)
    if len(matches) != 1:
        return False
    chosen = matches[0]
    for option in tag.find_all("option"):
        if option is chosen:
            option["selected"] = True
        else:
            option.attrs.pop("selected", None)
    return True


def _is_unsafe_control(tag):
    if tag.name == "button":
        return True
    if tag.name != "input":
        return False
    return str(tag.get("type") or "").lower() in UNSAFE_TYPES


def fill_form(html, matched_fields):
    """Write matched profile values into a copy of the HTML form.

    OTP, CAPTCHA, verification, and security-code fields are skipped even
    when matched is true. Submit, button, reset, file-upload, and similar
    controls are never filled or activated.
    """

    if not isinstance(html, str):
        raise ValueError("html must be a string")

    if not isinstance(matched_fields, list):
        raise ValueError("matched_fields must be a list")

    soup = BeautifulSoup(html, "html.parser")

    filled = []
    skipped = []

    for field in matched_fields:

        if not isinstance(field, dict):
            continue

        field_name = str(field.get("name") or "").strip()
        field_id = str(field.get("id") or "").strip()
        field_type = str(field.get("type") or "").lower()

        if _field_security(field):
            _skip(skipped, field, "blocked")
            continue

        if field_type in UNSAFE_TYPES:
            _skip(skipped, field, "unsafe control")
            continue

        if field.get("matched") is not True:
            _skip(skipped, field, "not matched")
            continue

        value = field.get("profile_value")

        if value is None:
            _skip(skipped, field, "empty profile value")
            continue

        tag = _find_tag(soup, field_id, field_name, field_type, value)

        if tag is None:
            _skip(skipped, field, "HTML field not found")
            continue

        if _tag_security(tag, soup):
            _skip(skipped, field, "blocked")
            continue

        if _is_unsafe_control(tag):
            _skip(skipped, field, "unsafe control")
            continue

        cells = field.get("cells") if isinstance(field.get("cells"), list) else []
        if len(cells) >= 2:
            from app.character_groups import cell_characters

            chars = cell_characters(value, len(cells))
            if chars is None:
                _skip(skipped, field, "value does not fit the character cells")
                continue
            missing = False
            for index, cell in enumerate(cells):
                cell_tag = _find_tag(
                    soup,
                    str(cell.get("id") or ""),
                    str(cell.get("name") or ""),
                    "text",
                    "",
                )
                if (
                    cell_tag is None
                    or _is_unsafe_control(cell_tag)
                    or _tag_security(cell_tag, soup)
                ):
                    missing = True
                    break
                piece = chars[index] if index < len(chars) else ""
                cell_tag["value"] = piece
            if missing:
                _skip(skipped, field, "character cell not found")
                continue
            filled.append({
                "field": field_name or field_id,
                "profile_key": field.get("profile_key"),
                "value": "".join(chars),
            })
            continue

        options = field.get("options") if isinstance(field.get("options"), list) else []
        if str(field.get("type") or "").lower() == "radio" and len(options) >= 2:
            wanted = str(value or "").strip().lower()
            chosen = None
            for option in options:
                if not isinstance(option, dict):
                    continue
                names = {
                    str(option.get("label") or "").strip().lower(),
                    str(option.get("value") or "").strip().lower(),
                }
                if wanted and wanted in names:
                    if chosen is not None:
                        chosen = None
                        break
                    chosen = option
            if chosen is None:
                _skip(skipped, field, "option not found")
                continue
            choice = _find_tag(
                soup,
                str(chosen.get("id") or ""),
                str(chosen.get("name") or ""),
                "radio",
                str(chosen.get("value") or ""),
            )
            if choice is None or _tag_security(choice, soup):
                _skip(skipped, field, "option not found")
                continue
            if choice.get("name"):
                for sibling in soup.find_all("input", attrs={"name": choice.get("name")}):
                    if str(sibling.get("type") or "").lower() == "radio":
                        sibling.attrs.pop("checked", None)
            choice["checked"] = True
            filled.append({
                "field": field_name or field_id,
                "profile_key": field.get("profile_key"),
                "value": value,
            })
            continue

        tag_name = tag.name.lower()
        tag_type = str(tag.get("type") or "").lower()

        # ------------------------------------------
        # SELECT
        # ------------------------------------------

        if tag_name == "select":
            selected = tag.find("option", selected=True)
            if selected is not None and (
                _same_text(selected.get_text(" ", strip=True), value)
                or _same_text(selected.get("value", ""), value)
            ):
                _skip(skipped, field, "already shown")
                continue
            if not _select_matching_option(tag, value):
                _skip(skipped, field, "option not found")
                continue

        # ------------------------------------------
        # CHECKBOX / RADIO
        # ------------------------------------------

        elif tag_name == "input" and tag_type in (
            "checkbox",
            "radio"
        ):
            option_value = str(tag.get("value") or "")
            affirmative = str(value).strip().lower() in {
                "true", "1", "yes", "on",
            }
            chosen = _same_text(option_value, value) or (
                affirmative and tag_type == "checkbox"
            )
            if tag_type == "radio":
                chosen = (
                    _same_text(option_value, value)
                    or _same_text(field.get("label"), value)
                    or _same_text(field.get("placeholder"), value)
                    or (affirmative and not option_value)
                )
                if field_id and affirmative:
                    chosen = True
            if not chosen:
                _skip(skipped, field, "option not found")
                continue
            if tag_type == "radio" and tag.get("name"):
                for sibling in soup.find_all(
                    "input",
                    attrs={"name": tag.get("name")},
                ):
                    if str(sibling.get("type") or "").lower() == "radio":
                        sibling.attrs.pop("checked", None)
            tag["checked"] = True

        # ------------------------------------------
        # NORMAL INPUT / TEXTAREA
        # ------------------------------------------

        elif tag_name == "textarea" or (
            tag_name == "input" and tag_type in SAFE_TEXT_TYPES
        ):
            current = tag.get_text(" ", strip=True) if tag_name == "textarea" else tag.get("value", "")
            if _same_text(current, value):
                _skip(skipped, field, "already shown")
                continue
            tag["value"] = str(value)

            if tag_name == "textarea":
                tag.clear()
                tag.append(str(value))

        else:
            _skip(skipped, field, "unsupported control")
            continue

        filled.append({
            "field": field_name or field_id,
            "profile_key": field.get("profile_key"),
            "value": value
        })

    return {
        "html": str(soup),
        "filled": filled,
        "skipped": skipped,
        "filled_count": len(filled),
        "skipped_count": len(skipped)
    }
