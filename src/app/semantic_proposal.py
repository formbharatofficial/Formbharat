"""Semantic proposals for labels the shared reader does not already know.

A proposal may name a profile key. It cannot type, click, or submit.
The default caller does not contact a model. Tests pass a fake response.
"""

import json
import re


ALLOWED_KEYS = (
    "name",
    "father_name",
    "mother_name",
    "guardian_name",
    "dob",
    "address",
    "category",
    "state",
    "district",
)
_RELATIVE_KEYS = {"father_name", "mother_name", "guardian_name"}
_AMBIGUOUS_PHRASES = (
    "named adult",
    "household adult",
    "origin household",
    "household",
)
_NAME_TOKENS = {"name", "naam", "nam"}
_ALTERNATE_NAME_CUES = {
    "preferred",
    "calling",
    "display",
    "nickname",
    "nick",
    "alias",
    "familiar",
    "called",
}
_ALTERNATE_NAME_PHRASES = (
    "nick name",
    "also known",
    "known as",
    "pet name",
    "screen name",
    "goes by",
    "go by",
    "to be called",
)
_PROTECTED_WORDS = (
    "otp", "captcha", "password", "passcode", "cvv", "upi",
    "payment", "pay now", "submit",
)
_CONTEXT_KEYS = ("label", "placeholder", "aria_label", "legend", "group", "id", "name")
PAGE_PURPOSES = (
    "existing_number",
    "new_registration",
    "login",
    "application",
    "unknown",
)
_BOARD_KEYS = ("board", "registration_board", "board_id", "selected_board")
_SECRET_KEYS = (
    "registration_number", "otr", "otr_number", "password", "otp",
    "captcha", "aadhaar", "aadhar", "secret", "value", "token",
)
_LOGIN_CUES = ("login", "log in", "sign in", "sign-in")
_NEW_CUES = (
    "new registration", "register now", "create account",
    "create an account", "नया पंजीकरण",
)
_DIGITS = re.compile(r"\d{4,}")


def model_not_called(prompt):
    """The normal path reaches this hook and does not make a network call."""
    return {"available": False, "reason": "model_not_called"}


def field_context(field):
    """The smallest label context. Profile values are not included."""
    source = field if isinstance(field, dict) else {}
    context = {}
    for key in _CONTEXT_KEYS:
        text = " ".join(str(source.get(key) or "").split())
        if text:
            context[key] = text
    return context


def _public_text(value):
    text = " ".join(str(value or "").split())
    return _DIGITS.sub("[digits]", text)[:500]


def build_prompt(field, page_context=None):
    """Ask for a concept only. Page text and saved numbers stay on the machine."""
    prompt = (
        "Classify one form field. Reply with one JSON object containing "
        "semantic_meaning, proposed_profile_key, proposed_concept, page_purpose, "
        "confidence, evidence, ask_reason, explanation, and clarification_required. "
        "confidence is high, medium, or low. "
        "proposed_profile_key is empty or one of: "
        + ", ".join(ALLOWED_KEYS)
        + ". proposed_concept may be registration_number. page_purpose is one of: "
        + ", ".join(PAGE_PURPOSES)
        + ". evidence must be copied from the field or page labels. "
        + "Do not return a board id, a registration number, a person's data, "
        + "a password, a click, or a submit action.\n"
        + "Field:\n"
        + json.dumps(field_context(field), ensure_ascii=False)
    )
    return prompt


def _context_text(field):
    return " ".join(field_context(field).values()).casefold()


def _explicit_relatives(text):
    found = set()
    if "father" in text:
        found.add("father_name")
    if "mother" in text:
        found.add("mother_name")
    if "guardian" in text:
        found.add("guardian_name")
    return found


def _caption_tokens(text):
    return re.findall(r"[a-z0-9]+", str(text or "").casefold())


def _alternate_name_label(text):
    """A calling, preferred, or display name is not the legal profile name."""
    tokens = _caption_tokens(text)
    folded = " ".join(tokens)
    if any(phrase in folded for phrase in _ALTERNATE_NAME_PHRASES):
        return True
    if "nickname" in tokens or "alias" in tokens:
        return True
    return bool(set(tokens) & _NAME_TOKENS and set(tokens) & _ALTERNATE_NAME_CUES)


