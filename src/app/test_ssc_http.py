import socket
from io import BytesIO
from urllib.error import HTTPError

import pytest

import app.vacancy as vacancy
from app.vacancy_adapters.base import TransportFailure
from app.vacancy_adapters.http_transport import HttpsGetTransport, SscRedirectHandler, validate_ssc_https_url
from app.vacancy_adapters.ssc_index import dry_run_notice_index, parse_ssc_notice_index


class _Opener:
    def __init__(self, outcome):
        self.outcome = outcome
        self.requests = []

    def open(self, request, timeout):
        self.requests.append(request)
        if isinstance(self.outcome, Exception):
            raise self.outcome
        return self.outcome


class _Response:
    def __init__(self, body, content_type="text/html", url="https://ssc.gov.in/", status=200):
        self._body = body
        self.headers = {"Content-Type": content_type}
        self.status = status
        self._url = url
        self.closed = False

    def geturl(self):
        return self._url

    def read(self, size):
        block = self._body[:size]
        self._body = self._body[size:]
        return block

    def close(self):
        self.closed = True


def test_valid_ssc_index_response_is_parsed_without_a_database(monkeypatch, tmp_path):
    database = tmp_path / "should-not-exist.db"
    monkeypatch.setattr(vacancy, "DB_PATH", database)

    def fail_write(*args, **kwargs):
        raise AssertionError("dry-run wrote a vacancy")

    monkeypatch.setattr(vacancy, "record_source_retrieval", fail_write)
    html = b"""
    <html><body>
    <p>Notice No: JE-2026 published 2 September 2026
    <a href="https://ssc.gov.in/api/attachment/notice.pdf">Junior Engineer 2026</a>
    </p>
    <a href="https://evil.example/notice.pdf">Ignore</a>
    <a href="https://ssc.gov.in.evil.test/notice.pdf">Deceptive</a>
    </body></html>
    """
    opener = _Opener(_Response(html))
    report = dry_run_notice_index(
        HttpsGetTransport(opener=opener, limit=100000),
        "https://ssc.gov.in/",
        retrieved_at="2026-11-13T05:30:00+00:00",
    )
    assert report["http_status"] == 200
    assert report["content_type"] == "text/html"
    assert report["retrieval_outcome"] == "success"
    assert report["parsing_outcome"] == "notice links were read"
    assert report["database_write"] is False
    assert report["notices"] == [{
        "title": "Junior Engineer 2026",
        "notice_id": "JE-2026",
        "publication_date": "2026-09-02",
        "date_left_blank": "",
        "pdf_url": "https://ssc.gov.in/api/attachment/notice.pdf",
    }]
    assert opener.requests[0].get_method() == "GET"
    assert "Cookie" not in {key.title(): value for key, value in opener.requests[0].header_items()}
    assert database.exists() is False


def test_numeric_dates_stay_blank():
    notices = parse_ssc_notice_index(
        b'<a href="https://ssc.gov.in/files/a.pdf">Result 12/10/2026</a>',
        "https://ssc.gov.in/",
    )
    assert notices[0]["publication_date"] == ""
    assert notices[0]["date_left_blank"] == "12/10/2026"
    assert notices[0]["notice_id"] == ""


def test_redirect_to_a_non_ssc_host_is_rejected():
    handler = SscRedirectHandler()
    with pytest.raises(TransportFailure):
        handler.redirect_request(
            None, None, 302, "Found", {}, "https://evil.example/leave",
        )
    with pytest.raises(TransportFailure):
        handler.redirect_request(
            None, None, 302, "Found", {}, "http://ssc.gov.in/notice",
        )
    with pytest.raises(TransportFailure):
        validate_ssc_https_url("https://ssc.gov.in.evil.test/notice")
    with pytest.raises(TransportFailure):
        validate_ssc_https_url("https://203.0.113.10/notice")
    with pytest.raises(TransportFailure):
        validate_ssc_https_url("https://ssc.gov.in:8443/notice")


def test_invalid_content_type_is_not_parsed():
    opener = _Opener(_Response(b"PK zip", "application/zip"))
    report = dry_run_notice_index(
        HttpsGetTransport(opener=opener),
        "https://www.ssc.gov.in/",
        retrieved_at="2026-11-13T05:30:00+00:00",
    )
    assert report["parsing_outcome"] == "content type is not HTML"
    assert report["notices"] == []
    assert report["retrieval_outcome"] == "failed"


def test_oversized_response_is_rejected():
    opener = _Opener(_Response(b"x" * 300, "text/html"))
    with pytest.raises(TransportFailure, match="size limit"):
        HttpsGetTransport(opener=opener, limit=100).fetch("https://ssc.gov.in/")


