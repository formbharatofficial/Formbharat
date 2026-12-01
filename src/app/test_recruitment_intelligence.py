import json
from io import BytesIO
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

from app.eligibility import assess_eligibility
from app.pdf_extract import extract_pdf, structure_page
from app.recruitment_intelligence import (
    RecruitmentDossier,
    check_documents,
    evaluate_dossier,
    evaluate_notice,
    understand_pages,
)


def _pages(text, number=1):
    return [{"page": number, "text": text, "blocks": structure_page(number, text)}]


def _notice(text, number=1):
    return understand_pages(_pages(text, number), source="synthetic-notice")


def _age_text():
    return "\n".join([
        "Railway Recruitment Board",
        "CEN No. 09/2025",
        "Opening date of online submission 31.01.2026",
        "Closing date of online submission 02.03.2026",
        "5.0 AGE LIMIT 18 to 33 years as on 01.01.2026",
        "OBC-NCL 3 years",
        "PwBD 10 years",
        "Application fee is Rs.500 and the concession is Rs.250",
        "Upload a live photograph of the candidate.",
        "Candidate signature in JPG between 30 KB and 49 KB, minimum 140 by 60 pixels.",
        "OBC-NCL certificate in the prescribed format.",
        "1) Read the instructions before applying.",
        "A self declaration is required.",
    ])


def _pdf(path, pages):
    objects = {
        1: b"<< /Type /Catalog /Pages 2 0 R >>",
        2: "<< /Type /Pages /Count {0} /Kids [{1}] >>".format(
            len(pages),
            " ".join("{0} 0 R".format(4 + (index * 2) + 1) for index in range(len(pages))),
        ).encode("ascii"),
        3: b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    }
    for index, text in enumerate(pages):
        stream = "BT /F1 18 Tf 72 720 Td ({0}) Tj ET".format(
            text.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
        ).encode("latin-1")
        content_id = 4 + (index * 2)
        page_id = content_id + 1
        objects[content_id] = b"<< /Length %d >>\nstream\n" % len(stream) + stream + b"\nendstream"
        objects[page_id] = (
            "<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
            "/Contents {0} 0 R /Resources << /Font << /F1 3 0 R >> >> >>".format(page_id - 1)
        ).encode("ascii")
    _write_pdf(path, objects)


def _image_pdf(path, image_bytes, width, height):
    stream = "q {0} 0 0 {1} 0 0 cm /Im Do Q".format(width, height).encode("ascii")
    objects = {
        1: b"<< /Type /Catalog /Pages 2 0 R >>",
        2: b"<< /Type /Pages /Count 1 /Kids [3 0 R] >>",
        3: (
            "<< /Type /Page /Parent 2 0 R /MediaBox [0 0 {0} {1}] /Contents 4 0 R "
            "/Resources << /XObject << /Im 5 0 R >> >> >>"
        ).format(width, height).encode("ascii"),
        4: b"<< /Length %d >>\nstream\n" % len(stream) + stream + b"\nendstream",
        5: (
            "<< /Type /XObject /Subtype /Image /Width {0} /Height {1} "
            "/ColorSpace /DeviceRGB /BitsPerComponent 8 /Filter /DCTDecode /Length {2} >>\nstream\n"
        ).format(width, height, len(image_bytes)).encode("ascii") + image_bytes + b"\nendstream",
    }
    _write_pdf(path, objects)


def _write_pdf(path, objects):
    body = bytearray(b"%PDF-1.4\n")
    offsets = {}
    for number in sorted(objects):
        offsets[number] = len(body)
        body.extend("{0} 0 obj\n".format(number).encode("ascii"))
        body.extend(objects[number])
        body.extend(b"\nendobj\n")
    xref = len(body)
    body.extend("xref\n0 {0}\n".format(len(objects) + 1).encode("ascii"))
    body.extend(b"0000000000 65535 f \n")
    for number in sorted(objects):
        body.extend("{0:010d} 00000 n \n".format(offsets[number]).encode("ascii"))
    body.extend(
        "trailer << /Size {0} /Root 1 0 R >>\nstartxref\n{1}\n%%EOF".format(
            len(objects) + 1, xref
        ).encode("ascii")
    )
    Path(path).write_bytes(body)


