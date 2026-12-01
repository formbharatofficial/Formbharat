"""Read-only Staff Selection Commission notice adapter.

The transport is injected. This module does not open a socket, and a
retrieved document is not marked verified.
"""

import re
from datetime import date, datetime, timezone
from html.parser import HTMLParser

from app.vacancy_adapters.base import OfficialSourceAdapter
from app.vacancy_sources import get_source, host_matches

_ISO_DATE = re.compile(r"\d{4}-\d{2}-\d{2}")
_COUNT = re.compile(r"\d{1,7}")
_PDF_STRING = re.compile(r"\((?:\\.|[^\\)])*\)")

_PDF_KEYS = {
    "TITLE": "title",
    "NOTICE_ID": "notice_id",
    "PUBLISHED": "published",
    "APPLICATION_START": "application_start",
    "APPLICATION_END": "application_end",
    "NOTIFICATION_URL": "notification_url",
    "APPLICATION_URL": "application_url",
    "POST_NAME": "post_name",
    "TOTAL_VACANCIES": "total_vacancies",
    "QUALIFICATION": "qualification",
    "MINIMUM_AGE": "minimum_age",
    "MAXIMUM_AGE": "maximum_age",
    "APPLICATION_FEE": "application_fee",
}

_HTML_FIELDS = {
    "notice-id": "notice_id",
    "published": "published",
    "application-start": "application_start",
    "application-end": "application_end",
    "notification-url": "notification_url",
    "application-url": "application_url",
    "post-name": "post_name",
    "total-vacancies": "total_vacancies",
    "qualification": "qualification",
    "minimum-age": "minimum_age",
    "maximum-age": "maximum_age",
    "application-fee": "application_fee",
}