def test_tls_failure_stops_without_a_workaround():
    import ssl
    from urllib.error import URLError

    class _VerifyError(ssl.SSLError):
        def __init__(self):
            super().__init__("certificate verify failed")
            self.verify_code = 20
            self.verify_message = "unable to get local issuer certificate"
            self.reason = "CERTIFICATE_VERIFY_FAILED"

    opener = _Opener(URLError(_VerifyError()))
    with pytest.raises(TransportFailure, match="tls handshake failed") as caught:
        HttpsGetTransport(opener=opener).fetch("https://ssc.gov.in/")
    failure = caught.value
    assert failure.phase == "tls"
    assert failure.original_type == "URLError"
    assert "certificate verify failed" in failure.original_message
    assert failure.ssl_exception_type == "_VerifyError"
    assert failure.openssl_verify_code == 20
    assert failure.openssl_verify_message == "unable to get local issuer certificate"
    assert failure.openssl_reason == "CERTIFICATE_VERIFY_FAILED"
    assert failure.__cause__ is opener.outcome
    report = dry_run_notice_index(
        HttpsGetTransport(opener=_Opener(URLError(_VerifyError()))),
        "https://ssc.gov.in/",
        retrieved_at="2026-11-13T05:30:00+00:00",
    )
    assert report["failure_phase"] == "tls"
    assert report["openssl_verify_code"] == 20
    assert report["database_write"] is False
    assert "Cookie" not in report["exception_message"]


def test_dns_and_tcp_failures_keep_their_phase():
    from urllib.error import URLError

    dns = _Opener(URLError(socket.gaierror(11001, "getaddrinfo failed")))
    with pytest.raises(TransportFailure, match="name lookup failed") as caught:
        HttpsGetTransport(opener=dns).fetch("https://ssc.gov.in/")
    assert caught.value.phase == "dns"
    refused = _Opener(URLError(ConnectionRefusedError(10061, "connection refused")))
    with pytest.raises(TransportFailure, match="connection failed") as caught:
        HttpsGetTransport(opener=refused).fetch("https://ssc.gov.in/")
    assert caught.value.phase == "tcp"
    assert caught.value.original_type == "URLError"


def test_timeout_and_http_error_stop():
    timed = _Opener(socket.timeout("slow"))
    with pytest.raises(TransportFailure, match="timed out"):
        HttpsGetTransport(opener=timed).fetch("https://ssc.gov.in/")
    error = HTTPError(
        "https://ssc.gov.in/",
        503,
        "unavailable",
        hdrs={"Content-Type": "text/html"},
        fp=BytesIO(b"blocked"),
    )
    failed = _Opener(error)
    response = HttpsGetTransport(opener=failed).fetch("https://ssc.gov.in/")
    assert response["status_code"] == 503
    assert response["body"] == b""
    report = dry_run_notice_index(
        HttpsGetTransport(opener=_Opener(error)),
        "https://ssc.gov.in/",
        retrieved_at="2026-11-13T05:30:00+00:00",
    )
    assert report["http_status"] == 503
    assert report["parsing_outcome"] == "HTTP status was not 200"
    assert report["notices"] == []


def test_malformed_html_does_not_invent_a_notice():
    opener = _Opener(_Response(b"<<<<not a notice>>>>", "text/html; charset=utf-8"))
    report = dry_run_notice_index(
        HttpsGetTransport(opener=opener),
        "https://ssc.gov.in/",
        retrieved_at="2026-11-13T05:30:00+00:00",
    )
    assert report["retrieval_outcome"] == "partial"
    assert report["notices"] == []


def test_certificate_chain_reports_a_missing_issuer_without_a_connection():
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.asymmetric import rsa
    from datetime import datetime, timedelta, timezone

    from app.vacancy_adapters.http_transport import assess_certificate_chain

    def signed(subject, issuer_name, issuer_key, subject_key, ca):
        builder = (
            x509.CertificateBuilder()
            .subject_name(x509.Name([x509.NameAttribute(x509.NameOID.COMMON_NAME, subject)]))
            .issuer_name(issuer_name)
            .public_key(subject_key.public_key())
            .serial_number(x509.random_serial_number())
            .not_valid_before(datetime.now(timezone.utc) - timedelta(days=1))
            .not_valid_after(datetime.now(timezone.utc) + timedelta(days=2))
            .add_extension(x509.BasicConstraints(ca=ca, path_length=None), critical=True)
        )
        if not ca:
            builder = builder.add_extension(
                x509.SubjectAlternativeName([x509.DNSName("ssc.gov.in")]),
                critical=False,
            )
        return builder.sign(issuer_key, hashes.SHA256()).public_bytes(Encoding.DER)

    from cryptography.hazmat.primitives.serialization import Encoding

    leaf_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    issuer_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    issuer_name = x509.Name([x509.NameAttribute(x509.NameOID.COMMON_NAME, "Example Intermediate")])
    leaf = signed("ssc.gov.in", issuer_name, issuer_key, leaf_key, ca=False)
    described, missing, incomplete = assess_certificate_chain([leaf])
    assert described[0]["subject"] == "CN=ssc.gov.in"
    assert described[0]["san"] == ["ssc.gov.in"]
    assert missing == "CN=Example Intermediate"
    assert incomplete is True
    intermediate = signed("Example Intermediate", x509.Name([
        x509.NameAttribute(x509.NameOID.COMMON_NAME, "Example Root"),
    ]), issuer_key, issuer_key, ca=True)
    described, missing, incomplete = assess_certificate_chain([leaf, intermediate])
    assert described[0]["issuer_supplied_next"] is True
    assert missing == "CN=Example Root"
    assert incomplete is False


def test_malformed_pdf_is_not_a_notice():
    from app.vacancy_adapters.ssc import _parse_pdf

    with pytest.raises(ValueError):
        _parse_pdf(b"%PDF-1.4 this has no notice fields")
    with pytest.raises(ValueError):
        _parse_pdf(b"not a pdf")
