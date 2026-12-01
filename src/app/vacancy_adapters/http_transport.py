"""GET-only HTTPS transport for the official SSC host.

Redirects are checked before they are followed. This module does not send
a request body, cookies, or credentials.
"""

import ipaddress
import re
import socket
import ssl
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import HTTPSHandler, HTTPRedirectHandler, ProxyHandler, Request, build_opener

from app.vacancy_adapters.base import TransportFailure
from app.vacancy_sources import get_source, host_matches

USER_AGENT = "FormBharatReadOnly/1.0 (single public notice dry-run)"
MAX_RESPONSE_BYTES = 1_500_000
TIMEOUT_SECONDS = 15
MAX_REDIRECTS = 3
_SECRET_TEXT = re.compile(
    r"(?i)\b(cookie|authorization|proxy-authorization|set-cookie|password|secret|bearer)\s*[:=]\s*\S+"
)


def validate_ssc_https_url(url):
    """Accept only HTTPS on the registered SSC domain. Raise otherwise."""
    text = " ".join(str(url or "").split())
    if not text or any(character.isspace() for character in text):
        raise TransportFailure("URL is not an official SSC address")
    try:
        parts = urlsplit(text)
    except ValueError as error:
        raise TransportFailure("URL is not an official SSC address") from error
    if parts.scheme != "https":
        raise TransportFailure("only HTTPS is allowed")
    if parts.username or parts.password:
        raise TransportFailure("URL credentials are not allowed")
    host = (parts.hostname or "").casefold().rstrip(".")
    if not host:
        raise TransportFailure("URL is not an official SSC address")
    try:
        ipaddress.ip_address(host)
    except ValueError:
        pass
    else:
        raise TransportFailure("IP addresses are not allowed")
    if parts.port not in (None, 443):
        raise TransportFailure("only port 443 is allowed")
    source = get_source("ssc")
    domains = (source or {}).get("official_domains") or ()
    if not any(host_matches(text, domain) for domain in domains):
        raise TransportFailure("URL is not an official SSC address")
    return text


class SscRedirectHandler(HTTPRedirectHandler):
    """Follow a redirect only when the next URL is still official SSC HTTPS."""

    max_redirections = MAX_REDIRECTS

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if code not in (301, 302, 303, 307, 308):
            raise TransportFailure("redirect was not followed")
        checked = validate_ssc_https_url(newurl)
        return Request(
            checked,
            method="GET",
            headers={"User-Agent": USER_AGENT, "Accept": "text/html,application/pdf;q=0.9"},
        )


def _safe_text(value):
    """Keep an exception message. Drop credential-like assignments."""
    text = " ".join(str(value or "").split())
    text = _SECRET_TEXT.sub(lambda match: match.group(1) + "=<withheld>", text)
    return text[:500]


def _exception_chain(error):
    chain = []
    current = error
    while isinstance(current, BaseException) and current not in chain and len(chain) < 6:
        chain.append(current)
        reason = getattr(current, "reason", None)
        if isinstance(reason, BaseException):
            current = reason
            continue
        current = current.__cause__
    return chain


def _ssl_diagnostic(error):
    """Read OpenSSL fields when Python attached them. Leave them blank otherwise."""
    ssl_type = ""
    verify_code = None
    verify_message = ""
    openssl_reason = ""
    for item in _exception_chain(error):
        if isinstance(item, ssl.SSLError) and not ssl_type:
            ssl_type = type(item).__name__
        code = getattr(item, "verify_code", None)
        if verify_code is None and isinstance(code, int):
            verify_code = code
        message = getattr(item, "verify_message", None)
        if not verify_message and isinstance(message, str):
            verify_message = _safe_text(message)
        reason = getattr(item, "reason", None)
        if not openssl_reason and isinstance(reason, str):
            openssl_reason = _safe_text(reason)
    return ssl_type, verify_code, verify_message, openssl_reason


def _failure_phase(error):
    if isinstance(error, (TimeoutError, socket.timeout)):
        return "timeout"
    text = " ".join(_safe_text(item) for item in _exception_chain(error)).casefold()
    if isinstance(getattr(error, "reason", None), (TimeoutError, socket.timeout)) or "timed out" in text:
        return "timeout"
    if any(isinstance(item, ssl.SSLError) for item in _exception_chain(error)):
        return "tls"
    if "certificate" in text or "tls" in text or "ssl" in text:
        return "tls"
    if "getaddrinfo" in text or "name or service not known" in text or "nodename" in text:
        return "dns"
    return "tcp"


