"""Compare a vacancy only with explicit structured criteria.

Free-text eligibility is not parsed and is never treated as an official
pass or fail. A mandatory failure is NOT_MET even when another fact is
missing. Missing or unclear criteria stay unknown. Address is not domicile.
"""

from datetime import date


_QUALIFICATION_FIELDS = (
    "graduation_degree",
    "post_graduation_degree",
    "diploma_name",
    "other_qualification",
)
_LEVELS = {
    "10th": {
        "present": ("tenth_passing_year", "tenth_marks", "tenth_percentage"),
        "percentage": "tenth_percentage",
        "degree": "",
    },
    "12th": {
        "present": ("twelfth_passing_year", "twelfth_marks", "twelfth_percentage"),
        "percentage": "twelfth_percentage",
        "degree": "",
    },
    "diploma": {
        "present": ("diploma_name",),
        "percentage": "diploma_percentage",
        "degree": "diploma_name",
    },
    "graduate": {
        "present": ("graduation_degree",),
        "percentage": "graduation_percentage",
        "degree": "graduation_degree",
    },
    "postgraduate": {
        "present": ("post_graduation_degree",),
        "percentage": "post_graduation_percentage",
        "degree": "post_graduation_degree",
    },
    "technical": {
        "present": ("other_qualification",),
        "percentage": "",
        "degree": "other_qualification",
    },
}
_LABELS = {
    "met": "Eligible",
    "not_met": "Not Eligible",
    "unknown": "Information Required",
}


def _clean(value):
    return str(value or "").strip()


def _detail(field, status, reason, required="", actual="", missing="", source="", relaxation=""):
    return {
        "field": field,
        "status": status,
        "reason": reason,
        "required": required,
        "actual": actual,
        "missing": missing,
        "source": source,
        "relaxation": relaxation,
    }


def _result(checks, details, reason):
    if any(item["status"] == "not_met" for item in checks):
        status = "not_met"
    elif not checks or any(item["status"] == "unknown" for item in checks):
        status = "unknown"
    else:
        status = "met"
    return {
        "status": status,
        "label": _LABELS[status],
        "checks": checks,
        "details": details,
        "missing": [item["missing"] for item in details if item.get("missing")],
        "reason": reason,
    }


def _completed_years(dob, reference):
    try:
        born = date.fromisoformat(_clean(dob))
        when = date.fromisoformat(_clean(reference))
    except ValueError:
        return None
    if when < born:
        return None
    return when.year - born.year - ((when.month, when.day) < (born.month, born.day))


def _number(value):
    text = _clean(value)
    if not text or not text.isdigit():
        return None
    return int(text)


def _whole(value):
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        return None
    return value


def _decimal(value):
    text = _clean(value)
    if not text or text.count(".") > 1:
        return None
    parts = text.split(".")
    if not parts or any(not part.isdigit() for part in parts if part != ""):
        return None
    if any(part == "" for part in parts):
        return None
    return float(text)


def _same(left, right):
    return _clean(left).casefold() == _clean(right).casefold()


def _category_key(value):
    """Fold spelling only. OBC and OBC-NCL stay different categories."""
    text = _clean(value).casefold().replace("_", " ").replace("-", " ")
    text = text.replace("(", " ").replace(")", " ")
    text = " ".join(text.split())
    if not text:
        return ""
    if "obc" in text.split():
        if "ncl" in text.split() or "non creamy" in text:
            return "obc-ncl"
        if text in {"obc", "other backward class", "other backward classes"}:
            return "obc"
    folded = {
        "sc": "sc",
        "scheduled caste": "sc",
        "st": "st",
        "scheduled tribe": "st",
        "ur": "ur",
        "unreserved": "ur",
        "ews": "ews",
        "pwbd": "pwbd",
    }
    return folded.get(text, text)


def _age_relation(rule_category, profile_category):
    left = _category_key(rule_category)
    right = _category_key(profile_category)
    if left and left == right:
        return "match"
    if {left, right} == {"obc", "obc-ncl"}:
        return "ambiguous"
    return "different"


