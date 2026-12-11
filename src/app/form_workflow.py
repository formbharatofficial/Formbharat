"""Shared questions and multi-page steps for every supported form.

HTML fill and the live guide both call this module. Answers stay on the
application session. They are not written into the permanent profile.
A person, date, address kind, category, or identity number is taken only
from the shared field reading. Protected secrets are never requested.
"""

import json
import re
from datetime import date

from app.field_understanding import understand_field
from app.safety_controller import assess_progression, assess_safe_link_navigation
from app.semantic_proposal import consider_unmapped


MAX_PAGES = 6
MAX_OBSERVATIONS = 2
_PROTECTED_WORDS = (
    "otp", "captcha", "password", "passcode", "cvv", "upi",
    "one time", "one-time", "payment", "pay now", "pay fee",
)


class WorkflowSession:
    """Answers and page notes for one application, not the saved profile."""

    def __init__(self):
        self.answers = {}
        self.pages = []
        self.observations = {}
        self.attachment_consents = {}
        # AI-first loop memory: completed/failed/skipped action summaries (no PII values).
        self.action_log = []
        # Validated Gemini understand/plan results for this page (no PII values).
        self.last_ai_understanding = None
        self.last_ai_plan = None

    def grant_attachment(self, url, field, document_id, profile_id):
        """Remember one file consent for this page and field only."""
        key = self.field_key(url, field)
        self.attachment_consents[key] = {
            "document_id": document_id,
            "profile_id": profile_id,
            "url": str(url or ""),
            "field_key": key,
        }

    def attachment_consent(self, url, field, document_id, profile_id):
        item = self.attachment_consents.get(self.field_key(url, field))
        return bool(
            isinstance(item, dict)
            and item.get("url") == str(url or "")
            and item.get("document_id") == document_id
            and item.get("profile_id") == profile_id
        )

    def field_key(self, url, field):
        identity = str(
            (field or {}).get("id")
            or (field or {}).get("name")
            or (field or {}).get("label")
            or ""
        ).strip()
        return f"{url or ''}|{identity}"

    def accepted(self, key):
        item = self.answers.get(key)
        if not isinstance(item, dict) or item.get("status") != "accepted":
            return ""
        return str(item.get("value") or "")

    def remember_page(self, url, plan, identity=None):
        self.pages.append({
            "url": url or "",
            "completed": list(plan.get("completed") or []),
            "pending": [item.get("field_key") for item in plan.get("questions") or []],
            "stop": plan.get("stop") or "",
        })
        key = url or "" if identity is None else str(identity)
        self.observations[key] = self.observations.get(key, 0) + 1


def _text(field):
    if not isinstance(field, dict):
        return ""
    return " ".join(str(field.get(key) or "") for key in (
        "label", "placeholder", "aria_label", "id", "name", "group", "legend",
    )).lower()


_UNSET_VALUES = {
    "", "select", "--", "---", "----", "choose", "please select",
    "-- select --", "--select--", "select one", "-select-",
}
_PLACEHOLDER_PREFIXES = ("choose ", "select ", "please ")


def _consent_field(field):
    """A consent checkbox stays unchecked until this session accepts it."""
    if str((field or {}).get("type") or "").lower() != "checkbox":
        return False
    text = f" {_text(field)} "
    return any(f" {word} " in text for word in ("agree", "agreement", "consent", "terms", "declaration"))


def _ai_field_hint(session, field):
    """Return a validated AI profile_key hint for one field, or empty.

    Uses session.last_ai_understanding field_semantics only. Low-confidence
    or ask_user semantics never become automatic fills. Relative-person
    mismatches are left to understand_field's own gates.
    """
    if not isinstance(session, WorkflowSession) or not isinstance(field, dict):
        return ""
    packed = session.last_ai_understanding
    if not isinstance(packed, dict):
        return ""
    understanding = packed.get("understanding") if packed.get("ok") else None
    if not isinstance(understanding, dict):
        # Also accept a bare validated understanding dict.
        understanding = packed if packed.get("validated") or packed.get("field_semantics") else None
    if not isinstance(understanding, dict):
        return ""
    refs = []
    for key in ("id", "name", "label", "placeholder", "aria_label"):
        value = str(field.get(key) or "").strip()
        if value:
            refs.append(value.casefold())
    if not refs:
        return ""
    for item in understanding.get("field_semantics") or []:
        if not isinstance(item, dict):
            continue
        if item.get("ask_user"):
            continue
        conf = str(item.get("confidence") or "").casefold()
        if conf not in {"high", "medium"}:
            continue
        key = str(item.get("profile_key") or "").strip()
        if not key:
            continue
        ref = str(item.get("ref") or "").strip().casefold()
        if not ref:
            continue
        if any(ref == needle or ref in needle or needle in ref for needle in refs):
            return key
    return ""


