"""Parse a public SSC notice index without writing a vacancy database.

Only an explicit PDF link on ssc.gov.in is returned. Numeric dates such as
12/10/2026 stay blank because the day and month order is not explicit.
"""

import re
from datetime import datetime, timezone
from urllib.parse import urljoin

from bs4 import BeautifulSoup

from app.vacancy_adapters.base import TransportFailure
from app.vacancy_adapters.http_transport import validate_ssc_https_url

_MONTHS = {
    "january": 1, "february": 2, "march": 3, "april": 4, "may": 5, "june": 6,
    "july": 7, "august": 8, "september": 9, "october": 10, "november": 11, "december": 12,
    "jan": 1, "feb": 2, "mar": 3, "apr": 4, "jun": 6, "jul": 7, "aug": 8,
    "sep": 9, "sept": 9, "oct": 10, "nov": 11, "dec": 12,
}
_MONTH_NAMES = "|".join(sorted(_MONTHS, key=len, reverse=True))
_DAY_MONTH = re.compile(
    rf"\b(\d{{1,2}})(?:st|nd|rd|th)?\s+({_MONTH_NAMES})\s+(\d{{4}})\b",
    re.IGNORECASE,
)
_MONTH_DAY = re.compile(
    rf"\b({_MONTH_NAMES})\s+(\d{{1,2}})(?:st|nd|rd|th)?,?\s+(\d{{4}})\b",
    re.IGNORECASE,
)
_NOTICE_LABEL = re.compile(
    r"\b(?:notice|advertisement|advt|notification)\s*(?:no\.?|number)\s*[:\-]\s*([A-Za-z0-9][A-Za-z0-9./-]{2,40})",
    re.IGNORECASE,
)
_NUMERIC_DATE = re.compile(r"\b\d{1,2}[./-]\d{1,2}[./-]\d{4}\b")


def _iso_from_month(day, month, year):
    try:
        return datetime(int(year), _MONTHS[month.casefold()], int(day)).date().isoformat()
    except (KeyError, ValueError):
        return ""


def unambiguous_date(text):
    """Return an ISO date only when the month is written as a word."""
    found = _DAY_MONTH.search(text or "")
    if found:
        return _iso_from_month(found.group(1), found.group(2), found.group(3))
    found = _MONTH_DAY.search(text or "")
    if found:
        return _iso_from_month(found.group(2), found.group(1), found.group(3))
    return ""


def explicit_notice_id(text):
    found = _NOTICE_LABEL.search(text or "")
    if not found:
        return ""
    return found.group(1).strip(" .")


def parse_ssc_notice_index(body, base_url):
    """Read notice titles and official PDF links from one HTML document."""
    if isinstance(body, bytes):
        html = body.decode("utf-8", errors="replace")
    else:
        html = str(body or "")
    try:
        soup = BeautifulSoup(html, "html.parser")
    except Exception as error:
        raise ValueError("document could not be read") from error
    for tag in soup.find_all(["script", "style", "noscript"]):
        tag.decompose()
    notices = []
    seen = set()
    for anchor in soup.find_all("a", href=True):
        href = urljoin(base_url, str(anchor.get("href") or "").strip())
        try:
            checked = validate_ssc_https_url(href)
        except TransportFailure:
            continue
        if not urlsplit_path(checked).lower().endswith(".pdf"):
            continue
        if checked in seen:
            continue
        seen.add(checked)
        title = " ".join(anchor.get_text(" ", strip=True).split())
        parent = anchor.parent.get_text(" ", strip=True) if anchor.parent else title
        context = " ".join(str(parent).split())
        notices.append({
            "title": title,
            "notice_id": explicit_notice_id(context),
            "publication_date": unambiguous_date(context),
            "date_left_blank": "" if unambiguous_date(context) else (_NUMERIC_DATE.search(context).group(0) if _NUMERIC_DATE.search(context) else ""),
            "pdf_url": checked,
        })
    return notices


def urlsplit_path(url):
    from urllib.parse import urlsplit
    return urlsplit(url).path or ""


def dry_run_notice_index(transport, index_url, retrieved_at=""):
    """Fetch one index document and parse it. This does not open a database."""
    when = retrieved_at or datetime.now(timezone.utc).isoformat()
    report = {
        "requested_url": index_url,
        "final_url": "",
        "http_status": None,
        "content_type": "",
        "response_size": 0,
        "retrieved_at": when,
        "retrieval_outcome": "failed",
        "parsing_outcome": "not parsed",
        "notices": [],
        "database_write": False,
        "failure_phase": "",
        "exception_type": "",
        "exception_message": "",
        "ssl_exception_type": "",
        "openssl_verify_code": None,
        "openssl_verify_message": "",
        "openssl_reason": "",
    }
    try:
        response = transport.fetch(index_url)
    except TransportFailure as error:
        report["parsing_outcome"] = str(error)
        report["failure_phase"] = getattr(error, "phase", "")
        report["exception_type"] = getattr(error, "original_type", "")
        report["exception_message"] = getattr(error, "original_message", "")
        report["ssl_exception_type"] = getattr(error, "ssl_exception_type", "")
        report["openssl_verify_code"] = getattr(error, "openssl_verify_code", None)
        report["openssl_verify_message"] = getattr(error, "openssl_verify_message", "")
        report["openssl_reason"] = getattr(error, "openssl_reason", "")
        return report
    report["failure_phase"] = "http"
    if not isinstance(response, dict):
        report["parsing_outcome"] = "transport response was not a document"
        return report
    report["final_url"] = response.get("final_url") or ""
    report["http_status"] = response.get("status_code")
    report["content_type"] = response.get("content_type") or ""
    report["response_size"] = int(response.get("size") or 0)
    if response.get("status_code") != 200:
        report["parsing_outcome"] = "HTTP status was not 200"
        return report
    if "html" not in report["content_type"]:
        report["parsing_outcome"] = "content type is not HTML"
        return report
    try:
        notices = parse_ssc_notice_index(response.get("body") or b"", report["final_url"] or index_url)
    except ValueError:
        report["parsing_outcome"] = "document could not be read"
        return report
    report["notices"] = notices
    if notices:
        report["retrieval_outcome"] = "success"
        report["parsing_outcome"] = "notice links were read"
    else:
        report["retrieval_outcome"] = "partial"
        report["parsing_outcome"] = "no explicit SSC PDF link was found"
    report["body"] = response.get("body") or b""
    return report
