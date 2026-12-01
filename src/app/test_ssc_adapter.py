import pytest

import app.vacancy as vacancy
from app.form_workflow import trusted_board_context
from app.vacancy_adapters.base import TransportFailure
from app.vacancy_adapters.ssc import SscAdapter


WHEN = "2026-11-13T00:00:00+00:00"
NOTICE_URL = "https://ssc.gov.in/notices/je-2026"
WWW_URL = "https://www.ssc.gov.in/notices/je-2026"


class FakeTransport:
    def __init__(self, responses):
        self.responses = responses
        self.calls = []

    def fetch(self, url):
        self.calls.append(url)
        item = self.responses.get(url)
        if isinstance(item, Exception):
            raise item
        if item is None:
            raise TransportFailure("missing fixture")
        return item


def _prepare(monkeypatch, tmp_path):
    monkeypatch.setattr(vacancy, "DB_PATH", tmp_path / "ssc.db")
    vacancy.init_vacancy_db()


def _html(**fields):
    title = fields.pop("title", "SSC Junior Engineer Examination 2026")
    lines = ["<html><body>", f"<h1>{title}</h1>"]
    for key, value in fields.items():
        lines.append(f'<p data-field="{key}">{value}</p>')
    lines.append("</body></html>")
    return "\n".join(lines).encode()


def _pdf(**fields):
    lines = [f"({key}: {value}) Tj" for key, value in fields.items()]
    return ("%PDF-1.4\nstream\nBT\n" + "\n".join(lines) + "\nET\nendstream\n%%EOF").encode()


def _response(body, content_type):
    return {"status_code": 200, "content_type": content_type, "body": body}


def _valid_fields():
    return {
        "notice-id": "JE-2026",
        "published": "2026-09-01",
        "application-start": "2026-09-02",
        "application-end": "2026-09-22",
        "application-url": "https://ssc.gov.in/apply/je-2026",
        "post-name": "Junior Engineer",
        "total-vacancies": "1324",
        "qualification": "Degree in Engineering",
        "minimum-age": "18",
        "maximum-age": "32",
        "application-fee": "100",
    }


def _retrieve(transport, url=NOTICE_URL):
    return SscAdapter(transport).retrieve(url, retrieved_at=WHEN)


def test_valid_ssc_notice_metadata_stays_unverified(monkeypatch, tmp_path):
    _prepare(monkeypatch, tmp_path)
    transport = FakeTransport({
        NOTICE_URL: _response(_html(**_valid_fields()), "text/html"),
    })
    result = _retrieve(transport)
    saved = vacancy.get_vacancy(result["vacancy_id"])
    logs = vacancy.list_source_retrievals(NOTICE_URL)

    assert result["retrieval_status"] == "success"
    assert result["action"] == "added"
    assert saved["title"] == "SSC Junior Engineer Examination 2026"
    assert saved["notice_id"] == "JE-2026"
    assert saved["application_start"] == "2026-09-02"
    assert saved["application_end"] == "2026-09-22"
    assert saved["notification_url"] == NOTICE_URL
    assert saved["application_url"] == "https://ssc.gov.in/apply/je-2026"
    assert saved["post_name"] == "Junior Engineer"
    assert saved["total_vacancies"] == "1324"
    assert saved["qualification"] == "Degree in Engineering"
    assert saved["minimum_age"] == "18"
    assert saved["maximum_age"] == "32"
    assert saved["application_fee"] == "100"
    assert saved["trust_status"] == "unverified"
    assert saved["verification_evidence"] == ""
    assert saved["registration_board"] == "ssc"
    assert logs[0]["evidence"]["publication_date"] == "2026-09-01"
    assert logs[0]["evidence"]["retrieved_at"] == WHEN
    assert logs[0]["evidence"]["source_url"] == NOTICE_URL
    assert "verification" not in logs[0]["evidence"]


