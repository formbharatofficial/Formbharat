"""Deterministic policy gate for automated browser actions.

This module is independent of any model provider. Unknown actions and
controls are denied; sensitive actions are handed back to the user.
"""

import json
import logging
import os
import re
import time
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import unquote, urlsplit

_LOG = logging.getLogger(__name__)


_POSTAL_PHRASE = re.compile(
    r"(?:\b(?:pin\s*code|pincode|postal\s*code|postal\s*pin|zip\s*code|zipcode)\b|पिन\s*कोड|पिनकोड)",
    re.IGNORECASE,
)


def _without_postal_words(text):
    """A postal pin code is an address. An ATM or UPI PIN stays sensitive."""
    return _POSTAL_PHRASE.sub(" ", str(text or ""))


_SENSITIVE = re.compile(
    r"\b(otp|one[ -]?time|verification code|security code|access code|authentication code|"
    r"captcha|password|passcode|pin|credential|username|user id|login id|"
    r"security answer|security question|payment|pay now|pay fee|upi|cvv|card|bank details|"
    r"net banking|debit|credit|submit|apply now|final application)\b",
    re.IGNORECASE,
)
_SAFE_NAVIGATION = {"next", "continue"}
# Narrow Sarathi UP/LL public-entry labels only — never Submit/OTP/payment.
_SARATHI_LL_ENTRY_LABELS = {
    "issue of learners licence",
    "apply for learner licence",
    "application for new learner licence",
}
_SARATHI_LL_ENTRY_DEST = re.compile(
    r"contactlessekyc\.do|newlldet\.do",
    re.IGNORECASE,
)
_ACTIONS = {"type", "select", "check", "click", "close", "attach"}
_LOGIN_CONTEXT = re.compile(r"\b(login|log in|sign[ -]?in|authentication|credentials)\b", re.IGNORECASE)
PROTECTED_CONTEXT_PATTERN = (
    r"\b(otp|one[ -]?time password|verification code|security code|access code|"
    r"(?<!no )(?<!without )captcha|"
    r"password verification|password required|enter password|payment verification|payment confirmation|payment required|pay now|pay fee|upi|cvv|"
    r"final submit|final submission|submit application|application submitted)\b"
)
_PROTECTED_CONTEXT = re.compile(PROTECTED_CONTEXT_PATTERN, re.IGNORECASE)
_PROGRESSION_LABELS = {
    "next", "continue", "proceed", "next step", "submit",
    "save and next", "save & next", "save and continue", "save & continue",
}
# Page-wide body text is scanned, so bare words like "payment" or "final" must not
# treat a normal navigation menu (for example "Fee Payments") as the payment step.
# Keep only phrases that mark an actual declaration, review, or payment action.
FINAL_CUE_PATTERN = (
    r"\b(?:"
    r"hereby declare|i declare|declaration|"
    r"preview your application|review your application|confirm and submit|"
    r"final review|final submit|final submission|final confirmation|final step|"
    r"acknowledg(?:e)?ment|"
    r"application fee|make payment|pay now|pay fee|"
    r"payment verification|payment confirmation|payment required|payment gateway|"
    r"proceed to payment|"
    r"fee payment(?!s)"
    r")\b"
)
_FINAL_CUES = re.compile(FINAL_CUE_PATTERN, re.IGNORECASE)
# A numbered/bulleted stage line ("4. FEE PAYMENT") is a roadmap label, not the
# active payment or final step. This applies to every website, not one portal.
_STAGE_ITEM_PREFIX = re.compile(r"(?:^|[\s>|])\d{1,2}\s*[.)\]]\s*$")
_SAFE_METHODS = {"GET", "HEAD", "OPTIONS"}
_READ_PROTECTED_ENDPOINT = re.compile(
    r"(?:^|[/_?&=.-])(?:otp|sendotp|generateotp|payment|pay|paynow)(?:[/_.?&=-]|$)", re.IGNORECASE
)
_WRITE_PROTECTED_ENDPOINT = re.compile(
    r"(?:^|[/_?&=.-])(?:otp|sendotp|generateotp|captcha|payment|pay|paynow|final|finalsubmit)(?:[/_.?&=-]|$)",
    re.IGNORECASE,
)
# Match anywhere in path/query — portals use many spellings (generateOTP, genrateOtp, …).
_HANDOFF_CHALLENGE_ENDPOINT = re.compile(
    r"otp|captcha|entcap|sendmobile|mobileauth|"
    r"validateotp|verifyotp|checkotp|gencaptcha|refreshcaptcha|getcaptcha|"
    r"mobileotp|sendotp|resendotp|genrateotp|generateotp",
    re.IGNORECASE,
)
_HANDOFF_FORBIDDEN_ENDPOINT = re.compile(
    r"(?:^|[/_?&=.-])(?:payment|pay|paynow|final|finalsubmit|password|passwd|register|signup|createaccount)(?:[/_.?&=-]|$)",
    re.IGNORECASE,
)
PERMIT_SECONDS = 8.0