def _protected_hit(field):
    """Which attribute made a field protected. Empty when the field is ordinary.

    The result names the attribute and the matched word. It never includes
    the field's value.
    """
    if not isinstance(field, dict):
        return ""
    if str(field.get("type") or "").lower() == "password":
        return "type:password"
    if _registration_number_field(_text(field)):
        return ""
    for word in _PROTECTED_WORDS:
        for key in ("label", "placeholder", "aria_label", "id", "name", "group", "legend"):
            if word in str(field.get(key) or "").lower():
                return f"{key}:{word}"
    return ""


def _field_trigger(field, hit):
    ident = " ".join(str((field or {}).get("id") or (field or {}).get("name") or "").split())[:40]
    label = " ".join(str(
        (field or {}).get("label") or (field or {}).get("placeholder") or ""
    ).split())[:40]
    return f"{hit} id={ident} label={label}"


def _protected(field):
    return bool(_protected_hit(field))


def _registration_number_field(text):
    """A registration label may contain 'one time'. A password or OTP may not."""
    folded = str(text or "").casefold()
    if any(word in folded for word in (
        "otp", "captcha", "password", "passcode", "one time password",
        "one-time password", "payment", "pay now", "pay fee", "upi", "cvv",
    )):
        return False
    return any(cue in folded for cue in (
        "registration", "पंजीकरण", "otr", "candidate account", "candidate id",
        "उम्मीदवार", "अभ्यर्थी",
    ))


def _options(field):
    options = field.get("options") if isinstance(field, dict) else None
    labels = []
    for option in options or []:
        if isinstance(option, dict):
            label = str(option.get("label") or option.get("value") or "").strip()
        else:
            label = str(option or "").strip()
        if label and label not in labels:
            labels.append(label)
    return labels


def _placeholder_option(label):
    """'Select' and 'Choose…' are prompts, not choices a clerk would pick."""
    folded = " ".join(str(label or "").split()).casefold()
    if not folded or folded in _UNSET_VALUES:
        return True
    return folded.startswith(_PLACEHOLDER_PREFIXES)


def _unique_option_label(saved, options):
    """The one real option a clerk would pick, or empty when the list is unsure.

    Exact text wins. Otherwise the saved words must appear once, as a whole
    word, inside a single option. Two matches stay blank so nothing is guessed.
    """
    text = " ".join(str(saved or "").split())
    if len(text) < 2:
        return ""
    real = [item for item in options or [] if item and not _placeholder_option(item)]
    exact = [item for item in real if item.casefold() == text.casefold()]
    if len(exact) == 1:
        return exact[0]
    if len(exact) > 1 or len(text) < 4:
        return ""
    pattern = re.compile(r"(?<!\w)" + re.escape(text) + r"(?!\w)", re.IGNORECASE)
    hits = [item for item in real if pattern.search(item)]
    if len(hits) == 1:
        return hits[0]
    return ""


_LEAVE_BLANK_IDS = {
    "rtoflag", "ekycrtoflag", "dldateofbirth", "lldateofbirth",
    "entercdlnumber", "enterllnumber", "dlno", "llno", "reflicencenumber",
    "identificationmarks1", "identificationmarks2", "idmark1", "idmark2",
    "bloodgroup", "cov", "vehicleclass", "classofvehicle",
}
_QUALIFICATION_IDS = {"eduqual", "qualification"}
_RTO_OFFICE_IDS = {"licencefromrto", "rto", "rtooffice"}
_LEAVE_BLANK_LABELS = (
    "identification mark", "blood group", "class of vehicle", "vehicle class",
)


def _portal_token(field):
    return re.sub(r"[^a-z0-9]", "", str((field or {}).get("id") or (field or {}).get("name") or "").casefold())