def _profile_grounds(profile):
    if not isinstance(profile, dict):
        return None
    raw = profile.get("relaxation_grounds")
    if isinstance(raw, list):
        return raw
    return None


def _age_against(years, low, high, category, rules, grounds=None):
    """Apply one explicit age window.

    Several matching grounds use the largest stated relaxation, never their sum.
    OBC and OBC-NCL do not satisfy each other.
    """
    if (low is None or years >= low) and (high is None or years <= high):
        return "met", ""
    if not isinstance(rules, list):
        return ("unknown" if rules else "not_met"), ""
    if grounds is None:
        labels = [category] if _clean(category) else []
    else:
        labels = [_clean(item) for item in grounds if _clean(item)]
        if _clean(category):
            labels.append(category)
    if not labels:
        return ("unknown" if rules else "not_met"), ""
    matched = []
    ambiguous = False
    for rule in rules:
        if not isinstance(rule, dict):
            return "unknown", ""
        if _whole(rule.get("years")) is None:
            return "unknown", ""
        relation = "different"
        for label in labels:
            current = _age_relation(rule.get("category"), label)
            if current == "match":
                relation = "match"
                break
            if current == "ambiguous":
                relation = "ambiguous"
        if relation == "match":
            matched.append(rule)
        elif relation == "ambiguous":
            ambiguous = True
    if not matched:
        if ambiguous:
            return "unknown", ""
        return "not_met", ""
    winner = max(matched, key=lambda rule: rule.get("years"))
    extra = winner.get("years")
    if low is not None and years < low:
        return "not_met", ""
    if high is not None and years > high + extra:
        if ambiguous:
            return "unknown", ""
        return "not_met", ""
    if len(matched) == 1:
        note = "{0} {1} years".format(_clean(winner.get("category")), extra)
    else:
        note = "maximum {0} {1} years".format(_clean(winner.get("category")), extra)
    return "met", note


def _age_status(vacancy, profile):
    low = _number(vacancy.get("minimum_age"))
    high = _number(vacancy.get("maximum_age"))
    if low is None and high is None:
        return None
    years = _completed_years(profile.get("dob"), vacancy.get("application_end"))
    if years is None:
        return "unknown"
    status, _applied = _age_against(
        years, low, high, _clean(profile.get("category")), vacancy.get("age_relaxation"),
        _profile_grounds(profile),
    )
    return status


def _age_detail(vacancy, profile, status):
    cutoff = _clean(vacancy.get("application_end"))
    years = _completed_years(profile.get("dob"), cutoff)
    _status, applied = (status, "")
    if years is not None:
        _status, applied = _age_against(
            years,
            _number(vacancy.get("minimum_age")),
            _number(vacancy.get("maximum_age")),
            _clean(profile.get("category")),
            vacancy.get("age_relaxation"),
            _profile_grounds(profile),
        )
    missing = ""
    if not _clean(profile.get("dob")):
        missing = "date of birth"
    elif not cutoff:
        missing = "cut-off date"
    elif years is None:
        missing = "date of birth"
    elif status == "unknown" and not _clean(profile.get("category")):
        missing = "category"
    return _detail(
        "age",
        status,
        "age is calculated on the recruitment cut-off date",
        "minimum {0}; maximum {1}; cut-off {2}".format(
            vacancy.get("minimum_age") or "",
            vacancy.get("maximum_age") or "",
            cutoff,
        ),
        "" if years is None else str(years),
        missing,
        "vacancy.application_end",
        applied,
    )


def _qualification_status(vacancy, profile):
    wanted = _clean(vacancy.get("qualification"))
    if not wanted:
        return None
    present = [
        _clean(profile.get(field))
        for field in _QUALIFICATION_FIELDS
        if _clean(profile.get(field))
    ]
    if not present:
        return "unknown"
    if any(item.casefold() == wanted.casefold() for item in present):
        return "met"
    return "not_met"