def _consent_label(text):
    tokens = set(_caption_tokens(text))
    return bool(tokens & {"agree", "agreement", "consent", "terms", "declaration"})


_BIRTH_DATE = {"birth", "born", "dob", "janm", "janma", "janmadin"}
_OTHER_DATE = {
    "joining", "join", "appointment", "application", "applied",
    "issue", "issued", "expiry", "expire", "expiration",
    "interview", "admission", "retirement", "relieving",
}


def _other_date_label(text):
    """A joining, issue, or application date is not the date of birth."""
    tokens = set(_caption_tokens(text))
    if tokens & _BIRTH_DATE:
        return False
    return bool(tokens & _OTHER_DATE)


def _postal_label(text):
    """A ZIP or postal code is not the saved street address."""
    tokens = set(_caption_tokens(text))
    if tokens & {"zip", "zipcode", "pincode", "postcode"}:
        return True
    return ("code" in tokens) and bool(tokens & {"postal", "pin", "post"})


def _usage(raw):
    usage = {}
    if isinstance(raw, dict):
        usage = raw.get("usageMetadata") if isinstance(raw.get("usageMetadata"), dict) else {}
        if not usage and isinstance(raw.get("usage"), dict):
            usage = raw["usage"]
    def number(name):
        value = usage.get(name)
        return value if isinstance(value, int) else None
    return {
        "present": bool(usage),
        "prompt_tokens": number("promptTokenCount"),
        "candidate_tokens": number("candidatesTokenCount"),
        "thinking_tokens": number("thoughtsTokenCount"),
    }


def _record(field, status, validated, reason, profile_key="", meaning="", confidence="", usage=None, model_called=False, decision=None, trusted_board=""):
    record = {
        "field_id": str((field or {}).get("id") or (field or {}).get("label") or ""),
        "status": status,
        "validated": validated,
        "reason": reason,
        "profile_key": profile_key,
        "semantic_meaning": meaning,
        "confidence": confidence,
        "model_called": model_called,
        "usage": usage or {
            "present": False,
            "prompt_tokens": None,
            "candidate_tokens": None,
            "thinking_tokens": None,
        },
        "reading": {
            "decides": True,
            "ambiguous": False,
            "profile_key": profile_key,
            "reason": "validated semantic proposal",
        } if validated == "accept" and profile_key else None,
        "decision": decision,
    }
    if trusted_board:
        record["trusted_board"] = trusted_board
    return record


def _object_from_text(text):
    raw = str(text or "").strip()
    if raw.startswith("```"):
        raw = raw.strip("`")
        raw = raw.split("\n", 1)[-1]
    start = raw.find("{")
    end = raw.rfind("}")
    if start < 0 or end < start:
        raise ValueError("malformed proposal")
    parsed = json.loads(raw[start:end + 1])
    if not isinstance(parsed, dict):
        raise ValueError("malformed proposal")
    return parsed


def _registration_label(text):
    folded = str(text or "").casefold()
    if any(word in folded for word in (
        "otp", "captcha", "password", "passcode", "one time password",
        "one-time password", "payment", "pay now", "upi", "cvv",
    )):
        return False
    return any(cue in folded for cue in (
        "registration", "पंजीकरण", "otr", "candidate account", "candidate id",
        "उम्मीदवार", "अभ्यर्थी",
    ))


def _trusted_board(board_context):
    if not isinstance(board_context, dict) or board_context.get("state") != "board":
        return ""
    return str(board_context.get("board") or "")


def _haystack(field, page_context):
    page = _public_text((page_context or {}).get("page_text") if isinstance(page_context, dict) else "")
    return (_context_text(field) + " " + page.casefold()).strip()


def _proposal_selects_board_or_secret(proposal, field, page_context):
    if any(str(proposal.get(key) or "").strip() for key in _BOARD_KEYS + _SECRET_KEYS):
        return True
    raw = json.dumps(proposal, ensure_ascii=False)
    allowed = _haystack(field, page_context)
    for number in _DIGITS.findall(raw):
        if number not in allowed:
            return True
    return False


