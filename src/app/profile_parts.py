"""Turn one saved profile value into the piece a form box asks for.

The model may only name a profile key. Code cuts the saved name, date,
or district into the shape written on the box. It does not invent a value.
"""

import re


_GENDERS = {
    "male": "male",
    "female": "female",
    "transgender": "transgender",
    "other": "other",
}


def _words(value):
    return [part for part in str(value or "").split() if part]


def name_parts(value):
    parts = _words(value)
    full = " ".join(parts)
    if not parts:
        return {"first": "", "middle": "", "last": "", "full": ""}
    if len(parts) == 1:
        return {"first": parts[0], "middle": "", "last": "", "full": full}
    return {
        "first": parts[0],
        "middle": " ".join(parts[1:-1]),
        "last": parts[-1],
        "full": full,
    }


def _blob(field):
    if isinstance(field, str):
        return " ".join(field.split()).lower()
    if not isinstance(field, dict):
        return ""
    return " ".join([
        str(field.get("group") or ""),
        str(field.get("label") or ""),
        str(field.get("placeholder") or ""),
        str(field.get("id") or ""),
        str(field.get("name") or ""),
    ]).lower()


def _tokens(text):
    return set(re.split(r"[^a-z0-9]+", text))


def name_piece(field):
    from app.field_understanding import name_piece_of

    return name_piece_of(field)


def _caption(field):
    if not isinstance(field, dict):
        return ""
    return " ".join(str(field.get("group") or "").split()).lower()


_RELATIVES = (
    ("father", "father_name"),
    ("mother", "mother_name"),
    ("guardian", "guardian_name"),
)
_UNSETTLED_PERSON = re.compile(r"relation|relative|spouse|husband|\bwife\b")


def _relatives_in(text):
    return {key for word, key in _RELATIVES if re.search(rf"(?<!grand)(?<!step){word}", text)}


def _person_from(text):
    """(key, decided) for one piece of field context."""
    people = _relatives_in(text)
    if len(people) > 1 or (people and _UNSETTLED_PERSON.search(text)):
        return "", True
    if people:
        return people.pop(), True
    if _UNSETTLED_PERSON.search(text):
        return "", False
    if "applicant" in text:
        return "name", True
    return "", False


def person_key(field):
    """Whose saved name belongs in this box, or empty when the form must ask.

    Father, mother, or guardian is used only when the box, its row caption,
    or the relation chosen in its own row says so. A Relation, spouse, or
    husband row with nothing chosen is never guessed.
    """
    from app.field_understanding import understand_field

    box = field if isinstance(field, dict) else {"label": field}
    understood = understand_field(box)
    if isinstance(field, dict):
        field["shared_understanding"] = understood
    if understood.get("concept") == "person_name":
        return understood.get("profile_key") or ""
    if understood.get("decides"):
        return ""
    return "name"


def assigned_key(field, proposed, profile=None):
    """Keep a model's key only when the shared reading confirms it."""
    from app.field_understanding import understand_field

    proposed = str(proposed or "").strip()
    understood = understand_field(field, model_hint=proposed, profile=profile)
    if isinstance(field, dict):
        field["shared_understanding"] = understood
    if understood.get("decides"):
        if understood.get("ambiguous") or not understood.get("profile_key"):
            return ""
        return understood.get("profile_key") or ""
    if proposed in {"name", "father_name", "mother_name", "guardian_name", "dob", "address", "category"}:
        return ""
    return proposed


def _date_numbers(value):
    text = str(value or "").strip()
    match = re.fullmatch(r"(\d{4})[-/.](\d{1,2})[-/.](\d{1,2})", text)
    if match:
        year, month, day = (int(part) for part in match.groups())
        return year, month, day
    match = re.fullmatch(r"(\d{1,2})[-/.](\d{1,2})[-/.](\d{4})", text)
    if match:
        day, month, year = (int(part) for part in match.groups())
        return year, month, day
    return None