def _has_active_final_cue(text):
    """True when a final/payment cue is an active step, not a numbered stage label."""
    body = " ".join(str(text or "").split())
    if not body:
        return False
    for match in _FINAL_CUES.finditer(body):
        prefix = body[max(0, match.start() - 8):match.start()]
        if _STAGE_ITEM_PREFIX.search(prefix):
            continue
        return True
    return False


def _page_is_clear(evidence):
    """Page evidence shows no credential, challenge, payment, or final step."""
    if not isinstance(evidence, dict) or evidence.get("read") is not True:
        return False, "user_handoff_ambiguous_progression"
    # Empty captcha/OTP inputs always block, except the captcha at the bottom of
    # the learner application form. That box stays for the person; it must not
    # freeze name, date, and address filling. A visible OTP box still blocks.
    final_captcha = bool(evidence.get("ll_final_captcha_only")) and not evidence.get("has_unfilled_otp")
    if evidence.get("has_unfilled_otp") or (
        evidence.get("has_unfilled_captcha") and not final_captcha
    ):
        return False, "user_handoff_protected_page"
    captcha_control = bool(evidence.get("has_captcha_control"))
    otp_control = bool(evidence.get("has_otp_control"))
    # Ignore captcha/OTP cue words when those controls are filled, or when no
    # matching control exists (help text alone is not a live challenge).
    captcha_filled = captcha_control and not evidence.get("has_unfilled_captcha")
    otp_filled = otp_control and not evidence.get("has_unfilled_otp")
    challenges_satisfied = captcha_filled or otp_filled
    if evidence.get("sensitive_inputs") and not challenges_satisfied and not final_captcha:
        return False, "user_handoff_protected_page"
    text = str(evidence.get("page_text") or "")
    strip_parts = []
    if otp_filled or not otp_control:
        strip_parts.append(r"otp|one[ -]?time password|verification code|security code|access code")
    if captcha_filled or not captcha_control or final_captcha:
        strip_parts.append(r"(?<!no )(?<!without )captcha")
    check_text = text
    if strip_parts and check_text:
        check_text = re.sub(
            r"\b(" + "|".join(strip_parts) + r")\b",
            " ",
            check_text,
            flags=re.IGNORECASE,
        )
    if check_text and _PROTECTED_CONTEXT.search(check_text):
        return False, "user_handoff_protected_page"
    # Full-page protected flag can see past the short page_text sample. When no
    # OTP/CAPTCHA control is present, only keep it if stripped text still hits
    # password/payment/final cues — or when we have no text sample to recheck.
    if final_captcha and check_text:
        check_text = re.sub(
            r"\b(hereby declare|i declare|declaration)\b",
            " ",
            check_text,
            flags=re.IGNORECASE,
        )
    if evidence.get("protected") and not challenges_satisfied:
        if (otp_control or captcha_control) and not final_captcha:
            return False, "user_handoff_protected_page"
        if not text:
            return False, "user_handoff_protected_page"
        # page_text should include the matching protected window (see browser
        # evidence). After stripping OTP/CAPTCHA help words, remaining cues
        # (payment/password/final) keep the handoff. A fully clean sample means
        # the deep flag was OTP/CAPTCHA wording alone — allow fill to continue.
        if check_text and _PROTECTED_CONTEXT.search(check_text):
            return False, "user_handoff_protected_page"
        final_text = check_text if final_captcha else text
        if final_text and _has_active_final_cue(final_text):
            return False, "user_handoff_possible_final_step"
    if text:
        final_text = check_text if final_captcha else text
        if _has_active_final_cue(final_text):
            return False, "user_handoff_possible_final_step"
        return True, "allowed"
    if evidence.get("final"):
        return False, "user_handoff_possible_final_step"
    return True, "allowed"


_SAFE_LINK_NAV_WORDS = re.compile(
    r"\b("
    r"next|continue|proceed|start|begin|apply|register|enrol|enroll|"
    r"get started|new application|fill (the )?form|go to (the )?form|"
    r"application form|open form"
    r")\b",
    re.IGNORECASE,
)