def _clerk_select(field, profile):
    """Fill one list a clerk can prove. Leave the rest blank instead of stopping.

    Qualification uses saved education text. An RTO office is chosen only when
    the saved district names exactly one option. Marks, blood group, vehicle
    class, and licence numbers stay empty.
    """
    if not isinstance(field, dict):
        return None
    token = _portal_token(field)
    label = " ".join(str(field.get("label") or "").split()).casefold()
    if token in _LEAVE_BLANK_IDS or any(phrase in label for phrase in _LEAVE_BLANK_LABELS):
        return "leave"
    kind = str(field.get("type") or field.get("kind") or "").lower()
    if kind not in {"select", "radio"}:
        return None
    options = _options(field)
    saved_profile = profile if isinstance(profile, dict) else {}
    if token in _QUALIFICATION_IDS or "qualification" in label or "educational qualification" in label:
        for key in ("other_qualification", "graduation_degree", "diploma_name"):
            saved = str(saved_profile.get(key) or "").strip()
            chosen = _unique_option_label(saved, options)
            if chosen:
                return {"profile_key": key, "value": chosen}
        return "leave"
    if token in _RTO_OFFICE_IDS or label in {"rto", "rto office", "licensing authority"}:
        saved = str(saved_profile.get("district") or "").strip()
        chosen = _unique_option_label(saved, options)
        if chosen:
            return {"profile_key": "district", "value": chosen}
        return "leave"
    return None


def _ask(field_key, kind, en, hi, profile_key=""):
    return {
        "field_key": field_key,
        "kind": kind,
        "profile_key": profile_key,
        "en": en,
        "hi": hi,
        "ask": True,
    }


def question_for(field, profile=None, documents=None, session=None, url="", reading=None):
    """One question, or nothing when the box can already be filled safely."""
    if not isinstance(field, dict):
        return None
    box = reading_field(field)
    store = session if isinstance(session, WorkflowSession) else WorkflowSession()
    key = store.field_key(url, box)
    label = str(box.get("label") or box.get("placeholder") or box.get("name") or "this field")
    if _protected(box):
        return {
            "field_key": key,
            "kind": "protected",
            "profile_key": "",
            "ask": False,
            "en": "",
            "hi": "",
            "reason": "protected information is not requested",
        }
    if _accepted_applies(store, key, box):
        return None
    if _consent_field(box):
        return _ask(
            key,
            "clarify",
            f'Confirm before checking "{label}". Consent is not assumed.',
            f'"{label}" को चुनने से पहले पुष्टि करें। सहमति मानकर नहीं चली जाएगी।',
        )
    understood = reading if isinstance(reading, dict) else understand_field(
        box, profile=profile, documents=documents
    )
    box["shared_understanding"] = understood
    saved = ""
    profile_key = str(understood.get("profile_key") or "")
    if profile_key and isinstance(profile, dict):
        saved = str(profile.get(profile_key) or "").strip()
    if understood.get("decides") and understood.get("ambiguous"):
        return _ask(
            key,
            "clarify",
            f'The field "{label}" is ambiguous. Whose detail is this? Do not guess.',
            f'"{label}" स्पष्ट नहीं है। यह किसका विवरण है? अनुमान न लगाएँ।',
        )
    if str(box.get("type") or "").lower() == "select" or box.get("kind") in {"select", "radio"}:
        options = _options(box)
        real = [item for item in options if not _placeholder_option(item)]
        if not real:
            # The list is still "Select". A clerk fills the parent field and looks again.
            if saved:
                return {
                    "field_key": key,
                    "kind": "cascade_wait",
                    "profile_key": profile_key,
                    "ask": False,
                    "en": "",
                    "hi": "",
                }
            return _ask(
                key,
                "dynamic",
                f'No choices are available yet for "{label}". Choose one after the list appears, or type the value for this application only.',
                f'"{label}" के विकल्प अभी उपलब्ध नहीं हैं। सूची आने पर चुनें, या केवल इस आवेदन के लिए मान लिखें।',
                profile_key,
            )
        chosen = _unique_option_label(saved, options) if saved else ""
        if chosen:
            return None
        if not saved or saved.casefold() not in {item.casefold() for item in real}:
            listed = ", ".join(real[:8])
            return _ask(
                key,
                "choice",
                f'Which option should be used for "{label}"? Choices: {listed}',
                f'"{label}" के लिए कौन सा विकल्प चुनें? विकल्प: {listed}',
                profile_key,
            )
    if understood.get("decides") and profile_key and not saved:
        return _ask(
            key,
            "missing",
            f'The saved profile has no value for "{label}". Enter it for this application only.',
            f'सेव की हुई प्रोफ़ाइल में "{label}" नहीं है। इसे केवल इस आवेदन के लिए लिखें।',
            profile_key,
        )
    if not understood.get("decides") and not saved and str(box.get("label") or box.get("placeholder") or "").strip():
        return _ask(
            key,
            "missing",
            f'What should be entered in "{label}" for this application only?',
            f'इस आवेदन के लिए "{label}" में क्या लिखना है?',
        )
    return None