def _transport_failure(summary, error):
    failure = TransportFailure(summary)
    ssl_type, verify_code, verify_message, openssl_reason = _ssl_diagnostic(error)
    failure.phase = _failure_phase(error)
    failure.original_type = type(error).__name__
    failure.original_message = _safe_text(error)
    failure.ssl_exception_type = ssl_type
    failure.openssl_verify_code = verify_code
    failure.openssl_verify_message = verify_message
    failure.openssl_reason = openssl_reason
    raise failure from error


def describe_der_certificate(der_bytes):
    """Read public fields from one DER certificate. No trust decision is made."""
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes

    cert = x509.load_der_x509_certificate(der_bytes)
    names = []
    try:
        extension = cert.extensions.get_extension_for_class(x509.SubjectAlternativeName)
    except x509.ExtensionNotFound:
        extension = None
    if extension is not None:
        for name in extension.value:
            names.append(name.value if isinstance(name.value, str) else str(name.value))
    is_ca = False
    try:
        basic = cert.extensions.get_extension_for_class(x509.BasicConstraints)
        is_ca = bool(basic.value.ca)
    except x509.ExtensionNotFound:
        is_ca = False
    return {
        "subject": cert.subject.rfc4514_string(),
        "issuer": cert.issuer.rfc4514_string(),
        "not_before": cert.not_valid_before_utc.isoformat(),
        "not_after": cert.not_valid_after_utc.isoformat(),
        "san": names,
        "is_ca": is_ca,
        "sha256": cert.fingerprint(hashes.SHA256()).hex(),
    }


def assess_certificate_chain(certificates):
    """Describe links in a server-supplied chain. The last issuer may be absent."""
    described = [describe_der_certificate(item) for item in certificates]
    for index, item in enumerate(described):
        item["sent_by_server"] = True
        item["position"] = index
        if index + 1 < len(described):
            item["issuer_supplied_next"] = item["issuer"] == described[index + 1]["subject"]
        else:
            item["issuer_supplied_next"] = False
    subjects = {item["subject"] for item in described}
    missing_issuer = ""
    if described and described[-1]["issuer"] not in subjects:
        missing_issuer = described[-1]["issuer"]
    gap_before_end = any(
        not item["issuer_supplied_next"] and item["position"] < len(described) - 1
        for item in described
    )
    leaf_issuer_missing = bool(described) and bool(missing_issuer) and not described[-1]["is_ca"]
    return described, missing_issuer, gap_before_end or leaf_issuer_missing


def _issuer_kind(issuer):
    text = (issuer or "").casefold()
    if not text:
        return ""
    inspection = (
        "kaspersky", "avast", "avg ", "bitdefender", "eset", "fortinet", "fortigate",
        "zscaler", "blue coat", "palo alto", "netskope", "forcepoint", "sophos",
        "mcafee", "checkpoint", "cisco umbrella", "barracuda", "webwasher",
    )
    public = (
        "digicert", "globalsign", "let's encrypt", "lets encrypt", "isrg",
        "google trust services", "sectigo", "usertrust", "identrust", "entrust",
        "amazon", "starfield", "godaddy", "quovadis", "microsoft", "actalis",
        "buypass", "harica", "geotrust", "thawte", "verisign", "baltimore",
        "emudhra", "safescrypt", "national informatics", "india pki", "cca india",
    )
    if any(marker in text for marker in inspection):
        return "private inspection CA"
    if any(marker in text for marker in public):
        return "public CA"
    return "unrecognized issuer"


def _store_has_subject(subject):
    """True when a local Windows ROOT or CA certificate has this exact subject."""
    try:
        from _ssl import enum_certificates
    except ImportError:
        return None
    from cryptography import x509

    for store_name in ("ROOT", "CA"):
        for encoded, encoding, _trust in enum_certificates(store_name):
            if encoding != "x509_asn":
                continue
            try:
                stored = x509.load_der_x509_certificate(encoded)
            except ValueError:
                continue
            if stored.subject.rfc4514_string() == subject:
                return True
    return False