def assess_safe_link_navigation(control, evidence):
    """Allow ordinary same-site link navigation that is not payment/OTP/final.

    Website-independent: keyed off label + href destination, not one portal.
    Buttons without href stay under assess_progression / allowlist rules.
    """
    if not isinstance(control, dict):
        return False, "user_handoff_ambiguous_progression"
    kind = str(control.get("kind") or "").lower()
    role = str(control.get("role") or "").lower()
    if kind not in {"a", "link"} and role != "link":
        return False, "user_handoff_click_not_allowlisted"
    href = str(control.get("href") or "").strip()
    if not href or href.startswith("#") or href.lower().startswith("javascript:"):
        return False, "user_handoff_ambiguous_control"
    label = " ".join(str(control.get("label") or "").split()).casefold()
    if not label or label in {"login", "log in", "sign in", "logout", "pay", "payment"}:
        return False, "user_handoff_sensitive_control"
    blob = f"{label} {href}"
    if _SENSITIVE.search(_without_postal_words(blob)):
        return False, "user_handoff_sensitive_control"
    # Destination gate for ordinary nav: block payment/OTP/final/password paths.
    # Do not treat "register"/"signup" path segments as forbidden — many portals
    # use those URLs for the public application form itself.
    if _WRITE_PROTECTED_ENDPOINT.search(href) or _HANDOFF_CHALLENGE_ENDPOINT.search(href):
        return False, "user_handoff_sensitive_control"
    if re.search(
        r"(?:^|[/_?&=.-])(?:payment|pay|paynow|final|finalsubmit|password|passwd)(?:[/_.?&=-]|$)",
        href,
        re.IGNORECASE,
    ):
        return False, "user_handoff_sensitive_control"
    if not _SAFE_LINK_NAV_WORDS.search(label):
        return False, "user_handoff_click_not_allowlisted"
    if isinstance(evidence, dict):
        clear, reason = _page_is_clear(evidence)
        if not clear:
            return False, reason
    return True, "allowed_safe_link"


def assess_progression(control, evidence):
    """Allow a submit-capable Next/Continue only with evidence that it is not final."""
    if not isinstance(control, dict):
        return False, "user_handoff_ambiguous_progression"
    label = " ".join(str(control.get("label") or "").split()).casefold()
    if label not in _PROGRESSION_LABELS:
        return False, "user_handoff_ambiguous_progression"
    kind = str(control.get("kind") or "").lower()
    input_type = str(control.get("type") or "").lower()
    if kind == "input" and input_type not in {"submit", "button"}:
        return False, "user_handoff_ambiguous_progression"
    if kind not in {"button", "input"}:
        return False, "user_handoff_ambiguous_progression"
    # The progression word itself may be "submit"; scan other metadata for risk.
    # Dom names like "newll.submit" only echo the same progression control.
    metadata = " ".join(str(control.get(key) or "") for key in (
        "name", "id", "placeholder", "aria_label", "row", "href", "form_context"
    ))
    if label != "submit":
        metadata = (str(control.get("label") or "") + " " + metadata).strip()
    else:
        metadata = re.sub(r"\bsubmit\b", " ", metadata, flags=re.IGNORECASE)
    if _SENSITIVE.search(_without_postal_words(metadata)):
        return False, "user_handoff_sensitive_control"
    clear, reason = _page_is_clear(evidence)
    if not clear:
        return False, reason
    # Bare "Submit" is intermediate only on a choice step with no free-text entry.
    # Final application forms keep text fields, so they stay user-owned.
    if label == "submit":
        if not isinstance(evidence, dict) or not evidence.get("has_choice_controls"):
            return False, "user_handoff_ambiguous_progression"
        if evidence.get("has_text_entry"):
            return False, "user_handoff_possible_final_step"
    return True, "allowed_intermediate"


def permits_page_update(evidence):
    """A select or check may let the page post back only on a clear page."""
    return _page_is_clear(evidence)[0]


def _origin(url):
    parts = urlsplit(str(url or ""))
    if parts.scheme == "file":
        return "file:"
    if parts.scheme not in {"http", "https"} or not parts.netloc:
        return ""
    return f"{parts.scheme}://{parts.netloc}".lower()


def _plain_path(value):
    """Path only, decoded and without a trailing slash, so two URLs can be compared."""
    text = unquote(str(value or ""))
    if not text:
        return ""
    if "://" in text:
        text = urlsplit(text).path
    text = text.replace("\\", "/").lower()
    if len(text) > 1:
        text = text.rstrip("/")
    return text


def new_network_permit(
    page_url,
    now=None,
    post_path=None,
    document_path=None,
    document_query="",
    query_exact=False,
    document_any=False,
    document_directory=None,
):
    """One short permit for the single action the gateway just authorized.

    post_path allows one POST to that path. document_path allows one GET
    document navigation to that path. document_any allows one same-origin
    page load when a script moves the page. document_directory limits a
    local file load to the same folder. Nothing else is authorized.
    """
    origin = _origin(page_url)
    if not origin:
        return None
    start = time.monotonic() if now is None else now
    permit = {
        "origin": origin,
        "until": start + PERMIT_SECONDS,
        "post_path": None,
        "post_remaining": 0,
        "document_path": None,
        "document_query": "",
        "query_exact": False,
        "document_any": False,
        "document_directory": None,
        "document_remaining": 0,
        "redirect_remaining": 0,
    }
    if post_path:
        permit["post_path"] = _plain_path(post_path)
        permit["post_remaining"] = 1
        permit["redirect_remaining"] = 2
    if document_path or document_any or document_directory:
        permit["document_path"] = _plain_path(document_path) if document_path else None
        permit["document_query"] = str(document_query or "")
        permit["query_exact"] = bool(query_exact)
        permit["document_any"] = bool(document_any)
        permit["document_directory"] = _plain_path(document_directory) if document_directory else None
        permit["document_remaining"] = 1
        permit["redirect_remaining"] = 2
    return permit