def format_dob(value, field):
    numbers = _date_numbers(value)
    if numbers is None:
        return str(value or "").strip()
    year, month, day = numbers
    if not (1 <= month <= 12 and 1 <= day <= 31 and 1900 <= year <= 2100):
        return str(value or "").strip()
    placeholder = ""
    pattern = ""
    kind = ""
    compact = ""
    if isinstance(field, dict):
        placeholder = str(field.get("placeholder") or "")
        pattern = str(field.get("pattern") or "")
        kind = str(field.get("type") or "").lower()
        compact = re.sub(
            r"[^a-z0-9]",
            "",
            f"{field.get('id') or ''}{field.get('name') or ''}".casefold(),
        )
    shape = f"{placeholder} {pattern} {kind}".casefold()
    if kind == "date" or "yyyy-mm-dd" in shape:
        return f"{year:04d}-{month:02d}-{day:02d}"
    if "dd/mm" in shape:
        return f"{day:02d}/{month:02d}/{year:04d}"
    if "dd-mm" in shape or "dd.mm" in shape:
        return f"{day:02d}-{month:02d}-{year:04d}"
    # A box whose own id is dateOfBirth, with no placeholder, uses day-month-year.
    if "dateofbirth" in compact:
        return f"{day:02d}-{month:02d}-{year:04d}"
    return str(value or "").strip()


def mobile_digits(value):
    digits = re.sub(r"\D", "", str(value or ""))
    if len(digits) == 12 and digits.startswith("91"):
        digits = digits[2:]
    if len(digits) == 11 and digits.startswith("0"):
        digits = digits[1:]
    return digits or str(value or "").strip()


def fold_token(value):
    text = " ".join(str(value or "").split()).casefold()
    return re.sub(r"(.)\1+", r"\1", text, flags=re.IGNORECASE)


def _own(field):
    if isinstance(field, str):
        return field.lower()
    if not isinstance(field, dict):
        return ""
    return " ".join([
        str(field.get("label") or ""),
        str(field.get("placeholder") or ""),
        str(field.get("name") or ""),
        str(field.get("id") or ""),
        str(field.get("group") or ""),
    ]).lower()


def address_slot(field):
    """Which line of one saved address this box is, or empty for a whole address."""
    text = _own(field)
    compact = text.replace(" ", "")
    tokens = _tokens(text)
    if tokens & {"email", "pincode", "mobile", "phone", "tehsil", "taluka", "village"}:
        return ""
    if (
        tokens & {"house", "door", "flat", "flatno", "houseno"}
        or "flat no" in text
        or "door/flat" in text
        or "houseno" in compact
        or "house" in compact
    ):
        return "house"
    if tokens & {"street", "locality"} or "police station" in text or "street" in compact:
        return "street"
    if tokens & {"landmark", "location"} or "location" in compact:
        return "location"
    return ""


def address_lines(value):
    return [part.strip(" -") for part in re.split(r"[,;\n|]+", str(value or "")) if part.strip(" -")]


def address_written(value, field):
    text = str(value or "").strip()
    parts = address_lines(text)
    slot = address_slot(field)
    if slot == "location":
        return text
    if slot == "house" and len(parts) >= 2:
        return parts[0]
    if slot == "street" and len(parts) >= 2:
        return parts[1]
    if slot in {"house", "street"}:
        # One freeform line is not split into house and street.
        return ""
    return text


def age_years(value):
    """Whole years from a saved DOB, or empty when the date is unreadable."""
    numbers = _date_numbers(value)
    if numbers is None:
        return ""
    year, month, day = numbers
    from datetime import date

    try:
        born = date(year, month, day)
    except ValueError:
        return ""
    today = date.today()
    years = today.year - born.year - ((today.month, today.day) < (born.month, born.day))
    if years < 0 or years > 120:
        return ""
    return str(years)