def test_official_ssc_hostname_is_accepted(monkeypatch, tmp_path):
    _prepare(monkeypatch, tmp_path)
    transport = FakeTransport({
        WWW_URL: _response(_html(**{"notice-id": "JE-2026"}), "text/html"),
    })
    result = _retrieve(transport, WWW_URL)
    assert result["retrieval_status"] == "success"
    assert transport.calls == [WWW_URL]
    assert vacancy.get_vacancy(result["vacancy_id"])["official_link"] == WWW_URL


def test_deceptive_and_non_ssc_hosts_are_rejected(monkeypatch, tmp_path):
    _prepare(monkeypatch, tmp_path)
    transport = FakeTransport({})
    deceptive = "https://ssc.gov.in.evil.test/notice"
    other = "https://nta.ac.in/notice.pdf"
    lookalike = "https://notssc.gov.in/notice"
    for url in (deceptive, other, lookalike):
        result = _retrieve(transport, url)
        assert result["retrieval_status"] == "failed"
        assert result["vacancy_id"] is None
    assert transport.calls == []
    assert vacancy.list_vacancies() == []


def test_missing_notice_id_is_partial_and_unsaved(monkeypatch, tmp_path):
    _prepare(monkeypatch, tmp_path)
    transport = FakeTransport({
        NOTICE_URL: _response(_html(**{"application-end": "2026-09-22"}), "text/html"),
    })
    result = _retrieve(transport)
    assert result["retrieval_status"] == "partial"
    assert result["action"] == "not_stored"
    assert vacancy.list_vacancies() == []


def test_missing_deadline_count_and_application_url_stay_blank(monkeypatch, tmp_path):
    _prepare(monkeypatch, tmp_path)
    transport = FakeTransport({
        NOTICE_URL: _response(_html(**{"notice-id": "JE-2026"}), "text/html"),
    })
    saved = vacancy.get_vacancy(_retrieve(transport)["vacancy_id"])
    assert saved["application_end"] == ""
    assert saved["total_vacancies"] == ""
    assert saved["application_url"] == ""
    assert saved["qualification"] == ""
    assert saved["minimum_age"] == ""
    assert saved["application_fee"] == ""


def test_ambiguous_dates_are_not_guessed(monkeypatch, tmp_path):
    _prepare(monkeypatch, tmp_path)
    existing = vacancy.create_vacancy(
        title="SSC Junior Engineer Examination 2026",
        organization="Staff Selection Commission",
        official_link=NOTICE_URL,
        application_end="2026-09-22",
        notice_id="JE-2026",
        registration_board="ssc",
        source_id="ssc",
    )
    transport = FakeTransport({
        NOTICE_URL: _response(
            _html(**{"notice-id": "JE-2026", "application-end": "02/09/2026"}),
            "text/html",
        ),
    })
    result = _retrieve(transport)
    kept = vacancy.get_vacancy(existing)
    assert result["retrieval_status"] == "partial"
    assert kept["application_end"] == "2026-09-22"
    assert len(vacancy.list_vacancies()) == 1


def test_malformed_html_and_pdf_do_not_replace_a_saved_notice(monkeypatch, tmp_path):
    _prepare(monkeypatch, tmp_path)
    existing = vacancy.create_vacancy(
        title="Kept notice",
        organization="Staff Selection Commission",
        official_link="https://ssc.gov.in/kept",
        application_end="2026-10-01",
        notice_id="KEPT-1",
        registration_board="ssc",
        source_id="ssc",
    )
    html_url = "https://ssc.gov.in/bad-html"
    pdf_url = "https://ssc.gov.in/bad.pdf"
    transport = FakeTransport({
        html_url: _response(b"this is not a notice", "text/html"),
        pdf_url: _response(b"%PDF-1.4 not a readable notice", "application/pdf"),
    })
    html_result = _retrieve(transport, html_url)
    pdf_result = _retrieve(transport, pdf_url)
    kept = vacancy.get_vacancy(existing)
    assert html_result["retrieval_status"] == "failed"
    assert pdf_result["retrieval_status"] == "failed"
    assert kept["title"] == "Kept notice"
    assert kept["application_end"] == "2026-10-01"
    assert [item["id"] for item in vacancy.list_vacancies()] == [existing]