def accept_answer(session, field_key, value, field=None):
    """Store one session answer. The permanent profile is not changed."""
    if not isinstance(session, WorkflowSession):
        raise ValueError("session must be a workflow session")
    text = " ".join(str(value or "").split())
    label = str((field or {}).get("label") or field_key)
    if not text or text.casefold() in {"?", "unknown", "na", "n/a"}:
        return {
            "accepted": False,
            "clarify": True,
            "en": f'The answer for "{label}" is not clear. Please answer it again.',
            "hi": f'"{label}" का उत्तर स्पष्ट नहीं है। कृपया फिर से लिखें।',
        }
    options = _options(field or {})
    if options and text.casefold() not in {item.casefold() for item in options}:
        return {
            "accepted": False,
            "clarify": True,
            "en": f'"{text}" is not one of the choices for "{label}".',
            "hi": f'"{text}" "{label}" के विकल्पों में नहीं है।',
        }
    session.answers[field_key] = {"value": text, "status": "accepted", "label": label}
    return {"accepted": True, "clarify": False, "value": text}


def _accepted_applies(session, key, field):
    """An earlier answer applies only while the box still asks the same thing."""
    item = session.answers.get(key) if isinstance(getattr(session, "answers", None), dict) else None
    if not isinstance(item, dict) or item.get("status") != "accepted":
        return False
    if str((field or {}).get("type") or "").lower() == "password":
        return False
    remembered = " ".join(str(item.get("label") or "").split())
    current = " ".join(str(
        (field or {}).get("label") or (field or {}).get("placeholder") or ""
    ).split())
    if remembered and current and remembered.casefold() != current.casefold():
        return False
    options = _options(field or {})
    value = str(item.get("value") or "")
    if options and value.casefold() not in {option.casefold() for option in options}:
        return False
    return True


def _placeholder_choice(field, shown):
    """A select prompt such as 'Choose a state' is not a value the user entered."""
    kind = str((field or {}).get("kind") or "").lower()
    control = str((field or {}).get("type") or "").lower()
    if kind != "select" and control != "select":
        return False
    return shown.startswith(_PLACEHOLDER_PREFIXES)


def _calendar_day(text):
    """One calendar day from 1990-01-15 or 15-01-1990. Other text stays blank."""
    raw = " ".join(str(text or "").split())
    year_first = re.fullmatch(r"(\d{4})[-/.](\d{2})[-/.](\d{2})", raw)
    day_first = re.fullmatch(r"(\d{2})[-/.](\d{2})[-/.](\d{4})", raw)
    if year_first:
        year, month, day = (int(year_first.group(1)), int(year_first.group(2)), int(year_first.group(3)))
    elif day_first:
        day, month, year = (int(day_first.group(1)), int(day_first.group(2)), int(day_first.group(3)))
    else:
        return None
    try:
        return date(year, month, day)
    except ValueError:
        return None


def _same_calendar_day(shown, planned):
    left = _calendar_day(shown)
    right = _calendar_day(planned)
    return bool(left and right and left == right)


def _conflicts(field, planned):
    """A different value already on the page is left for the user."""
    shown = " ".join(str((field or {}).get("value") or "").split())
    folded = shown.casefold()
    if folded in _UNSET_VALUES or _placeholder_choice(field, folded):
        return False
    if _same_calendar_day(shown, planned):
        return False
    return folded != " ".join(str(planned or "").split()).casefold()


def _fill_target(field):
    from app.character_groups import logical_caption

    return logical_caption(field.get("label"), field.get("legend")) or field.get("label") or field.get("name") or ""


def _stored_facts(documents):
    """Names and dates already read from a document. Raw files are not included."""
    facts = []
    for item in documents or []:
        if not isinstance(item, dict):
            continue
        raw = item.get("extracted_data")
        if isinstance(raw, str):
            try:
                raw = json.loads(raw)
            except (ValueError, TypeError):
                raw = None
        if isinstance(raw, dict):
            facts.append(raw)
    return facts


def _document_disagreement(profile_key, profile, documents):
    """Return the document value when it is not the same as the saved profile."""
    saved = " ".join(str((profile or {}).get(profile_key) or "").split())
    if not saved or profile_key not in {
        "name", "father_name", "mother_name", "guardian_name", "dob", "category", "address",
    }:
        return ""
    for facts in _stored_facts(documents):
        other = " ".join(str(facts.get(profile_key) or "").split())
        if other and other.casefold() != saved.casefold():
            return other
    return ""


