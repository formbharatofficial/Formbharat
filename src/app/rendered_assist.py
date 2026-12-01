"""Assist one rendered form page. This does not submit."""

import re
from datetime import datetime
from urllib.parse import urlparse

from app.ai_matcher import AIMatcher
from app.field_analyzer import FieldAnalyzer
from app.fill_engine import fill_form
from app.form_reader import FormReader
from app.profile_matcher import match_profile_to_fields


_EMAIL = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
_PIN = re.compile(r"^[1-9][0-9]{5}$")
_MOBILE = re.compile(r"^[6-9][0-9]{9}$")
_UNSAFE_TYPES = {"password", "file", "submit", "button", "reset", "image"}
_DATE_FORMATS = ("%Y-%m-%d", "%d-%m-%Y", "%d/%m/%Y")
_CALLER_PROFILE_KEYS = {"profile", "verified_profile", "html"}


def assist_page_url(url):
    """Accept a local file or an http(s) form page. Nothing else."""
    if not isinstance(url, str) or not url.strip():
        raise ValueError("url must be a non-empty string")
    text = url.strip()
    lowered = text.lower()
    if lowered.startswith("file:"):
        return text
    parsed = urlparse(text)
    if parsed.scheme in {"http", "https"} and parsed.hostname:
        return text
    raise ValueError("only a form page can be assisted")


def _local_page(url):
    return assist_page_url(url)


def _valid_date(value):
    for fmt in _DATE_FORMATS:
        try:
            parsed = datetime.strptime(value, fmt)
        except ValueError:
            continue
        return parsed.strftime(fmt) == value
    return False


def _value_is_valid(field):
    key = field.get("profile_key")
    value = str(field.get("profile_value") or "").strip()
    if key == "email":
        return _EMAIL.fullmatch(value) is not None
    if key == "dob":
        return _valid_date(value)
    if key == "pincode":
        return _PIN.fullmatch(value) is not None
    if key == "mobile":
        return _MOBILE.fullmatch(value) is not None
    return value != ""


def _withhold(field, reason, review):
    review.append({
        "field": field.get("name") or field.get("id"),
        "reason": reason,
    })
    field["matched"] = False
    field["profile_value"] = None


def apply_fill_boundaries(matched_fields):
    """Withhold blocked, uncertain, invalid, and unsafe controls before fill."""
    if not isinstance(matched_fields, list):
        raise ValueError("matched_fields must be a list")

    withheld = []
    for field in matched_fields:
        if not isinstance(field, dict):
            continue
        field_type = str(field.get("type") or "").lower()
        if (
            field.get("ai_blocked")
            or field.get("match_confidence") == "blocked"
            or field_type in _UNSAFE_TYPES
        ):
            _withhold(field, "blocked", withheld)
        elif field.get("matched") is not True:
            _withhold(field, "uncertain", withheld)
        elif not _value_is_valid(field):
            _withhold(field, "invalid", withheld)
    return withheld


def build_review(filled, withheld):
    """Describe what would be filled. This does not submit the form."""
    return {
        "submitted": False,
        "proposed": [
            {
                "field": item.get("field"),
                "profile_key": item.get("profile_key"),
                "value": item.get("value"),
            }
            for item in filled
            if isinstance(item, dict)
        ],
        "withheld": list(withheld),
    }


def _profile_id(profile_id):
    if isinstance(profile_id, bool) or not isinstance(profile_id, int):
        raise ValueError("profile_id must be an integer between 1 and 5")
    if not 1 <= profile_id <= 5:
        raise ValueError("profile_id must be an integer between 1 and 5")
    return profile_id