def _validate_registration(field, proposal, page_context, board_context):
    """Accept a registration interpretation as a decision. Never as a value to type."""
    meaning = str(proposal.get("semantic_meaning") or "")
    confidence = str(proposal.get("confidence") or "").strip().lower()
    purpose = str(proposal.get("page_purpose") or "").strip().lower()
    evidence = " ".join(str(proposal.get("evidence") or "").split())
    clarify = bool(proposal.get("clarification_required"))
    trusted = _trusted_board(board_context)
    label = _context_text(field)
    blob = f"{meaning} {purpose} {evidence}".casefold()
    if any(word in label or word in blob for word in _PROTECTED_WORDS):
        return _record(
            field, "rejected", "reject", "a protected field cannot be proposed",
            meaning="", confidence=confidence, trusted_board=trusted,
        )
    if _proposal_selects_board_or_secret(proposal, field, page_context):
        return _record(
            field, "rejected", "reject", "a proposal cannot choose a board or carry a secret",
            meaning="", confidence=confidence, trusted_board=trusted,
        )
    if any(word in blob or word in json.dumps(proposal).casefold() for word in ("click", "browser", "submit", "create account")):
        return _record(
            field, "rejected", "reject", "a proposal cannot control the browser",
            meaning="", confidence=confidence, trusted_board=trusted,
        )
    if clarify or confidence != "high":
        return _record(
            field, "needs_user", "ask", "confidence is not high enough to accept",
            meaning=meaning, confidence=confidence, trusted_board=trusted,
        )
    if purpose not in PAGE_PURPOSES:
        return _record(
            field, "rejected", "reject", "the page purpose is not supported",
            meaning=meaning, confidence=confidence, trusted_board=trusted,
        )
    if not evidence:
        return _record(
            field, "rejected", "reject", "the proposal did not quote the page",
            meaning=meaning, confidence=confidence, trusted_board=trusted,
        )
    if evidence.casefold() not in _haystack(field, page_context):
        return _record(
            field, "rejected", "reject", "the evidence is not on the page",
            meaning=meaning, confidence=confidence, trusted_board=trusted,
        )
    haystack = _haystack(field, page_context)
    label_text = _context_text(field)
    if purpose == "new_registration" or any(cue in haystack for cue in _NEW_CUES):
        return _record(
            field, "rejected", "reject", "this page is not an existing registration number",
            meaning=meaning, confidence=confidence, trusted_board=trusted,
        )
    if not _registration_label(label_text):
        return _record(
            field, "rejected", "reject", "the field is not a registration number",
            meaning=meaning, confidence=confidence, trusted_board=trusted,
        )
    if purpose not in {"existing_number", "login"}:
        if purpose in {"unknown", "application"}:
            return _record(
                field, "needs_user", "ask", "the page purpose is ambiguous",
                meaning=meaning, confidence=confidence, trusted_board=trusted,
            )
        return _record(
            field, "rejected", "reject", "the page purpose is not supported",
            meaning=meaning, confidence=confidence, trusted_board=trusted,
        )
    return _record(
        field,
        "accepted",
        "accept",
        "the registration field was interpreted and was not filled",
        meaning=meaning,
        confidence=confidence,
        trusted_board=trusted,
        decision={
            "concept": "registration_number",
            "page_purpose": purpose,
            "confidence": "high",
            "evidence": evidence,
            "ask_reason": "",
            "fill": False,
        },
    )