def _fill_from(field, understood, profile, session, url):
    key = session.field_key(url, field)
    profile_key = str(understood.get("profile_key") or "")
    if _accepted_applies(session, key, field):
        return {
            "field_key": key,
            "target": _fill_target(field),
            "profile_key": profile_key,
            "source": "session",
            "value": session.accepted(key),
        }
    if (
        understood.get("decides")
        and not understood.get("ambiguous")
        and profile_key
        and isinstance(profile, dict)
        and (str(profile.get(profile_key) or "").strip() or field.get("resolved_choice"))
    ):
        value = str(field.get("resolved_choice") or profile.get(profile_key) or "").strip()
        if str(field.get("type") or "").lower() == "select" or field.get("kind") in {"select", "radio"}:
            chosen = _unique_option_label(value, _options(field))
            if chosen:
                value = chosen
        return {
            "field_key": key,
            "target": _fill_target(field),
            "profile_key": profile_key,
            "source": "profile",
            "value": value,
        }
    return None


def _evidence(observation):
    evidence = observation.get("evidence") if isinstance(observation, dict) else None
    if not isinstance(evidence, dict):
        return {"read": False}
    return evidence


def _board_context(state, board="", record_type="", trusted=False, reason=""):
    """Board identity only. A registration number is never copied into this object."""
    return {
        "state": state,
        "board": board,
        "record_type": record_type,
        "trusted": trusted,
        "reason": reason,
    }


def trusted_board_context(vacancy=None, confirmed_board=None):
    """Read a board from vacancy metadata or an explicit confirmation.

    A job title, organization, or website address is ignored. A missing or
    malformed source stays untrusted and does not choose SSC or RRB.
    """
    from app.board_registration import requirement_for_vacancy

    if vacancy is None and confirmed_board is None:
        return _board_context("untrusted", reason="missing")
    if vacancy is not None and not isinstance(vacancy, dict):
        return _board_context("untrusted", reason="malformed")

    def interpret(value, reason):
        requirement = requirement_for_vacancy({"registration_board": value})
        if requirement.get("state") == "skip":
            return _board_context("skip", trusted=True, reason=reason)
        if requirement.get("state") == "required":
            return _board_context(
                "board",
                board=str(requirement.get("board") or ""),
                record_type=str(requirement.get("record_type") or ""),
                trusted=True,
                reason=reason,
            )
        return _board_context("ask", trusted=False, reason=reason)

    vacancy_context = None
    if isinstance(vacancy, dict):
        raw = str(vacancy.get("registration_board") or "").strip().lower()
        vacancy_context = interpret(raw, "blank" if raw == "" else "vacancy")
        if vacancy_context["state"] == "ask" and raw not in {"", "none"}:
            vacancy_context["reason"] = "unknown"
    if confirmed_board is not None:
        confirmed = str(confirmed_board or "").strip().lower()
        user_context = interpret(confirmed, "user" if confirmed else "blank")
        if user_context["state"] == "ask" and confirmed not in {"", "none"}:
            user_context["reason"] = "unknown"
        if vacancy_context is None:
            return user_context
        same_board = vacancy_context["board"] == user_context["board"]
        same_state = vacancy_context["state"] == user_context["state"]
        if vacancy_context["state"] in {"board", "skip"} and not (same_board and same_state):
            return _board_context("ask", trusted=False, reason="conflict")
        if vacancy_context["state"] == "ask" and user_context["trusted"]:
            return user_context
        if not user_context["trusted"]:
            return user_context
    return vacancy_context


def _remembered_board_context(context):
    """Keep a planner-built context. A forged or partial object fails closed."""
    if not isinstance(context, dict):
        return trusted_board_context()
    allowed = {"state", "board", "record_type", "trusted", "reason"}
    if set(context) - allowed:
        return _board_context("untrusted", reason="malformed")
    state = context.get("state")
    reason = str(context.get("reason") or "")
    if state == "untrusted":
        return _board_context("untrusted", reason=reason or "missing")
    if state == "ask":
        return _board_context("ask", trusted=False, reason=reason or "unknown")
    if state == "skip":
        checked = trusted_board_context(vacancy={"registration_board": "none"})
        checked["reason"] = reason or checked["reason"]
        return checked
    if state == "board":
        checked = trusted_board_context(
            vacancy={"registration_board": context.get("board")}
        )
        if checked.get("state") != "board" or checked.get("board") != str(context.get("board") or ""):
            return _board_context("untrusted", reason="malformed")
        if context.get("record_type") not in {"", checked.get("record_type")}:
            return _board_context("untrusted", reason="malformed")
        checked["reason"] = reason or checked["reason"]
        return checked
    return _board_context("untrusted", reason="malformed")