def test_digital_pdf_keeps_the_page_number(tmp_path):
    path = tmp_path / "notice.pdf"
    _pdf(path, [
        "Cover page",
        "Closing date of online submission 02.03.2026",
    ])
    extracted = extract_pdf(str(path))
    assert extracted["ok"] is True
    assert extracted["method"] == "digital"
    assert extracted["failure"] == ""
    assert [page["page"] for page in extracted["pages"]] == [1, 2]
    notice = understand_pages(extracted["pages"], source=extracted["source"])
    assert notice["application_close"]["value"] == "2026-03-02"
    assert notice["application_close"]["evidence"]["page"] == 2
    assert notice["application_close"]["evidence"]["verification"] == "source_backed"
    assert "02.03.2026" in notice["application_close"]["evidence"]["text"]
    assert extracted["digest"]


def test_fonts_listed_in_a_resource_object_are_still_decoded(tmp_path, monkeypatch):
    path = tmp_path / "resource.pdf"
    stream = b"BT /F1 12 Tf 72 720 Td (Closing date of online submission 02.03.2026) Tj ET"
    objects = {
        1: b"<< /Type /Catalog /Pages 2 0 R >>",
        2: b"<< /Type /Pages /Count 1 /Kids [3 0 R] >>",
        3: (
            b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
            b"/Contents 4 0 R /Resources 5 0 R >>"
        ),
        4: b"<< /Length %d >>\nstream\n" % len(stream) + stream + b"\nendstream",
        5: b"<< /Font << /F1 6 0 R >> >>",
        6: b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    }
    _write_pdf(path, objects)
    monkeypatch.setattr("app.pdf_extract._digital_pages", lambda _path: (None, "pdftotext_unavailable"))
    extracted = extract_pdf(str(path))
    assert extracted["ok"] is True
    assert "02.03.2026" in extracted["pages"][0]["text"]


def test_missing_pdf_is_an_explicit_failure(tmp_path):
    failed = extract_pdf(str(tmp_path / "absent.pdf"))
    assert failed["ok"] is False
    assert failed["failure"] == "file_missing"
    assert failed["pages"] == []


def _encoded_notice(monkeypatch, tmp_path, scanned):
    path = tmp_path / "encoded.pdf"
    path.write_bytes(b"%PDF-1.4\n")
    text = "Age limit 18 to 33 years " + ("\x01" * 24) + " for the recruitment."
    monkeypatch.setattr("app.pdf_extract._digital_pages", lambda _path: ([text], ""))
    monkeypatch.setattr("app.pdf_extract._builtin_document", lambda _path: [])
    monkeypatch.setattr("app.pdf_extract._ocr_pages", lambda _path: scanned)
    return path


def test_undecoded_text_is_not_treated_as_a_successful_reading(monkeypatch, tmp_path):
    path = _encoded_notice(monkeypatch, tmp_path, (None, "ocr_failed"))
    extracted = extract_pdf(str(path))
    assert extracted["ok"] is False
    assert extracted["failure"] == "unreadable_encoding"
    assert extracted["pages"] == []


def test_undecoded_text_can_be_replaced_by_readable_ocr(monkeypatch, tmp_path):
    path = _encoded_notice(monkeypatch, tmp_path, (["Age limit 18 to 33 years for the recruitment."], ""))
    extracted = extract_pdf(str(path))
    assert extracted["ok"] is True
    assert extracted["method"] == "ocr"
    assert "18 to 33" in extracted["pages"][0]["text"]
    assert extracted["quality"]["review"] is False


def test_scanned_pdf_uses_ocr_and_keeps_the_page(tmp_path):
    font_path = Path(r"C:\Windows\Fonts\arial.ttf")
    font = ImageFont.truetype(str(font_path), 64) if font_path.is_file() else ImageFont.load_default()
    image = Image.new("RGB", (1100, 220), "white")
    ImageDraw.Draw(image).text((40, 70), "AGE 18 TO 33", fill="black", font=font)
    encoded = BytesIO()
    image.save(encoded, format="JPEG")
    path = tmp_path / "scanned.pdf"
    _image_pdf(path, encoded.getvalue(), image.width, image.height)
    extracted = extract_pdf(str(path))
    assert extracted["ok"] is True
    assert extracted["method"] == "ocr"
    assert extracted["pages"][0]["page"] == 1
    assert "18" in extracted["pages"][0]["text"]
    assert "33" in extracted["pages"][0]["text"]