def _structured_result(vacancy, profile):
    checks = []
    details = []
    age = _age_status(vacancy, profile)
    if age is not None:
        checks.append({"field": "age", "status": age})
        details.append(_age_detail(vacancy, profile, age))
    qualification = _qualification_status(vacancy, profile)
    if qualification is not None:
        wanted = _clean(vacancy.get("qualification"))
        present = [
            _clean(profile.get(field))
            for field in _QUALIFICATION_FIELDS
            if _clean(profile.get(field))
        ]
        details.append(_detail(
            "qualification",
            qualification,
            "the named qualification must match a verified education field exactly",
            wanted,
            ", ".join(present),
            "" if present else "qualification",
            "vacancy.qualification",
        ))
        checks.append({"field": "qualification", "status": qualification})
    if not checks:
        return {
            "status": "unknown",
            "label": _LABELS["unknown"],
            "checks": [],
            "details": [],
            "missing": [],
            "reason": "no explicit criteria; free-text eligibility is not a rule",
        }
    return _result(checks, details, "compared only with explicit criteria")


def _equals_check(rule, profile):
    field = _clean(rule.get("field"))
    actual = profile.get(field)
    if actual is None or _clean(actual) == "":
        return (
            {"field": field, "status": "unknown"},
            _detail(field, "unknown", "the verified value is missing", _clean(rule.get("equals")), "", field, "criterion.equals"),
        )
    expected = _clean(rule.get("equals"))
    status = "met" if _clean(actual).casefold() == expected.casefold() else "not_met"
    return (
        {"field": field, "status": status},
        _detail(field, status, "the verified value must match the rule exactly", expected, _clean(actual), "", "criterion.equals"),
    )


def _criterion_age(rule, profile):
    low = rule.get("minimum") if "minimum" in rule else None
    high = rule.get("maximum") if "maximum" in rule else None
    if low is not None and _whole(low) is None:
        return None
    if high is not None and _whole(high) is None:
        return None
    if low is None and high is None:
        return None
    if low is not None and high is not None and low > high:
        return None
    cutoff = _clean(rule.get("cutoff"))
    if not cutoff:
        return (
            {"field": "age", "status": "unknown"},
            _detail("age", "unknown", "the recruitment cut-off date is missing", "", "", "cut-off date", "criterion.age"),
        )
    years = _completed_years(profile.get("dob"), cutoff)
    if years is None:
        return (
            {"field": "age", "status": "unknown"},
            _detail("age", "unknown", "age cannot be calculated", "cut-off {0}".format(cutoff), "", "date of birth", "criterion.age"),
        )
    status, applied = _age_against(
        years, low, high, _clean(profile.get("category")), rule.get("relaxation") or [],
        _profile_grounds(profile),
    )
    missing = ""
    if status == "unknown" and not _clean(profile.get("category")):
        missing = "category"
    return (
        {"field": "age", "status": status},
        _detail(
            "age",
            status,
            "age is calculated on the recruitment cut-off date",
            "minimum {0}; maximum {1}; cut-off {2}".format(low if low is not None else "", high if high is not None else "", cutoff),
            str(years),
            missing,
            "criterion.age",
            applied,
        ),
    )


def _one_qualification(option, profile):
    if not isinstance(option, dict):
        return None
    level = _clean(option.get("level")).casefold()
    spec = _LEVELS.get(level)
    if spec is None:
        return None
    degree = _clean(option.get("degree"))
    subject = _clean(option.get("subject"))
    percent = option.get("minimum_percentage")
    if percent is not None and _whole(percent) is None:
        return None
    present = [_clean(profile.get(field)) for field in spec["present"] if _clean(profile.get(field))]
    degree_field = spec["degree"]
    recorded = _clean(profile.get(degree_field)) if degree_field else ""
    if degree:
        if not recorded:
            return "unknown", "degree", recorded
        if recorded.casefold() != degree.casefold():
            return "not_met", "", recorded
    elif not present:
        return "unknown", level, ""
    if subject:
        actual_subject = _clean(profile.get("qualification_subject"))
        if not actual_subject:
            return "unknown", "subject", ""
        if actual_subject.casefold() != subject.casefold():
            return "not_met", "", actual_subject
    if percent is not None:
        column = spec["percentage"]
        if not column:
            return "unknown", "percentage", ""
        actual_percent = _decimal(profile.get(column))
        if actual_percent is None:
            return "unknown", "percentage", ""
        if actual_percent < percent:
            return "not_met", "", str(actual_percent)
    shown = recorded or ", ".join(present)
    return "met", "", shown