def _board_question():
    return _ask(
        "registration-board",
        "board",
        "Which recruitment board is this application for? FormBharat will not guess from the job title or the website.",
        "यह आवेदन किस भर्ती बोर्ड का है? FormBharat नौकरी के नाम या वेबसाइट से अनुमान नहीं लगाएगा।",
    )


def _registration_fill(proposal, context, identity, evidence):
    """Attach a redacted result. The registration value is not kept."""
    from app.registration_resolver import public_resolution, resolve_registration

    try:
        found = resolve_registration({
            "board_context": context,
            "decision": proposal.get("decision"),
            "profile_id": identity.get("profile_id"),
            "owner_user_id": identity.get("owner_user_id"),
            "field_label": proposal.get("field_label") or "",
            "page_text": evidence.get("page_text") or "",
        })
    except Exception:
        found = {
            "status": "not_resolved",
            "reason": "unavailable",
            "board": "",
            "record_type": "",
            "record_id": None,
            "registration_value": "",
        }
    proposal["resolution"] = public_resolution(found)
    if found.get("status") != "resolved" or not found.get("record_id"):
        found["registration_value"] = ""
        return None
    found["registration_value"] = ""
    return {
        "field_key": proposal.get("field_id") or "",
        "target": proposal.get("field_label") or "",
        "profile_key": "",
        "source": "registration",
        "record_id": proposal["resolution"]["record_id"],
    }