def _document_target_matches(url, permit):
    """The navigation is the one this permit named, not some other page."""
    if permit.get("document_directory"):
        folder = _plain_path(url).rsplit("/", 1)[0]
        return folder == permit.get("document_directory")
    if permit.get("document_any"):
        return True
    if _plain_path(url) != permit.get("document_path"):
        return False
    if permit.get("query_exact"):
        return urlsplit(str(url or "")).query == str(permit.get("document_query") or "")
    return True


def _endpoint(url):
    parts = urlsplit(str(url or ""))
    return f"{parts.path}?{parts.query}"


def _permit_live(permit, now):
    return isinstance(permit, dict) and now <= float(permit.get("until") or 0) and permit.get("origin")


def _same_origin(url, permit):
    return _origin(url) == permit.get("origin")


def _human_challenge(method, resource_type, url, handoff_origin):
    """A same-page OTP or CAPTCHA request. Payment and final submit stay denied.

    The browser cannot prove that a person, rather than a script, sent the
    request. Callers may use this only while automation is already paused.
    """
    if not handoff_origin or _origin(url) != handoff_origin:
        return False
    endpoint = _endpoint(url)
    if _HANDOFF_FORBIDDEN_ENDPOINT.search(endpoint):
        return False
    if not _HANDOFF_CHALLENGE_ENDPOINT.search(endpoint):
        return False
    if method in _SAFE_METHODS:
        return True
    return method == "POST" and resource_type in {"document", "fetch", "xhr"}


def network_decision(method, resource_type, url, permit=None, now=None, redirected=False, opening=False, human_handoff=False, handoff_origin=None, field_xhr=False, page_origin=None, ai_idle=False):
    """Return (allowed, reason) for one browser request.

    GET/HEAD/OPTIONS that only retrieve data are allowed, including
    fetch/XHR, except OTP and payment endpoints. A GET that navigates
    the document is allowed only for the page being opened, for the one
    URL an authorized action named, as the redirect of that action, or
    when the person owns the page because automation is idle or handed off.
    """
    method = str(method or "").upper()
    resource_type = str(resource_type or "").lower()
    endpoint = _endpoint(url)
    moment = time.monotonic() if now is None else now
    if human_handoff and handoff_origin and _origin(url) == handoff_origin:
        if _HANDOFF_FORBIDDEN_ENDPOINT.search(endpoint):
            return False, "network_protected_endpoint"
        # Person may change page with a normal form Submit (GET or POST document).
        if resource_type == "document" and method in _SAFE_METHODS | {"POST"}:
            return True, "allowed_human_navigation"
        # Generate-OTP / captcha refresh are often XHR to oddly named endpoints.
        if _human_challenge(method, resource_type, url, handoff_origin):
            return True, "allowed_human_challenge"
        # Gov portals often POST/GET to *.do or OTP helpers without "otp" in the path.
        if (
            method in _SAFE_METHODS | {"POST"}
            and resource_type in {"fetch", "xhr"}
            and not _HANDOFF_FORBIDDEN_ENDPOINT.search(endpoint)
            and (
                re.search(r"\.do(?:\?|$)", endpoint, re.IGNORECASE)
                or _HANDOFF_CHALLENGE_ENDPOINT.search(endpoint)
            )
        ):
            return True, "allowed_human_ajax"
    elif human_handoff and _human_challenge(method, resource_type, url, handoff_origin):
        return True, "allowed_human_challenge"
    # Automation has stopped. A person may open the next page on this site.
    # Payment, OTP, captcha, and final-submit endpoints stay denied.
    if ai_idle and resource_type == "document" and method in _SAFE_METHODS | {"POST"}:
        idle_origin = _origin(page_origin)
        if idle_origin and _origin(url) == idle_origin:
            if (
                _WRITE_PROTECTED_ENDPOINT.search(endpoint)
                or _HANDOFF_FORBIDDEN_ENDPOINT.search(endpoint)
            ):
                return False, "network_protected_endpoint"
            return True, "allowed_idle_navigation"
    if method in _SAFE_METHODS and resource_type != "document":
        if resource_type in {"fetch", "xhr"} and _READ_PROTECTED_ENDPOINT.search(endpoint):
            return False, "network_protected_endpoint"
        return True, "allowed_read"
    if method in _SAFE_METHODS and resource_type == "document":
        if opening:
            return True, "allowed_open"
        if not _permit_live(permit, moment) or not _same_origin(url, permit):
            return False, "network_navigation_blocked"
        if _WRITE_PROTECTED_ENDPOINT.search(endpoint):
            return False, "network_protected_endpoint"
        if redirected:
            if int(permit.get("redirect_remaining") or 0) <= 0:
                return False, "network_navigation_blocked"
            return True, "allowed_redirect"
        if int(permit.get("document_remaining") or 0) <= 0 or not _document_target_matches(url, permit):
            return False, "network_navigation_blocked"
        return True, "allowed_navigation"
    # A field change may ask the same site for the next dropdown or a
    # validation. That is not a navigation. Document posts, payment, OTP,
    # captcha, and final-submit endpoints stay blocked.
    if (
        field_xhr
        and method == "POST"
        and resource_type in {"fetch", "xhr"}
        and page_origin
        and _origin(url) == _origin(page_origin)
    ):
        if (
            _WRITE_PROTECTED_ENDPOINT.search(endpoint)
            or _HANDOFF_FORBIDDEN_ENDPOINT.search(endpoint)
        ):
            return False, "network_protected_endpoint"
        return True, "allowed_field_xhr"
    if method != "POST" or resource_type not in {"document", "fetch", "xhr"}:
        return False, "network_action_blocked"
    if not _permit_live(permit, moment) or not _same_origin(url, permit):
        return False, "network_action_blocked"
    if int(permit.get("post_remaining") or 0) <= 0 or _plain_path(url) != permit.get("post_path"):
        return False, "network_action_blocked"
    if _WRITE_PROTECTED_ENDPOINT.search(endpoint):
        return False, "network_protected_endpoint"
    return True, "allowed_post"