def written_value(key, value, field):
    """Return the saved piece that belongs in this box."""
    from app.fill_semantics import accept_fill_value

    text = str(value or "").strip()
    if not text:
        return ""
    piece = name_piece(field)
    if isinstance(field, dict):
        shared = field.get("shared_understanding") if isinstance(field.get("shared_understanding"), dict) else {}
        piece = piece or str(shared.get("name_piece") or "").strip()
    candidate = text
    if key in {
        "name", "father_name", "mother_name", "guardian_name",
        "representative_name", "aadhaar_name",
    } and piece:
        candidate = name_parts(text).get(piece) or ""
    # Sarathi relationType asks Father/Mother/Guardian, not the relative's name.
    elif key == "father_name":
        hint = _blob(field).replace(" ", "")
        if "relationtype" in hint or hint in {"relation", "relationtype"}:
            candidate = "Father"
    elif key == "mother_name":
        hint = _blob(field).replace(" ", "")
        if "relationtype" in hint or hint in {"relation", "relationtype"}:
            candidate = "Mother"
    elif key == "dob":
        hint = _blob(field)
        field_id = str(field.get("id") or "").casefold() if isinstance(field, dict) else ""
        # Sarathi age box is labeled/id'd "age" but stores years from DOB.
        if field_id == "age" or hint.strip() in {"age", "years"} or re.search(r"(^| )age( |$)", hint):
            candidate = age_years(text)
        else:
            candidate = format_dob(text, field)
    elif key == "gender":
        label = ""
        options = []
        if isinstance(field, dict):
            label = " ".join(str(field.get("label") or field.get("placeholder") or "").split())
            options = field.get("options") or []
        else:
            label = " ".join(str(field or "").split())
        folded = text.casefold()
        if label.casefold() in _GENDERS and (
            _GENDERS[label.casefold()] == folded or folded.startswith(label.casefold())
        ):
            candidate = label
        else:
            matched = ""
            for option in options:
                opt = option.get("label") if isinstance(option, dict) else option
                opt = " ".join(str(opt or "").split())
                if opt and opt.casefold() == folded:
                    matched = opt
                    break
            if matched:
                candidate = matched
            else:
                # Keep canonical lowercase so radio values like value="female" match.
                candidate = _GENDERS.get(folded) or folded or text
    elif key == "mobile":
        candidate = mobile_digits(text)
    elif key == "address":
        candidate = address_written(text, field)
    elif key == "pincode":
        candidate = re.sub(r"\D", "", text)
    ok, _reason = accept_fill_value(key, candidate, field)
    if not ok:
        return ""
    return candidate


def suggest(field, profile):
    """Match a box whose label is a piece of a saved profile value."""
    if not isinstance(field, dict) or not isinstance(profile, dict):
        return None
    piece = name_piece(field)
    if piece:
        key = person_key(field)
        saved = str(profile.get(key) or "").strip()
        if not saved:
            return None
        value = name_parts(saved).get(piece) or ""
        if not value:
            return None
        return _ready(key, value)

    hint = _blob(field)
    if any(phrase in hint for phrase in ("date of birth", "birth date", "dd-mm", "dd/mm")) or hint.strip() in {"dob"}:
        saved = str(profile.get("dob") or "").strip()
        if not saved:
            return None
        return _ready("dob", format_dob(saved, field))

    if "rto" in hint or "regional transport" in hint:
        return None

    if "gender" in hint or hint.strip() in {"sex"}:
        saved = str(profile.get("gender") or "").strip().lower()
        label = " ".join(str(field.get("label") or field.get("placeholder") or "").split()).lower()
        if saved and label in _GENDERS and (_GENDERS[label] == saved or saved.startswith(label)):
            return _ready("gender", str(field.get("label") or field.get("placeholder") or "").strip())
        if saved and "gender" in str(field.get("label") or "").lower():
            return _ready("gender", str(profile.get("gender") or "").strip())

    if "relation" in hint and "name" not in str(field.get("placeholder") or "").lower():
        return None

    tokens = _tokens(hint)
    if (
        tokens & {"pincode", "zip", "zipcode", "postcode"}
        or {"pin", "code"} <= tokens
        or {"postal", "code"} <= tokens
        or {"post", "code"} <= tokens
    ):
        saved = str(profile.get("pincode") or "").strip()
        if saved:
            return _ready("pincode", saved)

    if address_slot(field):
        saved = str(profile.get("address") or "").strip()
        piece = address_written(saved, field) if saved else ""
        if piece:
            return _ready("address", piece)
    return None


def _ready(key, value):
    return {
        "profile_key": key,
        "profile_value": value,
        "matched": True,
        "match_confidence": "high",
    }