def plan_page(observation, profile=None, documents=None, session=None, proposer=None, board_context=None, registration_identity=None):
    """One safe step for the current page. Old pages are not reused."""
    store = session if isinstance(session, WorkflowSession) else WorkflowSession()
    page = observation if isinstance(observation, dict) else {}
    url = str(page.get("url") or "")
    identity = str(page.get("marker") or url)
    context = _remembered_board_context(
        board_context if board_context is not None else trusted_board_context()
    )
    if store.observations.get(identity, 0) >= MAX_OBSERVATIONS:
        plan = {
            "url": url,
            "fills": [],
            "questions": [],
            "completed": [],
            "advance": None,
            "reobserve": False,
            "stop": "bounded_retry",
            "reason": "this page was observed too many times",
            "proposals": [],
            "board_context": context,
        }
        store.remember_page(url, plan, identity)
        return plan
    evidence = _evidence(page)
    fills = []
    questions = []
    completed = []
    proposals = []
    protected = False
    protected_hits = []
    dynamic = False
    facts = {}
    for field in page.get("fields") or []:
        if not isinstance(field, dict):
            continue
        box = reading_field(field)
        ai_hint = _ai_field_hint(store, box)
        understood = understand_field(
            box, model_hint=ai_hint or None, profile=profile, documents=documents,
        )
        clerk = _clerk_select(box, profile)
        if clerk == "leave":
            continue
        if isinstance(clerk, dict):
            understood = dict(understood)
            understood["profile_key"] = clerk["profile_key"]
            understood["decides"] = True
            understood["ambiguous"] = False
            box["resolved_choice"] = clerk["value"]
        hit = _protected_hit(box)
        if hit:
            # Final captcha on the learner form stays blank. It does not stop
            # the rest of the page. Hidden OTP carry-over fields are the same.
            if evidence.get("ll_final_captcha_only") and any(
                word in _text(box) for word in ("otp", "captcha")
            ):
                continue
            protected = True
            if len(protected_hits) < 3:
                protected_hits.append(_field_trigger(box, hit))
            continue
        reading = None
        if not understood.get("decides"):
            proposal = consider_unmapped(
                box,
                ask=proposer,
                page_context={"page_text": evidence.get("page_text") or ""},
                board_context=context,
            )
            proposal["field_label"] = str(box.get("label") or "")
            proposals.append(proposal)
            if proposal.get("validated") == "accept" and isinstance(proposal.get("reading"), dict):
                reading = proposal["reading"]
                understood = reading
            elif isinstance(registration_identity, dict) and isinstance(proposal.get("decision"), dict):
                registration_fill = _registration_fill(
                    proposal, context, registration_identity, evidence,
                )
                if registration_fill is not None:
                    fills.append(registration_fill)
                    completed.append(store.field_key(url, box))
                    continue
        asked = question_for(box, profile, documents, store, url, reading=reading)
        fill = None
        if asked and asked.get("kind") == "cascade_wait":
            dynamic = True
            continue
        if asked and asked.get("ask"):
            # Empty profile_key need_answer is wrong when understand+profile can fill.
            recovered = _fill_from(box, understood, profile, store, url)
            if (
                recovered
                and recovered.get("source") in {"profile", "session"}
                and not asked.get("profile_key")
            ):
                fill = recovered
            else:
                questions.append(asked)
                if asked.get("kind") == "dynamic":
                    dynamic = True
                continue
        elif asked and asked.get("kind") == "protected":
            if evidence.get("ll_final_captcha_only") and any(
                word in _text(box) for word in ("otp", "captcha")
            ):
                continue
            protected = True
            if len(protected_hits) < 3:
                protected_hits.append(_field_trigger(box, _protected_hit(box) or "protected"))
            continue
        else:
            fill = _fill_from(box, understood, profile, store, url)
        if fill and fill.get("source") == "profile":
            other = _document_disagreement(fill.get("profile_key"), profile, documents)
            if other:
                label = str(box.get("label") or "this field")
                questions.append(_ask(
                    store.field_key(url, box),
                    "clarify",
                    f'Profile and a document disagree for "{label}". '
                    f'Profile says "{profile.get(fill.get("profile_key"))}" and the document says "{other}". '
                    "Confirm which value to use before this field is filled.",
                    f'"{label}" के लिए प्रोफ़ाइल और दस्तावेज़ अलग हैं। भरने से पहले पुष्टि करें।',
                    fill.get("profile_key") or "",
                ))
                continue
        fact = (
            str(understood.get("profile_key") or ""),
            str(understood.get("name_piece") or ""),
            str(understood.get("address_kind") or ""),
        )
        if fact[0] and understood.get("decides") and not understood.get("ambiguous"):
            facts.setdefault(fact, []).append(box)
        if fill and _same_calendar_day(box.get("value"), fill.get("value")):
            completed.append(fill["field_key"])
            continue
        if fill and _conflicts(box, fill.get("value")):
            label = str(box.get("label") or "this field")
            questions.append(_ask(
                store.field_key(url, box),
                "review",
                f'The field "{label}" already has a different value, so it was not replaced. Please review it.',
                f'"{label}" में पहले से दूसरा मान है, इसलिए उसे नहीं बदला गया। कृपया जाँचें।',
            ))
            continue
        if fill:
            fills.append(fill)
            completed.append(fill["field_key"])
            shown = " ".join(str(box.get("value") or "").split())
            if (
                str(box.get("type") or box.get("kind") or "").lower() == "select"
                and shown.casefold() != " ".join(str(fill.get("value") or "").split()).casefold()
            ):
                dynamic = True
    from app.field_understanding import both_places_present

    if both_places_present(page.get("fields") or []):
        kept = []
        for fill in fills:
            target = str(fill.get("target") or "").lower()
            shared = fill.get("profile_key") == "address" and ("office" in target or "resid" in target)
            if shared:
                questions.append(_ask(
                    fill.get("field_key") or target,
                    "clarify",
                    "Residence and office are both on this page, so the one saved address was not copied.",
                    "इस पृष्ठ पर निवास और कार्यालय दोनों हैं, इसलिए एक सेव पता कॉपी नहीं किया गया।",
                ))
                continue
            kept.append(fill)
        fills = kept
    repeated = []
    for group in facts.values():
        if len(group) < 2:
            continue
        same_label = {}
        for field in group:
            label = " ".join(str(field.get("label") or "").split()).casefold()
            same_label.setdefault(label, []).append(field)
        repeated.extend(fields for fields in same_label.values() if len(fields) > 1)
    if repeated:
        blocked_keys = set()
        for group in repeated:
            for field in group:
                key = store.field_key(url, field)
                blocked_keys.add(key)
                label = str(field.get("label") or "this field")
                questions.append(_ask(
                    key,
                    "clarify",
                    f'"{label}" matches another field on this page, so neither was filled. Please review which box is yours.',
                    f'"{label}" इस पृष्ठ पर एक और जगह है, इसलिए इनमें से कोई नहीं भरा गया। कृपया जाँचें कि कौन सा आपका है।',
                ))
        fills = [item for item in fills if item.get("field_key") not in blocked_keys]
        completed = [item for item in completed if item not in blocked_keys]
    if context.get("state") == "ask" and not protected and evidence.get("read") is True:
        questions.append(_board_question())
    # A clerk picks the state before the district so the district list can load.
    _place_order = {"state": 0, "district": 1}
    fills.sort(key=lambda item: _place_order.get(str(item.get("profile_key") or ""), 2))
    advance = None
    stop = ""
    reason = ""
    page_clear = True
    clear_reason = ""
    if evidence.get("read") is True:
        from app.safety_controller import _page_is_clear

        # Same clear-page rules as browser handoff. Raw evidence.protected can
        # fire on help text (e.g. the word "captcha" in a heading) with no live
        # challenge control — that must not block safe profile fills.
        page_clear, clear_reason = _page_is_clear(evidence)
    if evidence.get("read") is not True:
        stop = "unreadable"
        reason = "the page could not be read"
    elif protected or not page_clear:
        stop = "protected"
        reason = clear_reason if not page_clear else "the page needs the user before automation can continue"
        if not page_clear:
            protected_hits.insert(0, "page_is_clear:" + str(clear_reason or ""))
    elif questions:
        stop = "need_answer"
        reason = "a required answer is missing"
    else:
        for control in page.get("controls") or []:
            if not isinstance(control, dict):
                continue
            allowed, why = assess_progression(control, evidence)
            if allowed:
                advance = {"action": "click", "target": str(control.get("label") or "")}
                break
            # Ordinary Apply/Start/Register links with a safe href — any site.
            link_ok, link_why = assess_safe_link_navigation(control, evidence)
            if link_ok:
                advance = {"action": "click", "target": str(control.get("label") or "")}
                break
            reason = link_why or why
        if advance is None and not fills:
            stop = "no_safe_progress"
            if not str(reason).startswith(("user_handoff_", "network_")):
                reason = "user_handoff_no_safe_progress"
    reobserve = bool(dynamic and stop in {"", "need_answer"})
    if reobserve:
        advance = None
    plan = {
        "url": url,
        "fills": fills,
        "questions": questions,
        "completed": completed,
        "advance": advance,
        "reobserve": reobserve,
        "stop": stop,
        "reason": reason,
        "protected_trigger": "; ".join(protected_hits)[:300] if stop == "protected" else "",
        "proposals": proposals,
        "board_context": context,
    }
    store.remember_page(url, plan, identity)
    return plan