def test_pdf_duplicate_revision_and_shared_url(monkeypatch, tmp_path):
    _prepare(monkeypatch, tmp_path)
    first_url = "https://ssc.gov.in/files/one.pdf"
    second_url = "https://ssc.gov.in/files/two.pdf"
    shared = "https://ssc.gov.in/shared.pdf"
    original = _pdf(**{
        "TITLE": "SSC Combined Graduate Examination 2026",
        "NOTICE_ID": "CGL-2026",
        "APPLICATION_END": "2026-10-07",
        "NOTIFICATION_URL": shared,
        "TOTAL_VACANCIES": "5000",
    })
    revised = _pdf(**{
        "TITLE": "SSC Combined Graduate Examination 2026 corrigendum",
        "NOTICE_ID": "CGL-2026",
        "APPLICATION_END": "2026-10-14",
        "NOTIFICATION_URL": shared,
    })
    other = _pdf(**{
        "TITLE": "SSC Stenographer Examination 2026",
        "NOTICE_ID": "STENO-2026",
        "NOTIFICATION_URL": shared,
    })
    transport = FakeTransport({
        first_url: _response(original, "application/pdf"),
        second_url: _response(revised, "application/pdf"),
    })
    added = _retrieve(transport, first_url)
    duplicate = SscAdapter(FakeTransport({
        first_url: _response(original, "application/pdf"),
    })).retrieve(first_url, retrieved_at=WHEN)
    changed = _retrieve(transport, second_url)
    separate = SscAdapter(FakeTransport({
        second_url: _response(other, "application/pdf"),
    })).retrieve(second_url, retrieved_at=WHEN)

    old = vacancy.get_vacancy(added["vacancy_id"])
    new = vacancy.get_vacancy(changed["vacancy_id"])
    other_row = vacancy.get_vacancy(separate["vacancy_id"])
    assert duplicate["action"] == "skipped"
    assert duplicate["vacancy_id"] == added["vacancy_id"]
    assert changed["action"] == "revised"
    assert old["application_end"] == "2026-10-07"
    assert old["title"] == "SSC Combined Graduate Examination 2026"
    assert new["supersedes_id"] == str(old["id"])
    assert new["application_end"] == "2026-10-14"
    assert new["trust_status"] == "unverified"
    assert other_row["notice_id"] == "STENO-2026"
    assert other_row["official_link"] == shared
    assert old["official_link"] == shared
    assert old["title"] != other_row["title"]


def test_transport_failure_keeps_the_existing_vacancy(monkeypatch, tmp_path):
    _prepare(monkeypatch, tmp_path)
    existing = vacancy.create_vacancy(
        title="Still stored",
        organization="Staff Selection Commission",
        official_link=NOTICE_URL,
        notice_id="JE-2026",
        registration_board="ssc",
        source_id="ssc",
    )
    transport = FakeTransport({NOTICE_URL: TransportFailure("offline fixture")})
    result = _retrieve(transport)
    kept = vacancy.get_vacancy(existing)
    assert result["retrieval_status"] == "failed"
    assert result["vacancy_id"] is None
    assert kept["title"] == "Still stored"
    assert kept["registration_board"] == "ssc"
    assert len(vacancy.list_vacancies()) == 1


def test_ssc_board_stays_trusted_and_is_not_chosen_from_text(monkeypatch, tmp_path):
    _prepare(monkeypatch, tmp_path)
    transport = FakeTransport({
        NOTICE_URL: _response(
            _html(**{
                "title": "RRB looking title",
                "notice-id": "JE-2026",
                "registration-board": "rrb",
            }),
            "text/html",
        ),
    })
    saved = vacancy.get_vacancy(_retrieve(transport)["vacancy_id"])
    context = trusted_board_context(vacancy=saved)
    assert saved["registration_board"] == "ssc"
    assert context["state"] == "board"
    assert context["board"] == "ssc"
    assert context["trusted"] is True


def test_adapter_requires_an_injected_transport():
    with pytest.raises(ValueError):
        SscAdapter(None)
