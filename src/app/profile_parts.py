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
    tokens = _tokens(_blob(field))
    if {"first", "name"} <= tokens:
        return "first"
    if {"middle", "name"} <= tokens:
        return "middle"
    if "surname" in tokens or {"last", "name"} <= tokens:
        return "last"
    if {"full", "name"} <= tokens:
        return "full"
    return ""


def _caption(field):
    if not isinstance(field, dict):
        return ""
    return " ".join(str(field.get("group") or "").split()).lower()


def person_key(field):
    """Whose saved name belongs in this box.

    The row caption decides. A Relation or Father row is never the applicant,
    even when the box itself only says FIRST NAME.
    """
    text = _caption(field) or _blob(field)
    if "mother" in text and "father" not in text and "applicant" not in text:
        return "mother_name"
    if any(word in text for word in ("father", "relation", "guardian", "spouse", "husband")):
        return "father_name"
    return "name"


def assigned_key(field, proposed):
    """Keep a model's key only when the row caption does not name someone else."""
    proposed = str(proposed or "").strip()
    if not isinstance(field, dict) or not _caption(field):
        return proposed
    names_a_person = name_piece(field) or proposed in {
        "name", "father_name", "mother_name", "guardian_name",
    }
    if not names_a_person:
        return proposed
    return person_key(field)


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
    hint = _blob(field)
    kind = str(field.get("type") or "").lower() if isinstance(field, dict) else ""
    if kind == "date" or "yyyy-mm-dd" in hint:
        return f"{year:04d}-{month:02d}-{day:02d}"
    if "dd/mm" in hint:
        return f"{day:02d}/{month:02d}/{year:04d}"
    if "dd-mm" in hint or "dd.mm" in hint:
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
    tokens = _tokens(text)
    if tokens & {"email", "pincode", "mobile", "phone", "tehsil", "taluka", "village"}:
        return ""
    if tokens & {"house", "door", "flat", "flatno"} or "flat no" in text or "door/flat" in text:
        return "house"
    if tokens & {"street", "locality"} or "police station" in text:
        return "street"
    if tokens & {"landmark", "location"}:
        return "location"
    return ""


def address_lines(value):
    return [part.strip(" -") for part in re.split(r"[,;\n|]+", str(value or "")) if part.strip(" -")]


def address_written(value, field):
    text = str(value or "").strip()
    parts = address_lines(text)
    slot = address_slot(field)
    if slot == "house":
        return parts[0] if len(parts) > 1 else ""
    if slot == "street":
        if len(parts) > 1:
            return parts[1]
        return parts[0] if parts else ""
    if slot == "location":
        if len(parts) > 2:
            return ", ".join(parts[2:])
        if len(parts) == 1:
            return parts[0]
        return ""
    return text


def written_value(key, value, field):
    """Return the saved piece that belongs in this box."""
    text = str(value or "").strip()
    if not text:
        return ""
    piece = name_piece(field)
    if key in {"name", "father_name", "mother_name", "guardian_name"} and piece:
        return name_parts(text).get(piece) or ""
    if key == "dob":
        return format_dob(text, field)
    if key == "mobile":
        return mobile_digits(text)
    if key == "address":
        return address_written(text, field)
    return text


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
        saved = str(profile.get("district") or "").strip()
        if not saved:
            return None
        return _ready("district", saved)

    if "gender" in hint or hint.strip() in {"sex"}:
        saved = str(profile.get("gender") or "").strip().lower()
        label = " ".join(str(field.get("label") or field.get("placeholder") or "").split()).lower()
        if saved and label in _GENDERS and (_GENDERS[label] == saved or saved.startswith(label)):
            return _ready("gender", str(field.get("label") or field.get("placeholder") or "").strip())
        if saved and "gender" in str(field.get("label") or "").lower():
            return _ready("gender", str(profile.get("gender") or "").strip())

    if "relation" in hint and "name" not in str(field.get("placeholder") or "").lower():
        options = field.get("options") if isinstance(field.get("options"), list) else []
        if str(profile.get("father_name") or "").strip():
            for option in options:
                label = str((option or {}).get("label") or "")
                if "father" in label.lower():
                    return _ready("father_name", label)
        return None

    tokens = _tokens(hint)
    if "pincode" in tokens or {"pin", "code"} <= tokens:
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
