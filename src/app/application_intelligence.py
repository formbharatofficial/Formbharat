"""One application reader for every kind of online form.

Recruitment, admission, scholarship, certificate, government-service,
scheme and private-job notices use this path. A kind is kept only when
the pages say it. Eligibility still comes from the existing engine, and
a field is filled only when the shared field reader names one profile value.
"""

import re

from app.field_understanding import understand_field
from app.pdf_extract import extract_pdf
from app.recruitment_intelligence import (
    check_documents,
    evaluate_notice,
    understand_pages,
)


_PRIMARY_KINDS = (
    ("recruitment", re.compile(r"\brecruitment\b|\bvacancies\b|employment notification|\bCEN\b", re.IGNORECASE)),
    ("scholarship", re.compile(r"\bscholarship\b", re.IGNORECASE)),
    ("admission", re.compile(r"\badmission\b", re.IGNORECASE)),
    ("identity_service", re.compile(r"permanent account number|pan card|\bpassport\b", re.IGNORECASE)),
    ("scheme", re.compile(r"\bscheme\b", re.IGNORECASE)),
    ("private_job", re.compile(r"job application|private employer", re.IGNORECASE)),
    ("education", re.compile(r"\bentrance examination\b|\bentrance test\b", re.IGNORECASE)),
)
_CERTIFICATE = re.compile(r"\b(?:caste|income|domicile)\s+certificate\b", re.IGNORECASE)
_DOCUMENT_BLOCK = {"missing", "mismatch", "review", "expired"}


def read_pdf(path, model=None):
    """Read one PDF and the application rules its pages actually state."""
    extracted = extract_pdf(path)
    if not extracted.get("ok"):
        return {"ok": False, "failure": extracted.get("failure") or "extraction_failed", "reading": None, "extraction": extracted}
    reading = read_notice(extracted.get("pages") or [], source=extracted.get("source") or "", model=model)
    reading["digest"] = extracted.get("digest") or ""
    reading["quality"] = extracted.get("quality") or {"review": False, "reason": ""}
    reading["method"] = extracted.get("method") or ""
    return {"ok": True, "failure": "", "reading": reading, "extraction": extracted}


def read_notice(pages, source="", model=None):
    """Classify a notice and keep the cited rules from the shared reader."""
    notice = understand_pages(pages, source=source, model=model)
    kind, conflict = _kind(pages)
    return {
        "source": source,
        "kind": kind,
        "conflict": conflict,
        "notice": notice,
        "requirements": _requirements(notice),
    }


def decide(reading, profile, documents=None, post=""):
    """Return one decision. Missing evidence never becomes eligible."""
    if not isinstance(reading, dict) or not isinstance(profile, dict):
        return _decision("withheld", "The notice or the profile is missing.")
    if reading.get("conflict") or not reading.get("kind"):
        return _decision("withheld", "The pages name more than one application kind.")
    notice = reading.get("notice") or {}
    evaluated = evaluate_notice(notice, profile, post=post)
    checked = check_documents(notice, documents or [], profile)
    base = {
        "kind": reading.get("kind"),
        "requirements": reading.get("requirements") or [],
        "documents": checked,
        "eligibility": evaluated.get("eligibility"),
        "clarifications": evaluated.get("clarifications") or [],
        "application_close": evaluated.get("application_close") or "",
        "age_cutoff": evaluated.get("age_cutoff") or "",
    }
    if evaluated.get("decision") == "withheld":
        base.update(_decision("withheld", evaluated.get("reason") or "A cited rule is incomplete."))
        return base
    status = (evaluated.get("eligibility") or {}).get("status")
    mapped = {"met": "eligible", "not_met": "ineligible", "unknown": "unknown"}.get(status, "withheld")
    income = (notice.get("income") or {}).get("value") if isinstance(notice.get("income"), dict) else None
    ceiling = income.get("maximum") if isinstance(income, dict) else None
    stated_income = profile.get("family_income")
    if mapped == "eligible" and isinstance(ceiling, int):
        if isinstance(stated_income, bool) or not isinstance(stated_income, (int, float)):
            mapped = "needs_confirmation"
            reason = "The notice states a family-income limit and the profile has no family income."
        elif stated_income > ceiling:
            mapped = "ineligible"
            reason = "The stated family income is above the limit written in the notice."
        else:
            reason = evaluated.get("reason") or ""
    else:
        reason = evaluated.get("reason") or ""
    if mapped == "eligible" and any(item.get("status") in _DOCUMENT_BLOCK for item in checked.get("documents") or []):
        mapped = "needs_confirmation"
        reason = "A required document is missing, unreadable, expired, or does not match the profile."
    elif mapped == "withheld":
        reason = "The eligibility result was not an explicit comparison."
    base.update(_decision(mapped, reason))
    return base


def fill_value(field, profile, documents=None):
    """Choose a saved value only when the field reader names its owner."""
    understood = understand_field(field, profile=profile, documents=documents)
    key = str(understood.get("profile_key") or "")
    if understood.get("ambiguous") or not key or not isinstance(profile, dict):
        return {
            "fill": False,
            "profile_key": "",
            "value": "",
            "reason": understood.get("reason") or "The field does not name one saved value.",
        }
    return {
        "fill": True,
        "profile_key": key,
        "value": profile.get(key, ""),
        "reason": "",
    }


def _decision(name, reason):
    return {"decision": name, "reason": reason}