def _assist_html(local_url, html, verified_profile, documents=None, attachment_dir=None, session=None, profile_id=None, board_context=None):
    if not isinstance(html, str) or not html.strip():
        raise ValueError("rendered html must be a non-empty string")

    fields = FormReader().read(html)
    analyzed = FieldAnalyzer().analyze(fields) or []
    matcher = AIMatcher()

    for field in analyzed:
        ai_text = " ".join([
            str(field.get("label") or ""),
            str(field.get("name") or ""),
            str(field.get("id") or ""),
            str(field.get("placeholder") or ""),
        ]).strip()
        ai_result = matcher.match(ai_text)
        field["ai_purpose"] = ai_result.get("purpose")
        field["ai_confidence"] = ai_result.get("confidence")
        field["ai_blocked"] = ai_result.get("blocked", False)
        if ai_result.get("reason"):
            field["ai_block_reason"] = ai_result["reason"]

    matched = match_profile_to_fields(analyzed, verified_profile, documents=documents)
    from app.gemini_assist import assist_fields
    assist_fields(matched, verified_profile)
    attachments = []
    if documents is not None and attachment_dir is not None:
        from app.form_attachments import plan_attachments
        consents = getattr(session, "attachment_consents", None) if session is not None else None
        attachments = plan_attachments(
            matched,
            documents,
            attachment_dir,
            profile_id=profile_id,
            page_url=local_url,
            consents=consents,
        )
    withheld = apply_fill_boundaries(matched)
    filled = fill_form(html, matched)
    from app.form_workflow import WorkflowSession, plan_page

    store = session if isinstance(session, WorkflowSession) else WorkflowSession()
    workflow = plan_page(
        {
            "url": local_url,
            "fields": matched,
            "controls": [],
            "evidence": {
                "read": True,
                "protected": False,
                "final": False,
                "sensitive_inputs": False,
                "page_text": "",
            },
        },
        verified_profile,
        documents,
        store,
        board_context=board_context,
    )
    return {
        "url": local_url,
        "submitted": False,
        "fields_detected": len(fields),
        "filled_html": filled["html"],
        "filled": filled["filled"],
        "skipped": filled["skipped"],
        "review": build_review(filled["filled"], withheld),
        "filled_count": filled["filled_count"],
        "skipped_count": filled["skipped_count"],
        "attachments": attachments,
        "questions": workflow.get("questions") or [],
        "workflow": {
            "stop": workflow.get("stop") or "",
            "reason": workflow.get("reason") or "",
            "completed": workflow.get("completed") or [],
            "pending": [item.get("field_key") for item in workflow.get("questions") or []],
            "pages": store.pages,
            "board_context": workflow.get("board_context"),
        },
    }


def assist_rendered_page(browser, url, verified_profile):
    """Fill one local page from a profile that has already passed the gate.

    Browser assistance entry points must call assist_verified_profile.
    This function does not click controls or submit the form.
    """
    local_url = _local_page(url)
    if verified_profile is not None and not isinstance(verified_profile, dict):
        raise ValueError("verified_profile must be a dictionary or None")
    return _assist_html(local_url, browser.open(local_url), verified_profile)


def _registration_identity(profile_id):
    """The signed-in slot owner. No registration number is included."""
    try:
        from app.ownership import profile_owner

        owner = profile_owner(profile_id)
    except Exception:
        return None
    if not isinstance(owner, int) or owner < 1:
        return None
    return {"profile_id": profile_id, "owner_user_id": owner}


def _board_context_for_vacancy(vacancy_id):
    """Load trusted board metadata for one vacancy. No registration number is read."""
    if vacancy_id in (None, ""):
        return None
    from app.form_workflow import trusted_board_context
    from app.vacancy import get_vacancy

    if isinstance(vacancy_id, bool):
        return trusted_board_context(vacancy="malformed")
    try:
        selected = int(vacancy_id)
    except (TypeError, ValueError):
        return trusted_board_context(vacancy="malformed")
    if selected < 1:
        return trusted_board_context(vacancy="malformed")
    try:
        vacancy = get_vacancy(selected)
    except Exception:
        return trusted_board_context(vacancy="malformed")
    if not isinstance(vacancy, dict):
        return trusted_board_context(vacancy="malformed")
    return trusted_board_context(vacancy=vacancy)