def test_hindi_and_english_text_stay_on_their_page():
    text = "आयु सीमा\nStaff Selection Commission\n18 to 33 years as on 01.01.2026"
    page = structure_page(3, text)
    notice = understand_pages([{"page": 3, "text": text, "blocks": page}], source="bilingual")
    assert any("आयु" in block["text"] for block in page)
    assert notice["board"] == "ssc"
    assert notice["age"]["evidence"]["page"] == 3
    assert notice["age"]["value"]["cutoff"] == "2026-01-01"
    assert "years" in notice["age"]["evidence"]["text"]


def test_age_cutoff_is_not_the_closing_date_and_missing_birth_date_stays_unknown():
    notice = _notice(_age_text())
    assert notice["application_close"]["value"] == "2026-03-02"
    assert notice["age"]["value"]["cutoff"] == "2026-01-01"
    eligible = evaluate_notice(notice, {"dob": "1992-02-15", "category": "UR"})
    assert eligible["decision"] == "assessed"
    assert eligible["age_cutoff"] == "2026-01-01"
    assert eligible["application_close"] == "2026-03-02"
    assert eligible["eligibility"]["status"] == "met"
    wrong_date = assess_eligibility(
        {"criteria": [{
            "field": "age",
            "minimum": 18,
            "maximum": 33,
            "cutoff": "2026-03-02",
        }]},
        {"dob": "1992-02-15", "category": "UR"},
    )
    assert wrong_date["status"] == "not_met"
    missing = evaluate_notice(notice, {"category": "UR"})
    assert missing["eligibility"]["status"] == "unknown"


def test_obc_and_obc_ncl_are_not_interchangeable():
    notice = _notice(_age_text())
    relaxed = evaluate_notice(notice, {"dob": "1991-06-01", "category": "OBC-NCL"})
    plain = evaluate_notice(notice, {"dob": "1991-06-01", "category": "OBC"})
    assert relaxed["eligibility"]["status"] == "met"
    assert "OBC-NCL" in relaxed["eligibility"]["details"][0]["relaxation"]
    assert plain["eligibility"]["status"] == "unknown"


def test_multiple_relaxation_grounds_use_the_largest_without_adding():
    notice = _notice(_age_text())
    profile = {
        "dob": "1984-01-01",
        "category": "UR",
        "relaxation_grounds": ["OBC-NCL", "PwBD"],
    }
    allowed = evaluate_notice(notice, profile)
    too_old = evaluate_notice(notice, dict(profile, dob="1982-01-01"))
    assert allowed["eligibility"]["status"] == "met"
    assert "maximum" in allowed["eligibility"]["details"][0]["relaxation"]
    assert "10 years" in allowed["eligibility"]["details"][0]["relaxation"]
    assert too_old["eligibility"]["status"] == "not_met"


def test_post_education_is_separate_and_a_missing_annexure_is_not_decided():
    notice = _notice("\n".join([
        "Railway Recruitment Board",
        "5.0 AGE LIMIT 18 to 33 years as on 01.01.2026",
        "Assistant: 10th pass",
        "Clerk: graduate",
    ]))
    assistant = evaluate_notice(
        notice,
        {"dob": "2000-01-01", "category": "UR", "tenth_passing_year": "2018"},
        post="Assistant",
    )
    clerk = evaluate_notice(
        notice,
        {"dob": "2000-01-01", "category": "UR", "tenth_passing_year": "2018"},
        post="Clerk",
    )
    assert assistant["eligibility"]["status"] == "met"
    assert clerk["decision"] == "assessed"
    assert clerk["eligibility"]["status"] == "unknown"
    stated = evaluate_notice(
        notice,
        {
            "dob": "2000-01-01",
            "category": "UR",
            "graduation_degree": "B.A.",
        },
        post="Clerk",
    )
    assert stated["eligibility"]["status"] == "met"
    assert evaluate_notice(notice, {"dob": "2000-01-01"})["decision"] == "withheld"
    missing = _notice("\n".join([
        "Railway Recruitment Board",
        "5.0 AGE LIMIT 18 to 33 years as on 01.01.2026",
        "6.0 EDUCATIONAL QUALIFICATIONS Please see Annexure-A for the prescribed qualifications.",
    ]))
    withheld = evaluate_notice(missing, {"dob": "2000-01-01", "category": "UR"})
    assert missing["annexure_missing"] is True
    assert withheld["decision"] == "withheld"
    assert withheld["eligibility"] is None