class ActionGateway:
    """Single fail-closed policy gate shared by every browser mutation path."""

    @staticmethod
    def authorize(action, control=None, page_context="", evidence=None):
        name = str(action.get("action") or "").strip().lower() if isinstance(action, dict) else ""
        # A CAPTCHA elsewhere on the same form must not block an unrelated
        # category select/check. Clicks still fail closed on protected context.
        control_bits = ""
        if isinstance(control, dict):
            control_bits = " ".join(
                str(control.get(key) or "")
                for key in ("label", "name", "id", "placeholder", "aria_label")
            )
        if _PROTECTED_CONTEXT.search(control_bits):
            return False, "user_handoff_protected_page"
        if _PROTECTED_CONTEXT.search(str(page_context or "")) and name == "click":
            return False, "user_handoff_protected_page"
        allowed, reason = classify_action(action, control)
        if evidence is None or name != "click" or not isinstance(control, dict):
            return allowed, reason
        kind = str(control.get("kind") or "").lower()
        if kind in {"a", "link"} or str(control.get("role") or "").lower() == "link":
            if allowed:
                return allowed, reason
            link_ok, link_why = assess_safe_link_navigation(control, evidence)
            if link_ok:
                return True, "allowed_safe_link"
            return allowed, reason
        if allowed or reason == "user_handoff_submit_capable_control":
            progression, why = assess_progression(control, evidence)
            if progression:
                return True, "allowed_intermediate"
            return (allowed, reason) if allowed else (False, why)
        return allowed, reason

    @staticmethod
    def execute(action, control, operation, page_context=""):
        allowed, reason = ActionGateway.authorize(action, control, page_context)
        if not allowed or not callable(operation):
            return False, reason
        try:
            return bool(operation()), "allowed"
        except Exception:
            return False, "user_handoff_action_failed"


def _registration_exception(action, control):
    """Allow one validated registration field. OTP and passwords stay denied."""
    if not isinstance(action, dict) or not isinstance(control, dict):
        return False
    if str(action.get("action") or "").strip().lower() != "type":
        return False
    if action.get("source") != "registration":
        return False
    record_id = action.get("record_id")
    if isinstance(record_id, bool) or not isinstance(record_id, int) or record_id < 1:
        return False
    if str(action.get("value") or "").strip():
        return False
    kind = str(control.get("kind") or "").lower()
    input_type = str(control.get("type") or "").lower()
    if kind not in {"input", "textarea"} or input_type in {
        "password", "hidden", "submit", "button", "reset", "file",
    }:
        return False
    text = " ".join(str(control.get(key) or "") for key in (
        "label", "name", "id", "placeholder", "aria_label",
    )).casefold()
    if re.search(
        r"otp|captcha|password|passcode|one[ -]?time password|payment|pay now|upi|cvv",
        text,
    ):
        return False
    return bool(re.search(
        r"registration|पंजीकरण|otr|candidate account|candidate id|उम्मीदवार|अभ्यर्थी",
        text,
    ))