def assist_verified_profile(
    browser,
    url,
    profile_id,
    reread=False,
    learner_choice=None,
    field_answers=None,
    application_id=None,
    vacancy_id=None,
    form_key="",
    continue_existing=False,
):
    """Fill a local page from the verified profile stored for profile_id.

    A caller-supplied profile dictionary is not accepted. An unverified
    or missing record reads the page and fills nothing.
    """
    from app.verified_profile import get_verified_profile

    selected = _profile_id(profile_id)
    from app.fill_fee import claim_agent_start
    from app.ownership import assert_slot_access

    from app.profile_document_verification import filling_gate

    blocked = filling_gate(selected)
    if blocked:
        return {
            "success": False,
            "blocked": True,
            "reason": "profile_document_mismatch",
            "verification": blocked,
            "filled_count": 0,
            "skipped_count": 0,
            "review": {"proposed": [], "attachments": []},
            "attachments": [],
            "profile_id": selected,
            "verified_profile": False,
            "submitted": False,
        }
    claim_agent_start(
        application_id,
        selected,
        vacancy_id=vacancy_id,
        form_key=form_key,
        continue_existing=continue_existing or reread,
    )
    assert_slot_access(selected)
    import shutil
    import tempfile

    from app.form_attachments import public_attachments, saved_documents

    from app.fill_profile import with_saved_identity

    local_url = _local_page(url)
    from app.form_workflow import WorkflowSession, accept_answer
    from app.formbharat_agent import FormBharatAgent

    if not isinstance(getattr(browser, "workflow_session", None), WorkflowSession):
        browser.workflow_session = WorkflowSession()
    # Keep one Agent facade on the browser so fill + plan share workflow state.
    if not isinstance(getattr(browser, "formbharat_agent", None), FormBharatAgent):
        browser.formbharat_agent = FormBharatAgent(workflow=browser.workflow_session)
    elif getattr(browser.formbharat_agent, "workflow", None) is not browser.workflow_session:
        browser.formbharat_agent.workflow = browser.workflow_session
    for item in field_answers or []:
        if isinstance(item, dict):
            accept_answer(
                browser.workflow_session,
                item.get("field_key"),
                item.get("value"),
                item.get("field") if isinstance(item.get("field"), dict) else None,
            )
    stored = get_verified_profile(selected)
    fill_from = with_saved_identity(stored, selected) if stored is not None else None
    board_context = _board_context_for_vacancy(vacancy_id)
    if reread and callable(getattr(browser, "read_current", None)):
        html = browser.read_current()
    else:
        html = browser.open(local_url)
    if (
        str(local_url).lower().startswith("http")
        and fill_from is not None
        and callable(getattr(browser, "apply_ai_guide", None))
    ):
        # AI-first: pass ModelProvider proposer into Universal Engine when available.
        proposer = None
        agent = getattr(browser, "formbharat_agent", None)
        if agent is not None and getattr(getattr(agent, "provider", None), "available", lambda: False)():
            try:
                from app.agent_brain import field_proposer

                proposer = field_proposer(agent.provider, usage=getattr(agent, "usage", None))
            except Exception:
                proposer = getattr(agent, "_semantic_ask", None)
        html = browser.apply_ai_guide(
            fill_from,
            learner_choice,
            profile_id=selected,
            board_context=board_context,
            registration_identity=_registration_identity(selected),
            proposer=proposer,
        )
    elif learner_choice and callable(getattr(browser, "apply_learner_choices", None)):
        html = browser.apply_learner_choices(learner_choice)
    documents = saved_documents(selected) if stored is not None else None
    directory = tempfile.mkdtemp(prefix="fb-fit-")
    try:
        result = _assist_html(
            local_url,
            html,
            fill_from,
            documents=documents,
            attachment_dir=directory,
            session=getattr(browser, "workflow_session", None),
            profile_id=selected,
            board_context=board_context,
        )
        if callable(getattr(browser, "attach_files", None)):
            browser.attach_files(result["attachments"])
            if callable(getattr(browser, "keep_prepared_files", None)):
                browser.keep_prepared_files(directory)
                directory = None
        if callable(getattr(browser, "apply_filled", None)):
            browser.apply_filled(result["filled"])
        if callable(getattr(browser, "field_report", None)):
            result["browser_report"] = browser.field_report()
        visible = public_attachments(result["attachments"])
    finally:
        if directory is not None:
            shutil.rmtree(directory, ignore_errors=True)
    result["attachments"] = visible
    result["review"]["attachments"] = visible
    result["profile_id"] = selected
    result["verified_profile"] = stored is not None
    result["submitted"] = False
    return result


def run_local_assist(payload, sessions, browser_factory):
    """Open, reread, or close one local browser session for a profile slot.

    The payload cannot carry profile values or HTML. Reread uses the
    page already open in the session and does not navigate again.
    Edge work stays on one thread so a later click can reuse the window.
    """
    from flask import copy_current_request_context, has_request_context

    from app.browser import browser_calls

    work = _run_local_assist
    if has_request_context():
        work = copy_current_request_context(_run_local_assist)
    return browser_calls.call(work, payload, sessions, browser_factory)