def diagnose_ssc_certificate_chain(timeout=TIMEOUT_SECONDS):
    """Open one TLS socket to ssc.gov.in and read the chain the server sends.

    Certificate verification and hostname checks stay at their default.
    This function does not send an HTTP request.
    """
    validate_ssc_https_url("https://ssc.gov.in/")
    context = ssl.create_default_context()
    if context.verify_mode != ssl.CERT_REQUIRED or context.check_hostname is not True:
        raise TransportFailure("certificate verification is not enabled")
    if context.minimum_version < ssl.TLSVersion.TLSv1_2:
        raise TransportFailure("TLS minimum is below 1.2")
    raw = socket.create_connection(("ssc.gov.in", 443), timeout)
    tls = context.wrap_socket(raw, server_hostname="ssc.gov.in", do_handshake_on_connect=False)
    verified = False
    handshake_error = None
    try:
        tls.do_handshake()
        verified = True
    except ssl.SSLError as error:
        handshake_error = error
    try:
        encoded = list(tls.get_unverified_chain() or [])
        verified_chain = list(tls.get_verified_chain() or [])
    finally:
        tls.close()
    described, missing_issuer, incomplete = assess_certificate_chain(encoded)
    report = {
        "verified": verified,
        "certificates_sent": len(described),
        "verified_chain_length": len(verified_chain),
        "chain": described,
        "missing_issuer": missing_issuer,
        "missing_issuer_kind": _issuer_kind(missing_issuer),
        "missing_issuer_in_windows_store": _store_has_subject(missing_issuer) if missing_issuer else None,
        "server_sent_incomplete_chain": incomplete,
    }
    if handshake_error is not None:
        _ssl_type, verify_code, verify_message, openssl_reason = _ssl_diagnostic(handshake_error)
        report["exception_type"] = type(handshake_error).__name__
        report["exception_message"] = _safe_text(handshake_error)
        report["ssl_exception_type"] = _ssl_type
        report["openssl_verify_code"] = verify_code
        report["openssl_verify_message"] = verify_message
        report["openssl_reason"] = openssl_reason
    return report


def _read_limited(response, limit):
    chunks = []
    total = 0
    while True:
        block = response.read(65536)
        if not block:
            break
        total += len(block)
        if total > limit:
            raise TransportFailure("response exceeded the size limit")
        chunks.append(block)
    return b"".join(chunks), total


class HttpsGetTransport:
    """One HTTPS GET. The caller supplies the URL; nothing is crawled."""

    def __init__(self, opener=None, limit=MAX_RESPONSE_BYTES, timeout=TIMEOUT_SECONDS):
        self.limit = int(limit)
        self.timeout = timeout
        self._opener = opener or build_opener(
            ProxyHandler({}),
            SscRedirectHandler(),
            HTTPSHandler(),
        )

    def fetch(self, url):
        checked = validate_ssc_https_url(url)
        request = Request(
            checked,
            method="GET",
            headers={"User-Agent": USER_AGENT, "Accept": "text/html,application/pdf;q=0.9"},
        )
        try:
            response = self._opener.open(request, timeout=self.timeout)
        except HTTPError as error:
            content_type = ""
            if error.headers is not None:
                content_type = error.headers.get("Content-Type", "")
            return {
                "status_code": int(error.code),
                "content_type": content_type.split(";")[0].strip().lower(),
                "body": b"",
                "final_url": checked,
                "size": 0,
            }
        except (TimeoutError, socket.timeout) as error:
            _transport_failure("request timed out", error)
        except URLError as error:
            reason = getattr(error, "reason", None)
            if isinstance(reason, (TimeoutError, socket.timeout)):
                _transport_failure("request timed out", error)
            text = str(reason or "").casefold()
            if "timed out" in text:
                _transport_failure("request timed out", error)
            if "certificate" in text or "tls" in text or "ssl" in text:
                _transport_failure("tls handshake failed", error)
            if "getaddrinfo" in text or "name or service not known" in text or "nodename" in text:
                _transport_failure("name lookup failed", error)
            _transport_failure("connection failed", error)
        try:
            final_url = validate_ssc_https_url(response.geturl())
            body, size = _read_limited(response, self.limit)
        finally:
            response.close()
        content_type = ""
        headers = getattr(response, "headers", None)
        if headers is not None:
            content_type = headers.get("Content-Type", "")
        return {
            "status_code": int(getattr(response, "status", 200)),
            "content_type": content_type.split(";")[0].strip().lower(),
            "body": body,
            "final_url": final_url,
            "size": size,
        }