def _criterion_qualification(rule, profile):
    options = rule.get("options")
    if options is None:
        options = [rule]
    if not isinstance(options, list) or not options:
        return None
    logic = _clean(rule.get("logic") or ("any" if len(options) > 1 else "all")).casefold()
    if logic not in {"all", "any"}:
        return None
    pieces = []
    for option in options:
        piece = _one_qualification(option, profile)
        if piece is None:
            return None
        pieces.append(piece)
    statuses = [item[0] for item in pieces]
    if logic == "any":
        if any(item == "met" for item in statuses):
            status = "met"
        elif any(item == "unknown" for item in statuses):
            status = "unknown"
        else:
            status = "not_met"
    else:
        if any(item == "not_met" for item in statuses):
            status = "not_met"
        elif any(item == "unknown" for item in statuses):
            status = "unknown"
        else:
            status = "met"
    missing = ""
    if status == "unknown":
        missing = next((item[1] for item in pieces if item[0] == "unknown" and item[1]), "qualification")
    actual = next((item[2] for item in pieces if item[2]), "")
    required = logic + " " + ", ".join(_clean(option.get("level")) for option in options if isinstance(option, dict))
    return (
        {"field": "qualification", "status": status},
        _detail("qualification", status, "education is compared only with the explicit rule", required, actual, missing, "criterion.qualification"),
    )


def _allowed_check(field, allowed, profile, source):
    if not isinstance(allowed, list) or not allowed or any(not _clean(item) for item in allowed):
        return None
    actual = _clean(profile.get(field))
    if not actual:
        return (
            {"field": field, "status": "unknown"},
            _detail(field, "unknown", "the verified value is missing", ", ".join(_clean(item) for item in allowed), "", field, source),
        )
    status = "met" if any(_same(actual, item) for item in allowed) else "not_met"
    return (
        {"field": field, "status": status},
        _detail(field, status, "the verified value must be one of the named values", ", ".join(_clean(item) for item in allowed), actual, "", source),
    )


def _criterion_experience(rule, profile):
    years = rule.get("minimum_years")
    if _whole(years) is None:
        return None
    field_name = _clean(rule.get("field_name"))
    actual_years = profile.get("experience_years")
    if isinstance(actual_years, bool):
        actual_years = None
    if isinstance(actual_years, int):
        number = actual_years
    else:
        number = _number(actual_years)
    if number is None:
        return (
            {"field": "experience", "status": "unknown"},
            _detail("experience", "unknown", "verified experience was not found", "{0} years".format(years), "", "experience", "criterion.experience"),
        )
    if field_name:
        actual_field = _clean(profile.get("experience_field"))
        if not actual_field:
            return (
                {"field": "experience", "status": "unknown"},
                _detail("experience", "unknown", "the experience field is missing", field_name, str(number), "experience field", "criterion.experience"),
            )
        if not _same(actual_field, field_name):
            return (
                {"field": "experience", "status": "not_met"},
                _detail("experience", "not_met", "the experience field does not match", field_name, actual_field, "", "criterion.experience"),
            )
    status = "met" if number >= years else "not_met"
    return (
        {"field": "experience", "status": status},
        _detail("experience", status, "experience years are compared with the explicit minimum", str(years), str(number), "", "criterion.experience"),
    )