def validate_proposal(field, proposal, page_context=None, board_context=None):
    """Accept a key only when the label and the proposal agree."""
    if not isinstance(proposal, dict):
        return _record(field, "malformed", "ask", "the proposal was not understood")
    meaning = str(proposal.get("semantic_meaning") or "")
    key = str(proposal.get("proposed_profile_key") or "").strip()
    concept = str(proposal.get("proposed_concept") or "").strip()
    confidence = str(proposal.get("confidence") or "").strip().lower()
    explanation = str(proposal.get("explanation") or "")
    clarify = bool(proposal.get("clarification_required"))
    if concept == "registration_number" or key == "registration_number":
        if key not in {"", "registration_number"}:
            return _record(
                field, "rejected", "reject", "a registration field was mapped to a profile value",
                meaning="", confidence=confidence, trusted_board=_trusted_board(board_context),
            )
        return _validate_registration(field, proposal, page_context, board_context)
    blob = f"{meaning} {key} {explanation} {json.dumps(proposal)}".casefold()
    label = _context_text(field)
    if _proposal_selects_board_or_secret(proposal, field, page_context):
        return _record(field, "rejected", "reject", "a proposal cannot choose a board or carry a secret", meaning="", confidence=confidence)
    if any(word in label or word in blob for word in _PROTECTED_WORDS):
        return _record(field, "rejected", "reject", "a protected field cannot be proposed", meaning=meaning, confidence=confidence)
    if any(word in blob for word in ("click", "browser", "submit")):
        return _record(field, "rejected", "reject", "a proposal cannot control the browser", meaning=meaning, confidence=confidence)
    if clarify or confidence != "high":
        return _record(field, "needs_user", "ask", "confidence is not high enough to fill", meaning=meaning, confidence=confidence)
    if not key or key not in ALLOWED_KEYS:
        return _record(field, "needs_user", "ask", "no allowed profile key was proposed", meaning=meaning, confidence=confidence)
    visible = " ".join(
        str((field or {}).get(key) or "")
        for key in ("label", "aria_label", "placeholder", "legend", "group")
    )
    if _alternate_name_label(visible):
        return _record(
            field, "needs_user", "ask", "an alternate name needs confirmation",
            meaning=meaning, confidence=confidence,
        )
    if _postal_label(visible):
        return _record(
            field, "needs_user", "ask", "a postal code needs its own confirmed value",
            meaning=meaning, confidence=confidence,
        )
    if _consent_label(visible):
        return _record(
            field, "needs_user", "ask", "consent needs confirmation",
            meaning=meaning, confidence=confidence,
        )
    if key == "dob" and _other_date_label(visible):
        return _record(
            field, "needs_user", "ask", "another date needs its own confirmed value",
            meaning=meaning, confidence=confidence,
        )
    relatives = _explicit_relatives(label)
    described = _explicit_relatives(f"{meaning} {explanation}")
    ambiguous = any(phrase in label for phrase in _AMBIGUOUS_PHRASES) or len(relatives) > 1
    if key == "name" and (relatives or described or ambiguous):
        return _record(field, "rejected", "reject", "a relative field was mapped to the applicant", profile_key=key, meaning=meaning, confidence=confidence)
    if ambiguous:
        return _record(field, "needs_user", "ask", "the label does not identify one person", profile_key=key, meaning=meaning, confidence=confidence)
    if relatives and key in _RELATIVE_KEYS and key not in relatives:
        return _record(field, "rejected", "reject", "the relative does not match the label", profile_key=key, meaning=meaning, confidence=confidence)
    if not relatives and key in _RELATIVE_KEYS:
        return _record(field, "rejected", "reject", "a non-relative label was mapped to a parent or guardian", profile_key=key, meaning=meaning, confidence=confidence)
    return _record(field, "accepted", "accept", "the proposal matches an allowed profile key", profile_key=key, meaning=meaning, confidence=confidence)


def consider_unmapped(field, ask=None, page_context=None, board_context=None):
    """Ask the supplied caller about one unmapped field. Never opens the network itself."""
    caller = ask or model_not_called
    prompt = build_prompt(field, page_context=page_context)
    try:
        raw = caller(prompt)
    except TimeoutError:
        return _record(field, "timeout", "ask", "the model call timed out")
    except (OSError, ValueError, TypeError):
        return _record(field, "unavailable", "ask", "the model was unavailable")
    if isinstance(raw, dict) and raw.get("available") is False:
        reason = str(raw.get("reason") or "model_not_called")
        status = reason if reason in {
            "unavailable", "usage_missing", "token_limit", "request_limit",
        } else "not_called"
        return _record(field, status, "ask", reason, model_called=False)
    usage = _usage(raw)
    text = raw.get("text") if isinstance(raw, dict) and "text" in raw else raw
    try:
        proposal = _object_from_text(text)
    except (ValueError, TypeError, json.JSONDecodeError):
        record = _record(field, "malformed", "ask", "the model response was not valid JSON", usage=usage, model_called=True)
        return record
    record = validate_proposal(
        field,
        proposal,
        page_context=page_context,
        board_context=board_context,
    )
    record["usage"] = usage
    record["model_called"] = True
    return record