def is_sarathi_learner_entry_control(control):
    """True only for known Sarathi Learner Licence public-entry controls.

    Requires a verified destination (href/onclick/form_action) to contactless
    eKYC or newLLDet. Generic JS buttons and Submit stay denied.
    """
    if not isinstance(control, dict):
        return False
    label = " ".join(
        str(control.get("label") or control.get("aria_label") or "").split()
    ).casefold()
    if label not in _SARATHI_LL_ENTRY_LABELS:
        return False
    control_type = str(control.get("type") or "").lower()
    if control_type in {"submit", "reset", "image"}:
        return False
    destination = " ".join(
        str(control.get(key) or "")
        for key in ("href", "onclick", "form_action", "form_context")
    )
    return bool(_SARATHI_LL_ENTRY_DEST.search(destination))


def classify_action(action, control=None):
    """Return (allowed, reason); caller must fail closed on malformed input."""
    if not isinstance(action, dict):
        return False, "invalid_action"
    name = str(action.get("action") or "").strip().lower()
    target = str(action.get("target") or "").strip()
    value = str(action.get("value") or "").strip()
    if name not in _ACTIONS:
        return False, "unsupported_action"
    if name == "close":
        return True, "allowed"
    if _registration_exception(action, control):
        return True, "allowed"
    click_label = target.strip().casefold() if name == "click" else ""
    if _SENSITIVE.search(_without_postal_words(" ".join((target, value)))):
        # Exact "Submit" may still be an intermediate choice-step control; the
        # gateway upgrades only when page evidence proves it is not final.
        if not (name == "click" and click_label == "submit"):
            return False, "user_handoff_sensitive_action"
    if not isinstance(control, dict):
        return False, "user_handoff_ambiguous_control"
    control_type = str(control.get("type") or "").lower()
    # row/form_context often include neighboring CAPTCHA text on the same form.
    # Field actions key off the control itself; clicks still use the wider blob.
    own_keys = ("label", "name", "id", "placeholder", "aria_label", "autocomplete")
    wide_keys = own_keys + ("row", "href", "form_context", "onclick")
    kind = str(control.get("kind") or "").lower()
    if kind == "a" or str(control.get("role") or "").lower() == "link":
        kind = "link"
    input_type = str(control.get("type") or "").lower()
    if name == "click":
        metadata = " ".join(str(control.get(key) or "") for key in wide_keys)
        if control_type not in {"submit", "button", "reset", "image"}:
            metadata += " " + control_type
        label = str(control.get("label") or target).strip().casefold()
        if label == "submit":
            return False, "user_handoff_submit_capable_control"
        if _SENSITIVE.search(_without_postal_words(metadata)):
            return False, "user_handoff_sensitive_control"
        from app.legacy_portal import legacy_portal_enabled

        if legacy_portal_enabled() and is_sarathi_learner_entry_control(control):
            return True, "allowed_sarathi_ll_entry"
        if kind == "link" and control.get("href") and label not in {"login", "pay", "payment"}:
            return True, "allowed"
        if label not in _SAFE_NAVIGATION:
            return False, "user_handoff_click_not_allowlisted"
        if kind != "link" and not (kind == "button" and input_type == "button"):
            return False, "user_handoff_submit_capable_control"
        return True, "allowed"
    metadata = " ".join(str(control.get(key) or "") for key in own_keys)
    if control_type not in {"submit", "button", "reset", "image"}:
        metadata += " " + control_type
    # Radio labels such as "Submit via Aadhaar Authentication" are choices, not
    # submit buttons. Strip the bare word before the shared sensitive scan.
    if name in {"select", "check"}:
        metadata = re.sub(r"\bsubmit\b", " ", metadata, flags=re.IGNORECASE)
    if _SENSITIVE.search(_without_postal_words(metadata)):
        return False, "user_handoff_sensitive_control"
    if name == "type":
        if _LOGIN_CONTEXT.search(str(control.get("form_context") or "")):
            return False, "user_handoff_sensitive_control"
        if kind not in {"input", "textarea"} or input_type in {
            "password", "hidden", "submit", "button", "reset", "file"
        }:
            return False, "user_handoff_unsafe_input"
        return True, "allowed"
    if name == "select":
        if kind != "select":
            return False, "user_handoff_ambiguous_control"
        return True, "allowed"
    if name == "check":
        if kind != "input" or input_type not in {"checkbox", "radio"}:
            return False, "user_handoff_ambiguous_control"
        return True, "allowed"
    if name == "attach":
        if kind != "input" or input_type != "file":
            return False, "user_handoff_unsafe_input"
        return True, "allowed"
    return False, "unsupported_action"