def _kind(pages):
    focus = []
    for page in pages or []:
        lines = [line.strip() for line in str(page.get("text") or "").splitlines() if line.strip()]
        if lines:
            focus.extend(lines[:8])
            break
    for index, page in enumerate(pages or []):
        if index > 1:
            continue
        for block in page.get("blocks") or []:
            if block.get("kind") == "heading":
                focus.append(str(block.get("text") or ""))
    text = "\n".join(focus)
    found = [name for name, pattern in _PRIMARY_KINDS if pattern.search(text)]
    if set(found) == {"admission", "education"}:
        return "admission", False
    if set(found) == {"scholarship", "scheme"}:
        return "scholarship", False
    if len(found) > 1:
        return "", True
    if len(found) == 1:
        return found[0], False
    if _CERTIFICATE.search(text):
        return "certificate", False
    return "generic", False


def _requirements(notice):
    rows = []
    for rule in notice.get("rules") or []:
        if rule.get("field") in {"model_quote", "annexure"}:
            continue
        evidence = dict(rule.get("evidence") or {})
        rows.append({
            "id": "r{0}".format(len(rows) + 1),
            "type": rule.get("field"),
            "value": rule.get("value"),
            "status": _evidence_status(rule),
            "evidence": evidence,
        })
    return rows


def _evidence_status(rule):
    """Python assigns the evidence state. The model does not."""
    field = rule.get("field")
    value = rule.get("value")
    if field == "course" and not (value or {}).get("levels"):
        return "NEEDS_CONFIRMATION"
    if field == "fee" and (value or {}).get("partial"):
        return "NEEDS_CONFIRMATION"
    if field == "applicant_condition":
        return "NEEDS_CONFIRMATION"
    confidence = str((rule.get("evidence") or {}).get("confidence") or "")
    if confidence == "low":
        return "PARTIALLY_VERIFIED"
    return "VERIFIED"


def identity_conflict(requested_authority, pages):
    """A downloaded file from another institution is not the requested source."""
    wanted = " ".join(str(requested_authority or "").casefold().split())
    if not wanted:
        return False
    focus = []
    for index, page in enumerate(pages or []):
        if index < 2:
            focus.append(str(page.get("text") or ""))
        for block in page.get("blocks") or []:
            if block.get("kind") in {"heading", "annexure"}:
                focus.append(str(block.get("text") or ""))
    folded = "\n".join(focus).casefold()
    aliases = (
        ("banaras hindu university", "bhu"),
        ("university of delhi", "delhi university"),
    )
    for group in aliases:
        if wanted in group or any(name in wanted for name in group):
            return not any(name in folded for name in group)
    tokens = [
        token for token in re.findall(r"[a-z]{4,}", wanted)
        if token not in {"university", "college", "admission", "bulletin", "official"}
    ]
    if not tokens:
        return wanted not in folded
    return not any(token in folded for token in tokens)


def accept_document(path, requested_authority="", requested_year="", model=None):
    """Read a PDF and reject it when it is not the requested source."""
    result = read_pdf(path, model=model)
    if not result.get("ok"):
        return result
    pages = (result.get("extraction") or {}).get("pages") or []
    if identity_conflict(requested_authority, pages):
        result["ok"] = False
        result["failure"] = "source_mismatch"
        result["reading"]["accepted"] = False
        result["reading"]["rejection"] = "source_mismatch"
        return result
    year = str(requested_year or "").strip()
    if year:
        early = "\n".join(str(page.get("text") or "") for page in pages[:3])
        if year not in early:
            result["ok"] = False
            result["failure"] = "year_mismatch"
            result["reading"]["accepted"] = False
            result["reading"]["rejection"] = "year_mismatch"
            return result
    result["reading"]["accepted"] = True
    result["reading"]["rejection"] = ""
    return result


def describe_download_failure(error, status=None):
    """Name the failure class without disabling certificate checks."""
    text = str(error or "")
    folded = text.casefold()
    if status == 503 or "503" in text:
        return "http"
    if isinstance(status, int) and status >= 400:
        return "http"
    if "certificate" in folded or "ssl" in folded or "tls" in folded or "untrusted" in folded:
        return "tls"
    if "name or service not known" in folded or "getaddrinfo" in folded or "nodename" in folded:
        return "dns"
    if "timed out" in folded or "timeout" in folded:
        return "timeout"
    return "download"


def fetch_official_pdf(url, destination, opener=None):
    """Download one PDF with normal certificate verification.

    `opener` is a test hook. The default opener uses the platform trust store.
    """
    import urllib.error
    import urllib.request

    target = str(url or "").strip()
    record = {"ok": False, "url": target, "status": None, "failure": "", "path": destination, "bytes": 0}
    if not target.lower().startswith("https://"):
        record["failure"] = "source_rejected"
        return record
    open_url = opener or urllib.request.urlopen
    try:
        response = open_url(target, timeout=25)
        status = getattr(response, "status", None)
        record["status"] = status
        payload = response.read()
    except urllib.error.HTTPError as error:
        record["status"] = error.code
        record["failure"] = describe_download_failure(error, error.code)
        return record
    except Exception as error:
        record["failure"] = describe_download_failure(error)
        return record
    if not payload.startswith(b"%PDF"):
        record["failure"] = "not_pdf"
        return record
    with open(destination, "wb") as handle:
        handle.write(payload)
    record["ok"] = True
    record["bytes"] = len(payload)
    record["failure"] = ""
    return record