def _criterion_certification(rule, profile):
    wanted = _clean(rule.get("name") or rule.get("equals"))
    if not wanted:
        return None
    raw = profile.get("certifications", None)
    if raw is None or raw == "" or raw == []:
        return (
            {"field": "certification", "status": "unknown"},
            _detail("certification", "unknown", "no verified certification was found", wanted, "", "certification", "criterion.certification"),
        )
    if isinstance(raw, str):
        values = [_clean(raw)]
    elif isinstance(raw, list):
        values = [_clean(item) for item in raw if _clean(item)]
    else:
        return None
    if not values:
        return (
            {"field": "certification", "status": "unknown"},
            _detail("certification", "unknown", "no verified certification was found", wanted, "", "certification", "criterion.certification"),
        )
    status = "met" if any(_same(item, wanted) for item in values) else "not_met"
    return (
        {"field": "certification", "status": status},
        _detail("certification", status, "the certification must match the named certificate", wanted, ", ".join(values), "", "criterion.certification"),
    )


def _criterion_domicile(rule, profile):
    if "equals" in rule:
        return _equals_check(rule, profile)
    return None


def _evaluate_rule(rule, profile, depth=0):
    if depth > 2 or not isinstance(rule, dict) or not _clean(rule.get("field")):
        return None
    field = _clean(rule.get("field"))
    if field == "group":
        nested = rule.get("rules")
        logic = _clean(rule.get("logic")).casefold()
        if logic not in {"all", "any"} or not isinstance(nested, list) or not nested:
            return None
        children = [_evaluate_rule(item, profile, depth + 1) for item in nested]
        if any(item is None for item in children):
            return None
        statuses = [item[0]["status"] for item in children]
        if logic == "any":
            status = "met" if "met" in statuses else ("unknown" if "unknown" in statuses else "not_met")
        else:
            status = "not_met" if "not_met" in statuses else ("unknown" if "unknown" in statuses else "met")
        return (
            {"field": "group", "status": status},
            _detail("group", status, "combined explicit rules use {0}".format(logic), logic, "", "", "criterion.group"),
        )
    if "equals" in rule and field != "qualification":
        if field == "domicile":
            saved = dict(profile)
            saved["domicile"] = profile.get("domicile", profile.get("domicile_state"))
            if _clean(profile.get("domicile")) == "" and _clean(profile.get("domicile_state")) == "":
                saved["domicile"] = ""
            return _equals_check({"field": "domicile", "equals": rule.get("equals")}, saved)
        return _equals_check(rule, profile)
    if field == "age":
        return _criterion_age(rule, profile)
    if field == "qualification":
        return _criterion_qualification(rule, profile)
    if field == "category" and "allowed" in rule:
        return _allowed_check("category", rule.get("allowed"), profile, "criterion.category")
    if field == "gender" and "allowed" in rule:
        return _allowed_check("gender", rule.get("allowed"), profile, "criterion.gender")
    if field == "experience":
        return _criterion_experience(rule, profile)
    if field == "certification":
        return _criterion_certification(rule, profile)
    if field == "domicile":
        return _criterion_domicile(rule, profile)
    return None


def assess_eligibility(vacancy, verified_profile):
    if not isinstance(vacancy, dict):
        return _result([], [], "vacancy is missing")

    criteria = vacancy.get("criteria")
    if not isinstance(criteria, list) or not criteria:
        if not isinstance(verified_profile, dict):
            return _result([], [], "verified profile is missing")
        return _structured_result(vacancy, verified_profile)

    if not isinstance(verified_profile, dict):
        return _result([], [], "verified profile is missing")

    checks = []
    details = []
    for rule in criteria:
        if not isinstance(rule, dict) or not _clean(rule.get("field")):
            return _result([], [], "a criterion is not explicit")
        if "equals" not in rule and _clean(rule.get("field")) not in {
            "age", "qualification", "category", "gender", "experience",
            "certification", "domicile", "group",
        }:
            return _result([], [], "a criterion is not explicit")
        evaluated = _evaluate_rule(rule, verified_profile)
        if evaluated is None:
            return _result([], [], "a criterion is not explicit")
        check, detail = evaluated
        checks.append(check)
        details.append(detail)
    return _result(checks, details, "compared only with explicit criteria")