def handoff_reason(reason):
    """Human-readable, non-sensitive status for the user interface."""
    labels = {
        "user_handoff_sensitive_action": "This step involves a protected credential, challenge, payment, or submission. Please complete it yourself.",
        "user_handoff_sensitive_control": "This page contains a protected control. Automation has stopped; please review it yourself.",
        "user_handoff_ambiguous_control": "The control could not be identified safely. Please review the page yourself.",
        "user_handoff_click_not_allowlisted": "Only a clearly identified Next or Continue navigation is allowed automatically.",
        "user_handoff_submit_capable_control": "This control can submit a form. Please review and continue yourself.",
        "user_handoff_unsafe_input": "This field is not safe for automatic entry. Please complete it yourself.",
        "user_handoff_protected_page": "This page contains a protected verification or submission step. Please complete it yourself.",
        "network_action_blocked": "A network action was blocked while automation was active. Review and continue yourself.",
        "network_navigation_blocked": "A page change was blocked because it was not an approved step. Please review and continue yourself.",
        "user_handoff_action_failed": "The action could not be completed safely. Please review the page yourself.",
        "stale_page_action": "The page changed after this action was planned. Automation stopped for review.",
        "form_submit_blocked": "A form submission attempt was blocked. Review the page and continue yourself.",
        "user_handoff_ambiguous_progression": "It is not clear that this button only moves to the next step. Please review and continue yourself.",
        "user_handoff_possible_final_step": "This page may be a final, declaration, or payment step. Please review and continue yourself.",
        "network_protected_endpoint": "A protected verification or payment request was blocked. Please complete it yourself.",
        "readback_mismatch": "The value on the page did not match after writing. Please check this field yourself.",
        "user_handoff_active": "Automation has stopped on this page. Please continue yourself.",
        "user_handoff_no_safe_progress": "This page has no safe next step. Please review it yourself.",
        "profile_document_mismatch": "A Profile and document identity mismatch must be corrected on the Profile page before assisted filling can continue.",
    }
    return labels.get(reason, "Automation stopped because this action could not be verified safely.")


# Privacy-sensitive patterns for diagnostic text (labels/titles only — never form values).
_DIAG_PRIVACY = re.compile(
    r"("
    r"\b\d{10}\b|"  # mobile-like
    r"\b\d{12}\b|"  # aadhaar-like
    r"\b\d{4}\s?\d{4}\s?\d{4}\b|"
    r"\b[A-Z]{5}\d{4}[A-Z]\b|"  # PAN-like
    r"\b(otp|aadhaar|aadhar|pan|password|passcode|captcha|cookie|token|bearer)\b"
    r")",
    re.IGNORECASE,
)


def browser_error_log_path():
    """Repo log for Edge launch/navigation failures. Not under LocalAppData."""
    from app.runtime_config import REPO_ROOT

    folder = REPO_ROOT / "diagnostics"
    folder.mkdir(parents=True, exist_ok=True)
    return folder / "browser_errors.log"


def _condition_text(value, limit=180):
    """Keep a pause condition readable. Drop long digit runs, not the condition word."""
    text = " ".join(str(value or "").split())
    text = re.sub(r"\d{6,}", "#", text)
    return text[:limit]


def append_auto_resume_log(decision, page_url="", **extra):
    """Record one idle-handoff decision. Never writes OTP values or cookies."""
    try:
        url_text = sanitize_diagnostic_url(page_url)
        if _DIAG_PRIVACY.search(url_text):
            url_text = "[redacted]"
        record = {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "auto_resume_decision": str(decision or "")[:40],
            "page_url": url_text,
        }
        for key in ("protected", "saw_pause", "pause_url"):
            if key not in extra:
                continue
            value = extra.get(key)
            if key == "pause_url":
                record[key] = sanitize_diagnostic_url(value)
            elif isinstance(value, bool):
                record[key] = value
            else:
                record[key] = _condition_text(value, 80)
        _append_diag_jsonl("auto_resume.jsonl", record)
    except Exception:
        return


def append_network_guard_log(method, resource_type, url, outcome, reason):
    """One guard decision. No cookies, bodies, or typed secrets."""
    try:
        url_text = sanitize_diagnostic_url(url)
        url_text = re.sub(r"\d{6,}", "#", url_text)
        record = {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "method": str(method or "").upper()[:12],
            "resource": str(resource_type or "").lower()[:24],
            "outcome": "continue" if outcome == "continue" else "abort",
            "reason": _condition_text(reason, 80),
            "url": url_text[:300],
        }
        _append_diag_jsonl("network_guard.jsonl", record)
    except Exception:
        return


def _append_diag_jsonl(name, record):
    path = diagnostics_dir() / name
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(record, ensure_ascii=True) + "\n")


def append_browser_error_log(stage, url, error, *, blocked=False, submission_blocked=False):
    """Append one browser failure. Never raise, and never write cookie or OTP text."""
    try:
        message = " ".join(str(error or "").split())
        if _DIAG_PRIVACY.search(message):
            message = "[redacted]"
        line = (
            f"{datetime.now(timezone.utc).isoformat()} "
            f"stage={stage} url={sanitize_diagnostic_url(url)} "
            f"blocked={bool(blocked)} submission_blocked={bool(submission_blocked)} "
            f"error={type(error).__name__}: {message[:500]}\n"
        )
        with browser_error_log_path().open("a", encoding="utf-8") as handle:
            handle.write(line)
    except Exception:
        return
    return browser_error_log_path()