def test_documents_report_missing_mismatch_review_and_expiry():
    notice = _notice(_age_text())
    missing = check_documents(notice, [])
    assert any(item["status"] == "missing" and item["doc_type"] == "category" for item in missing["documents"])
    mismatch = check_documents(
        notice,
        [{
            "doc_type": "category",
            "processing_status": "processed",
            "extracted_data": json.dumps({"name": "Other Person", "category": "SC", "ocr_confidence": 0.9}),
        }],
        {"name": "Asha Kumari", "category": "OBC-NCL"},
    )
    assert mismatch["blocked"] is True
    assert mismatch["documents"][0]["status"] == "mismatch"
    review = check_documents(
        notice,
        [{
            "doc_type": "category",
            "processing_status": "processed",
            "extracted_data": json.dumps({"name": "Asha Kumari", "confidence": "low"}),
        }],
        {"name": "Asha Kumari"},
    )
    assert review["documents"][0]["status"] == "review"
    dated = understand_pages(_pages(
        "OBC-NCL certificate valid on 02.03.2026."
    ), source="dated")
    expired = check_documents(dated, [{
        "doc_type": "category",
        "processing_status": "processed",
        "extracted_data": json.dumps({
            "name": "Asha Kumari",
            "category": "OBC-NCL",
            "expiry": "2026-01-01",
            "ocr_confidence": 0.95,
        }),
    }], {"name": "Asha Kumari", "category": "OBC-NCL"})
    assert expired["documents"][0]["status"] == "expired"


def test_corrigendum_conflict_keeps_both_versions_and_an_old_notice_still_stands():
    original = _notice(_age_text())
    changed = _notice("\n".join([
        "Railway Recruitment Board",
        "CEN No. 09/2025",
        "5.0 AGE LIMIT 18 to 36 years as on 01.01.2026",
    ]))
    dossier = RecruitmentDossier()
    dossier.add(original, kind="notification", published="2025-12-27")
    dossier.add(changed, kind="corrigendum", published="2026-01-15")
    result = evaluate_dossier(dossier, {"dob": "1992-02-15", "category": "UR"})
    assert result["decision"] == "withheld"
    assert result["eligibility"] is None
    assert {item["kind"] for item in result["versions"]} == {"notification", "corrigendum"}
    assert dossier.versions[0]["notice"]["age"]["value"]["maximum"] == 33
    assert dossier.versions[1]["notice"]["age"]["value"]["maximum"] == 36
    old = RecruitmentDossier()
    old.add(original, kind="notification", published="2025-12-27")
    assert evaluate_dossier(old, {"dob": "1992-02-15", "category": "UR"})["eligibility"]["status"] == "met"


def test_model_timeout_and_invalid_text_do_not_become_rules():
    seen = {}

    def timeout(prompt):
        seen["prompt"] = prompt
        raise TimeoutError("model timed out")

    notice = understand_pages(_pages(_age_text()), source="model-notice", model=timeout)
    assert "SECRET-PROFILE" not in seen["prompt"]
    assert notice["model"]["rejected"] == "timeout"
    assert notice["age"]["value"]["maximum"] == 33
    assert evaluate_notice(notice, {"dob": "2000-01-01", "category": "UR"})["eligibility"]["status"] == "met"

    def invalid(prompt):
        return "Everyone is eligible regardless of age."

    rejected = understand_pages(_pages(_age_text()), source="model-notice", model=invalid)
    assert rejected["model"]["rejected"] == "invalid"
    assert rejected["model"]["accepted"] == 0
    assert all(rule["field"] != "model_quote" for rule in rejected["rules"])


def test_a_low_confidence_model_quote_must_be_on_the_page():
    def quote(prompt):
        assert "dob" not in prompt
        return json.dumps([
            {"field": "age", "page": 1, "quote": "18 to 33 years as on 01.01.2026"},
            {"field": "age", "page": 1, "quote": "maximum age is 60"},
        ])

    notice = understand_pages(_pages(_age_text()), source="quoted", model=quote)
    accepted = [rule for rule in notice["rules"] if rule["field"] == "model_quote"]
    assert len(accepted) == 1
    assert accepted[0]["evidence"]["confidence"] == "low"
    assert accepted[0]["evidence"]["page"] == 1
    assert "60" not in accepted[0]["evidence"]["text"]