class _NoticeHTML(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.title = ""
        self.fields = {}
        self._field = ""
        self._in_title = False
        self._buffer = []

    def handle_starttag(self, tag, attrs):
        mapping = dict(attrs)
        if tag == "h1":
            self._in_title = True
            self._buffer = []
        field = str(mapping.get("data-field") or "").strip().lower()
        if field in _HTML_FIELDS:
            self._field = field
            self._buffer = []

    def handle_data(self, data):
        if self._in_title or self._field:
            self._buffer.append(data)

    def handle_endtag(self, tag):
        text = " ".join("".join(self._buffer).split())
        if self._in_title and tag == "h1":
            self.title = text
            self._in_title = False
            self._buffer = []
        elif self._field and tag in {"p", "span", "dd", "li", "td"}:
            self.fields.setdefault(self._field, text)
            self._field = ""
            self._buffer = []


def _clean(value):
    return " ".join(str(value or "").split())


def _pdf_literals(body):
    text = body.decode("latin-1", errors="ignore")
    found = []
    for match in _PDF_STRING.finditer(text):
        literal = match.group(0)[1:-1]
        literal = literal.replace(r"\(", "(").replace(r"\)", ")").replace(r"\\", "\\")
        found.append(literal)
    return found


def _explicit_date(value):
    """Return (date, ambiguous). Only a real ISO date is kept."""
    text = _clean(value)
    if not text:
        return "", False
    if not _ISO_DATE.fullmatch(text):
        return "", True
    try:
        date.fromisoformat(text)
    except ValueError:
        return "", True
    return text, False


def _explicit_count(value):
    text = _clean(value)
    if not text:
        return "", False
    if not _COUNT.fullmatch(text):
        return "", True
    return str(int(text)), False


def _official_url(value):
    text = _clean(value)
    if not text:
        return "", False
    source = get_source("ssc")
    domains = source.get("official_domains") or ()
    if text.lower().startswith(("https://", "http://")) and any(
        host_matches(text, domain) for domain in domains
    ):
        return text, False
    return "", True


class SscAdapter(OfficialSourceAdapter):
    """Normalize one SSC document. The recruitment board is fixed to SSC."""

    source_id = "ssc"

    def retrieve(self, url, retrieved_at=""):
        from app.vacancy import record_source_retrieval

        when = _clean(retrieved_at) or datetime.now(timezone.utc).isoformat()
        source_url = _clean(url)
        if not self.accepted_url(source_url):
            return record_source_retrieval(self._result(
                source_url, when, "failed", reason="URL is not an official SSC address",
            ))
        try:
            response = self.transport.fetch(source_url)
        except Exception:
            return record_source_retrieval(self._result(
                source_url, when, "failed", reason="transport failed",
            ))
        if not isinstance(response, dict):
            return record_source_retrieval(self._result(
                source_url, when, "failed", reason="transport response was not a document",
            ))
        status_code = response.get("status_code", 0)
        body = response.get("body", b"")
        if isinstance(body, str):
            body = body.encode("utf-8")
        if status_code != 200 or not isinstance(body, (bytes, bytearray)):
            return record_source_retrieval(self._result(
                source_url, when, "failed", reason="document was not retrieved",
            ))
        content_type = _clean(response.get("content_type")).lower()
        try:
            parsed = _parse_document(body, content_type)
        except ValueError:
            return record_source_retrieval(self._result(
                source_url, when, "failed", reason="document could not be read",
                content_type=content_type,
            ))
        status, reason = _retrieval_status(parsed)
        record = None
        if status == "success":
            record = _vacancy_record(parsed, source_url)
        return record_source_retrieval(self._result(
            source_url,
            when,
            status,
            reason=reason,
            content_type=content_type,
            published=parsed.get("published") or "",
            record=record,
        ))

    def _result(self, source_url, retrieved_at, status, reason, content_type="", published="", record=None):
        evidence = {
            "source_url": source_url,
            "retrieved_at": retrieved_at,
            "content_type": content_type,
            "publication_date": published,
            "reason": reason,
        }
        return {
            "source_id": self.source_id,
            "source_url": source_url,
            "retrieved_at": retrieved_at,
            "retrieval_status": status,
            "evidence": evidence,
            "record": record,
        }


def _parse_document(body, content_type):
    raw = bytes(body)
    if "pdf" in content_type or raw.startswith(b"%PDF"):
        return _parse_pdf(raw)
    if "html" in content_type or raw.lstrip().startswith(b"<"):
        return _parse_html(raw)
    raise ValueError("document could not be read")


def _parse_pdf(body):
    if not body.startswith(b"%PDF"):
        raise ValueError("document could not be read")
    fields = {}
    for literal in _pdf_literals(body):
        if ":" not in literal:
            continue
        key, value = literal.split(":", 1)
        mapped = _PDF_KEYS.get(key.strip().upper())
        if mapped and mapped not in fields:
            fields[mapped] = value.strip()
    if not fields:
        raise ValueError("document could not be read")
    return fields


def _parse_html(body):
    parser = _NoticeHTML()
    try:
        parser.feed(body.decode("utf-8", errors="replace"))
        parser.close()
    except Exception as error:
        raise ValueError("document could not be read") from error
    fields = {_HTML_FIELDS[key]: value for key, value in parser.fields.items()}
    if parser.title and not fields.get("title"):
        fields["title"] = parser.title
    if not fields.get("title") and not fields.get("notice_id"):
        raise ValueError("document could not be read")
    return fields


def _retrieval_status(fields):
    ambiguous = False
    for key in ("application_start", "application_end", "published"):
        kept, unclear = _explicit_date(fields.get(key))
        fields[key] = kept
        ambiguous = ambiguous or unclear
    for key in ("total_vacancies", "minimum_age", "maximum_age", "application_fee"):
        kept, unclear = _explicit_count(fields.get(key))
        fields[key] = kept
        ambiguous = ambiguous or unclear
    for key in ("notification_url", "application_url"):
        kept, unclear = _official_url(fields.get(key))
        fields[key] = kept
        ambiguous = ambiguous or unclear
    title = _clean(fields.get("title"))
    notice_id = _clean(fields.get("notice_id"))
    fields["title"] = title
    fields["notice_id"] = notice_id
    if not title:
        return "failed", "notice title was not found"
    if ambiguous or not notice_id:
        reason = "notice id was not found" if not notice_id else "a stated value was ambiguous"
        return "partial", reason
    return "success", "notice metadata was read"


def _vacancy_record(fields, source_url):
    source = get_source("ssc")
    notification = fields.get("notification_url") or source_url
    application = fields.get("application_url") or ""
    if application.casefold().rstrip("/") == notification.casefold().rstrip("/"):
        application = ""
    return {
        "title": fields.get("title") or "",
        "organization": source.get("source_name") or "Staff Selection Commission",
        "category": "SSC",
        "official_link": notification,
        "notification_url": notification,
        "application_url": application,
        "application_start": fields.get("application_start") or "",
        "application_end": fields.get("application_end") or "",
        "notice_id": fields.get("notice_id") or "",
        "post_name": _clean(fields.get("post_name")),
        "total_vacancies": fields.get("total_vacancies") or "",
        "qualification": _clean(fields.get("qualification")),
        "minimum_age": fields.get("minimum_age") or "",
        "maximum_age": fields.get("maximum_age") or "",
        "application_fee": fields.get("application_fee") or "",
        "source_id": "ssc",
        "source_name": source.get("source_name") or "",
        "registration_board": "ssc",
    }