def diagnostics_dir():
    """Directory for local safety-pause JSONL. Override with FORMBHARAT_DIAGNOSTICS_DIR."""
    configured = os.environ.get("FORMBHARAT_DIAGNOSTICS_DIR", "").strip()
    if configured:
        return Path(configured)
    base = os.environ.get("LOCALAPPDATA") or os.environ.get("TEMP") or "."
    return Path(base) / "FormBharat" / "diagnostics"


def sanitize_diagnostic_url(url):
    """Keep host+path only. Drop query/fragment (may hold tokens)."""
    parts = urlsplit(str(url or "").strip())
    if parts.scheme and parts.netloc:
        return f"{parts.scheme}://{parts.netloc}{parts.path or '/'}"
    if parts.path:
        return parts.path
    return ""


def sanitize_diagnostic_text(value, limit=120):
    """Short public label/title text. Redact privacy-looking tokens."""
    text = " ".join(str(value or "").split())
    if not text:
        return ""
    if _DIAG_PRIVACY.search(text):
        return "[redacted]"
    return text[:limit]


def build_safety_pause_record(
    *,
    pause_reason,
    page_url="",
    page_title="",
    action="",
    target="",
    control=None,
    decision="denied",
    protected_trigger="",
):
    """Build one redacted pause record. Never includes form field values."""
    info = control if isinstance(control, dict) else {}
    # Prefer visible labels only — never input .value (may hold private data).
    label = info.get("label") or info.get("aria_label") or target or ""
    href = info.get("href") or ""
    kind = str(info.get("kind") or "")
    control_type = str(info.get("type") or "")
    reason = str(pause_reason or "").strip() or "unknown"
    return {
        "timestamp": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "page_url": sanitize_diagnostic_url(page_url),
        "page_title": sanitize_diagnostic_text(page_title, 160),
        "proposed_action": str(action or "").strip()[:40],
        "target_label": sanitize_diagnostic_text(label, 120),
        "target_href": sanitize_diagnostic_url(href),
        "target_kind": sanitize_diagnostic_text(kind, 40),
        "target_type": sanitize_diagnostic_text(control_type, 40),
        "pause_reason": sanitize_diagnostic_text(reason, 80),
        "safety_decision": str(decision or "denied")[:40],
        "handoff_message": sanitize_diagnostic_text(handoff_reason(reason), 240),
        "protected_trigger": _condition_text(protected_trigger, 300),
    }


def append_safety_pause_diagnostic(record):
    """Append one JSONL line. Failures never raise into the browser path."""
    if not isinstance(record, dict):
        return None
    try:
        folder = diagnostics_dir()
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / "safety_pauses.jsonl"
        line = json.dumps(record, ensure_ascii=False, separators=(",", ":"))
        with path.open("a", encoding="utf-8") as handle:
            handle.write(line + "\n")
        _LOG.info(
            "safety_pause reason=%s action=%s label=%s url=%s",
            record.get("pause_reason"),
            record.get("proposed_action"),
            record.get("target_label"),
            record.get("page_url"),
        )
        return path
    except Exception:
        _LOG.exception("safety pause diagnostic write failed")
        return None


def build_resume_diagnostic(**values):
    """Build a privacy-safe Resume trace from categorical/boolean evidence only."""
    allowed = {
        "session_found", "same_session", "same_page", "page_category", "resume_decision",
        "resume_when_clear_called", "stop_reason", "observation_started",
        "fill_cycle_started", "readback_reached", "reopened",
    }
    record = {key: values.get(key) for key in allowed}
    record["timestamp"] = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    # Fail closed if a caller accidentally supplies free-form text in a category.
    categories = {"otp_challenge", "captcha_challenge", "application_form", "other_form", "stale_or_error", "unavailable", "unknown"}
    if record.get("page_category") not in categories:
        record["page_category"] = "unknown"
    for key in ("session_found", "same_session", "same_page", "resume_when_clear_called", "observation_started", "fill_cycle_started", "readback_reached", "reopened"):
        record[key] = bool(record.get(key))
    for key in ("resume_decision", "stop_reason"):
        reason = str(record.get(key) or "")
        record[key] = reason[:64] if re.fullmatch(r"[A-Za-z0-9_]{1,64}", reason) else "unknown"
    return record


def append_resume_diagnostic(record):
    """Append one categorical Resume event; diagnostics never interrupt the flow."""
    if not isinstance(record, dict):
        return None
    try:
        folder = diagnostics_dir()
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / "resume_attempts.jsonl"
        with path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(record, ensure_ascii=False, separators=(",", ":")) + "\n")
        return path
    except Exception:
        _LOG.exception("resume diagnostic write failed")
        return None