def reading_field(field):
    """Same box shape brief+understand and the HTML pipeline expect.

    Table captions often land in ``row``/``group``/``text`` while ``label`` is
    empty. Promote those into ``label`` so ``understand_field`` can map clear
    names like Applicant Name without a model.
    """
    if not isinstance(field, dict):
        return {}
    box = dict(field)
    group = str(box.get("group") or box.get("row") or "").strip()
    label = " ".join(str(
        box.get("label")
        or box.get("text")
        or group
        or box.get("placeholder")
        or box.get("aria_label")
        or ""
    ).split())
    box["label"] = label
    if group:
        box["group"] = group
    if "row" in box and not box.get("group"):
        box["group"] = str(box.get("row") or "").strip()
    return box


def fields_from_controls(controls):
    """Turn a live control list into the boxes the shared reader understands."""
    fields = []
    for item in controls or []:
        if not isinstance(item, dict):
            continue
        kind = str(item.get("kind") or "").lower()
        control_type = str(item.get("type") or "").lower()
        if kind not in {"input", "textarea", "select"}:
            continue
        if control_type in {"hidden", "submit", "button", "reset", "image", "password", "file"}:
            continue
        group = item.get("row") or item.get("group") or ""
        label = (
            item.get("label")
            or item.get("text")
            or group
            or item.get("placeholder")
            or item.get("aria_label")
            or ""
        )
        shaped = {
            "label": label,
            "placeholder": item.get("placeholder") or "",
            "aria_label": item.get("aria_label") or "",
            "id": item.get("id") or "",
            "name": item.get("name") or "",
            "type": "select" if kind == "select" else control_type or "text",
            "kind": kind,
            "group": group,
            "legend": item.get("legend") or "",
            "section": item.get("section") or "",
            "relation": item.get("relation") or "",
            "maxlength": item.get("maxlength") or "",
            "pattern": item.get("pattern") or "",
            "options": [
                {"label": option} if isinstance(option, str) else option
                for option in (item.get("options") or [])
            ],
        }
        if "value" in item:
            shaped["value"] = item.get("value")
        if "checked" in item:
            shaped["checked"] = item.get("checked")
        fields.append(reading_field(shaped))
    from app.character_groups import collapse_character_cells

    return collapse_character_cells(fields)


def walk_pages(observations, profile=None, documents=None, session=None, board_context=None):
    """Apply the same plan to each new page and stop on a bound or a question."""
    store = session if isinstance(session, WorkflowSession) else WorkflowSession()
    plans = []
    for observation in observations or []:
        if len(plans) >= MAX_PAGES:
            plans.append({"stop": "bounded_retry", "reason": "too many pages", "questions": [], "fills": [], "advance": None})
            break
        plan = plan_page(observation, profile, documents, store, board_context=board_context)
        plans.append(plan)
        if plan.get("stop"):
            break
    return plans