def _run_local_assist(payload, sessions, browser_factory):
    if not isinstance(payload, dict):
        raise ValueError("request must be a JSON object")
    if any(key in payload for key in _CALLER_PROFILE_KEYS):
        raise ValueError("only a profile_id and form page URL are accepted")
    if not isinstance(sessions, dict):
        raise ValueError("sessions must be a dictionary")

    profile_id = _profile_id(payload.get("profile_id"))
    action = payload.get("action") or "open"
    if action not in {"open", "reread", "resume", "close"}:
        raise ValueError("action must be open, reread, resume, or close")

    if action == "close":
        browser = sessions.pop(profile_id, None)
        if browser is not None and callable(getattr(browser, "close", None)):
            browser.close()
        return {"success": True, "closed": True, "submitted": False}

    def _require_payment():
        if action == "close":
            return
        from app.fill_fee import claim_agent_start, consume_agent_start

        if payload.get("start_nonce"):
            consume_agent_start(
                payload.get("application_id"),
                profile_id,
                payload.get("start_nonce"),
                vacancy_id=payload.get("vacancy_id"),
                form_key=payload.get("form_key") or "",
            )
            return
        claim_agent_start(
            payload.get("application_id"),
            profile_id,
            vacancy_id=payload.get("vacancy_id"),
            form_key=payload.get("form_key") or "",
            continue_existing=action in {"reread", "resume"},
        )

    if action == "resume":
        _require_payment()
        browser = sessions.get(profile_id)
        if browser is None or not callable(getattr(browser, "resume", None)):
            raise ValueError("open a local page before resuming it")
        status = browser.resume()
        if not status.get("resumed"):
            return {
                "success": True,
                "resumed": False,
                "paused": True,
                "reason": status.get("reason"),
                "message": status.get("message") or "",
                "submitted": False,
            }
        url = getattr(browser, "url", None) or payload.get("url")
        result = assist_verified_profile(
            browser,
            url,
            profile_id,
            reread=True,
            learner_choice=payload.get("learner_choice"),
            field_answers=payload.get("field_answers"),
            application_id=payload.get("application_id"),
            vacancy_id=payload.get("vacancy_id"),
            form_key=payload.get("form_key") or "",
            continue_existing=True,
        )
        result["resumed"] = True
        result["success"] = True
        return result

    if action == "reread":
        _require_payment()
        browser = sessions.get(profile_id)
        if browser is None or not callable(getattr(browser, "read_current", None)):
            raise ValueError("open a local page before rereading it")
        url = getattr(browser, "url", None) or payload.get("url")
        result = assist_verified_profile(
            browser,
            url,
            profile_id,
            reread=True,
            learner_choice=payload.get("learner_choice"),
            field_answers=payload.get("field_answers"),
            application_id=payload.get("application_id"),
            vacancy_id=payload.get("vacancy_id"),
            form_key=payload.get("form_key") or "",
            continue_existing=True,
        )
    else:
        url = _local_page(payload.get("url"))
        _require_payment()
        browser = sessions.get(profile_id)
        if browser is None:
            browser = browser_factory()
            sessions[profile_id] = browser
        result = assist_verified_profile(
            browser,
            url,
            profile_id,
            reread=False,
            learner_choice=payload.get("learner_choice"),
            field_answers=payload.get("field_answers"),
            application_id=payload.get("application_id"),
            vacancy_id=payload.get("vacancy_id"),
            form_key=payload.get("form_key") or "",
            continue_existing=True,
        )

    result["success"] = True
    return result


class RenderedAssistSession:
    """Read a local page from the browser, then read it again later.

    Each call asks the browser for the current page. The previous HTML
    is not reused. This does not click Next, fill OTP or CAPTCHA, or submit.
    """

    def __init__(self, browser):
        self._browser = browser

    def read(self, url, profile_id, application_id=None, vacancy_id=None):
        return assist_verified_profile(
            self._browser,
            url,
            profile_id,
            application_id=application_id,
            vacancy_id=vacancy_id,
        )

    def reread(self, url, profile_id, application_id=None, vacancy_id=None):
        return assist_verified_profile(
            self._browser,
            url,
            profile_id,
            reread=True,
            application_id=application_id,
            vacancy_id=vacancy_id,
        )
