from app.application_intelligence import decide, fill_value, read_notice
from app.form_workflow import question_for
from app.pdf_extract import _encoding_quality, structure_page


def _pages(text, number=1):
    return [{"page": number, "text": text, "blocks": structure_page(number, text)}]


def _profile(**extra):
    profile = {
        "name": "Asha Kumari",
        "father_name": "Ramesh Kumar",
        "dob": "2000-01-01",
        "category": "UR",
        "tenth_passing_year": "2016",
        "graduation_degree": "B.A.",
        "experience_years": 3,
    }
    profile.update(extra)
    return profile


def test_recruitment_uses_the_shared_reader_and_keeps_page_evidence():
    reading = read_notice(_pages("\n".join([
        "Railway Recruitment Board",
        "CEN No. 09/2025",
        "Closing date of online submission 02.03.2026",
        "5.0 AGE LIMIT 18 to 33 years as on 01.01.2026",
        "OBC-NCL 3 years",
        "Assistant: 10th pass",
    ])))
    assert reading["kind"] == "recruitment"
    assert reading["conflict"] is False
    age = next(item for item in reading["requirements"] if item["type"] == "age")
    assert age["evidence"]["page"] == 1
    assert age["value"]["cutoff"] == "2026-01-01"
    assistant = decide(reading, _profile(), post="Assistant")
    clerk = decide(reading, _profile(), post="Clerk")
    assert assistant["decision"] == "eligible"
    assert assistant["application_close"] == "2026-03-02"
    assert assistant["age_cutoff"] == "2026-01-01"
    assert clerk["decision"] == "withheld"


def test_scholarship_without_a_rule_is_not_called_eligible():
    reading = read_notice(_pages("\n".join([
        "National Scholarship",
        "Income certificate is required.",
        "Closing date of online submission 15.08.2026",
    ])))
    result = decide(reading, _profile(), [])
    assert reading["kind"] == "scholarship"
    assert result["decision"] == "withheld"
    assert result["documents"]["documents"][0]["status"] == "missing"


def test_admission_checks_only_the_stated_qualification():
    reading = read_notice(_pages("\n".join([
        "University Admission",
        "Educational qualification graduate.",
    ])))
    ready = decide(reading, _profile())
    missing = decide(reading, _profile(graduation_degree=""))
    assert reading["kind"] == "admission"
    assert ready["decision"] == "eligible"
    assert missing["decision"] == "unknown"


def test_pan_service_does_not_invent_an_identity_number():
    reading = read_notice(_pages("Permanent Account Number application for a new PAN card."))
    result = decide(reading, _profile())
    filled = fill_value({"label": "PAN", "name": "pan"}, _profile(), [])
    assert reading["kind"] == "identity_service"
    assert result["decision"] == "withheld"
    assert filled["fill"] is False


def test_caste_certificate_application_requires_the_named_document():
    reading = read_notice(_pages("Application for a caste certificate in the prescribed format."))
    result = decide(reading, _profile(), [])
    assert reading["kind"] == "certificate"
    assert result["decision"] == "withheld"
    assert result["documents"]["documents"][0]["doc_type"] == "category"
    assert result["documents"]["documents"][0]["status"] == "missing"


def test_scheme_application_stays_withheld_without_an_eligibility_rule():
    reading = read_notice(_pages("State housing scheme application. A self declaration is required."))
    result = decide(reading, _profile())
    assert reading["kind"] == "scheme"
    assert result["decision"] == "withheld"
    assert any(item["type"] == "declaration" for item in reading["requirements"])


def test_private_job_checks_the_stated_experience():
    reading = read_notice(_pages("Private employer job application. Minimum experience of 2 years is required."))
    ready = decide(reading, _profile())
    short = decide(reading, _profile(experience_years=1))
    unknown = decide(reading, _profile(experience_years=None))
    assert reading["kind"] == "private_job"
    assert ready["decision"] == "eligible"
    assert short["decision"] == "ineligible"
    assert unknown["decision"] == "unknown"
    assert "Minimum experience" in reading["requirements"][0]["evidence"]["text"]


def test_generic_form_does_not_fill_an_unknown_or_protected_field():
    reading = read_notice(_pages("Please complete this office form."))
    result = decide(reading, _profile())
    unknown = fill_value({"label": "Office code"}, _profile())
    father = fill_value({"label": "पिता का नाम"}, _profile())
    applicant = fill_value({"label": "Applicant Name"}, _profile())
    otp = fill_value({"label": "OTP"}, _profile())
    question = question_for({"label": "Office code", "type": "text"}, _profile())
    assert reading["kind"] == "generic"
    assert result["decision"] == "withheld"
    assert unknown["fill"] is False
    assert father["fill"] is True and father["profile_key"] == "father_name"
    assert father["value"] == "Ramesh Kumar"
    assert applicant["value"] == "Asha Kumari"
    assert otp["fill"] is False
    assert question["kind"] == "missing"


def test_two_application_kinds_are_withheld():
    reading = read_notice(_pages("This recruitment also offers a scholarship."))
    result = decide(reading, _profile())
    assert reading["conflict"] is True
    assert result["decision"] == "withheld"


def test_unreadable_characters_ask_for_review():
    readable = _encoding_quality([{"text": "Age limit 18 to 33 years for the recruitment."}])
    broken = _encoding_quality([{"text": "Age " + ("\uE000" * 12) + " limit remains unread."}])
    controls = _encoding_quality([{
        "text": "Age limit 18 to 33 years " + ("\x01" * 24) + " for the recruitment.",
    }])
    assert readable["review"] is False
    assert broken["review"] is True
    assert controls["review"] is True


def test_a_split_fee_row_keeps_both_lines_as_evidence():
    reading = read_notice(_pages("\n".join([
        "University Admission",
        "Application fee",
        "Rs.400",
    ])))
    fee = next(item for item in reading["requirements"] if item["type"] == "fee")
    assert fee["value"]["amounts"] == [400]
    assert "Application fee" in fee["evidence"]["text"]
    assert "Rs.400" in fee["evidence"]["text"]


def test_a_later_scholarship_mention_does_not_change_an_admission_notice():
    first = "\n".join([
        "University Admission",
        "The candidate must have passed Class XII.",
        "5.0 AGE LIMIT 17 to 25 years as on 01.10.2024",
    ])
    later = "A scholarship may be offered after admission."
    reading = read_notice(_pages(first, 1) + _pages(later, 2))
    ready = decide(reading, _profile(twelfth_passing_year="2024", graduation_degree=""))
    assert reading["kind"] == "admission"
    assert reading["conflict"] is False
    assert any(item["type"] == "qualification" and "12th" in item["value"] for item in reading["requirements"])
    assert ready["decision"] == "eligible"
    assert ready["age_cutoff"] == "2024-10-01"


def test_family_income_limit_is_cited_and_blocks_a_blind_eligible_result():
    reading = read_notice(_pages("\n".join([
        "National Scholarship",
        "5.0 AGE LIMIT 18 to 30 years as on 01.07.2026",
        "SC students having total annual family income from all sources up to Rs. 8.00 lakh.",
    ])))
    missing = decide(reading, _profile(category="SC"))
    above = decide(reading, _profile(category="SC", family_income=900000))
    within = decide(reading, _profile(category="SC", family_income=100000))
    income = next(item for item in reading["requirements"] if item["type"] == "income")
    assert reading["kind"] == "scholarship"
    assert income["value"]["maximum"] == 800000
    assert "8.00 lakh" in income["evidence"]["text"]
    assert missing["decision"] == "needs_confirmation"
    assert above["decision"] == "ineligible"
    assert within["decision"] == "eligible"


def test_a_descriptive_education_class_is_not_an_eligibility_rule():
    reading = read_notice(_pages(
        "All persons having educational qualification of matriculation (pass) and above."
    ))
    assert not any(item["type"] == "qualification" for item in reading["requirements"])
    assert decide(reading, _profile(tenth_passing_year="2016"))["decision"] == "withheld"


def test_a_font_map_restores_passport_style_character_codes():
    from app.pdf_extract import _apply_cmap, _cmap

    mapping = _cmap(b"beginbfchar\n<2C> <0049>\n<31> <004E>\nendbfchar\n")
    assert _apply_cmap(",1", mapping) == "IN"


def test_an_object_stream_page_is_visible_to_the_reader():
    from app.pdf_extract import _collect_pages, _expand_object_streams

    page = b"<< /Type /Page /Parent 4 0 R /Contents 9 0 R >>"
    raw = b"6 0 " + page
    decoded = {
        4: (b"<< /Type /Pages /Kids [6 0 R] /Count 1 >>", b"", []),
        3: (b"<< /Type /ObjStm /N 1 /First 4 >>", raw, []),
    }
    _expand_object_streams(decoded)
    assert _collect_pages(decoded) == [6]


def test_program_specific_eligibility_does_not_become_a_final_result():
    reading = read_notice(_pages("\n".join([
        "University Admission",
        "The candidate must have passed Class XII.",
        "The candidate must satisfy the Program-Specific Eligibility.",
    ])))
    result = decide(reading, _profile(twelfth_passing_year="2024"))
    assert any(item["type"] == "qualification" for item in reading["requirements"])
    assert result["decision"] == "withheld"


def test_a_passing_certificate_mention_is_not_a_required_document():
    reading = read_notice(_pages("The office keeps a certificate copy in the file."))
    assert not any(item["type"] == "document" for item in reading["requirements"])


def test_a_subset_font_name_uses_its_unicode_map():
    from app.pdf_extract import _content_text

    text = _content_text(
        b"BT /C2_0 16.49 Tf [<0024><0046>] TJ ET",
        {"C2_0": {b"\x00$": "A", b"\x00F": "c"}},
    )
    assert text == "Ac"


def test_single_byte_font_codes_use_the_low_half_of_the_map():
    from app.pdf_extract import _content_text

    text = _content_text(
        b"BT /C2_0 12 Tf (\x15\x13\x15\x17) Tj ET",
        {"C2_0": {b"\x00\x15": "2", b"\x00\x13": "0", b"\x00\x17": "4"}},
    )
    assert text == "2024"


def test_model_timeout_does_not_create_eligibility():
    def fail(_prompt):
        raise TimeoutError("timed out")

    reading = read_notice(_pages("Please complete this office form."), model=fail)
    result = decide(reading, _profile())
    assert reading["notice"]["model"]["rejected"] == "timeout"
    assert result["decision"] == "withheld"
    assert result["eligibility"] is None


def test_a_minor_passport_age_choice_is_not_an_application_cutoff():
    reading = read_notice(_pages(
        "Minors between 15 to 18 years of age can apply either for a 10 year validity passport."
    ))
    result = decide(reading, _profile())
    assert not any(item.get("field") == "age_cutoff" for item in result["clarifications"])
    option = next(item for item in reading["requirements"] if item["type"] == "applicant_condition")
    assert option["value"]["minimum"] == 15
    assert option["value"]["maximum"] == 18
    assert option["status"] == "NEEDS_CONFIRMATION"
    assert result["decision"] == "withheld"


def test_fresh_and_reissue_stay_separate_and_proof_needs_a_request():
    reading = read_notice(_pages("\n".join([
        "Passport application",
        "Put a cross against Fresh Passport if you have never held a passport.",
        "See the table while applying for re-issue of passport.",
        "Attach address proof and proof of date of birth.",
        "Address proof is explained in the note.",
    ])))
    kinds = [item["value"]["kinds"] for item in reading["requirements"] if item["type"] == "application_type"]
    documents = [item for item in reading["requirements"] if item["type"] == "document"]
    assert ["fresh"] in kinds
    assert ["reissue"] in kinds
    assert {item["value"]["doc_type"] for item in documents} == {"address", "dob"}
    assert reading["kind"] == "identity_service"
    assert decide(reading, _profile())["decision"] == "withheld"


def test_a_fee_table_keeps_each_service_row_and_does_not_repair_a_broken_amount():
    reading = read_notice(_pages("\n".join([
        "Passport application",
        "E. FEE LIST",
        "Table 4: Fee List",
        "Sr. No. Service Required Application Fee Additional Tatkaal Fee",
        "1. Fresh Passport/Re-issue of Passport including additional booklet due to",
        "exhaustion of visa pages (36 pages) of 10 years validity Rs. 2,500/- Rs.2, 500/-",
        "2. Fresh Passport/Re-issue of Passport (60 pages) of 10 years validity Rs. 3,500/- Rs. 2,500/-",
        "3. Replacement of Passport (36 pages) in lieu of lost Rs. 4,25 0/- Rs.2, 500/-",
        "1. Tatkaal fee is to be paid in addition to the application fee mentioned above.",
    ])))
    fees = [item for item in reading["requirements"] if item["type"] == "fee"]
    assert [item["value"].get("application_fee") for item in fees] == [2500, 3500, None]
    assert fees[0]["status"] == "NEEDS_CONFIRMATION"
    assert fees[0]["value"].get("additional_fee") is None
    assert fees[1]["status"] == "VERIFIED"
    assert fees[1]["value"]["amounts"] == [3500, 2500]
    assert fees[1]["value"]["additional_fee"] == 2500
    assert fees[2]["status"] == "NEEDS_CONFIRMATION"
    assert "amounts" not in fees[2]["value"]
    photo = read_notice(_pages(
        "Passport application\nPaste your recent passport size photograph (4.5 cm length x 3.5 cm width)."
    ))
    spec = next(item for item in photo["requirements"] if item["type"] == "photo")
    assert spec["value"]["length_cm"] == 4.5
    assert spec["value"]["width_cm"] == 3.5


def test_a_hidden_separator_does_not_hide_a_named_fee_or_invent_the_refund():
    reading = read_notice(_pages("\n".join([
        "Railway Recruitment Board",
        "Out\x03of\x03this\x03fee\x03of\x03\u20b9\x03500/- an amount of \u20b9 400 shall be refunded.",
        "16.4 LIVE PHOTO CAPTURING OF THE CANDIDATE DURING APPLICATION 31",
        "Upload a live photograph of the candidate.",
        "Pay the difference in examination fee i.e. Rs.250 in addition to the modification fee.",
    ])))
    fees = [item for item in reading["requirements"] if item["type"] == "fee"]
    assert [item["value"]["amounts"] for item in fees] == [[500]]
    photo = next(item for item in reading["requirements"] if item["type"] == "photo")
    assert photo["value"]["capture"] == "live"
    assert "LIVE PHOTO CAPTURING" not in photo["evidence"]["text"]


def test_a_refund_figure_beside_a_named_fee_is_not_stored_as_a_fee():
    reading = read_notice(_pages("\n".join([
        "Railway Recruitment Board",
        "7.0 EXAMINATION FEE",
        "Out of this fee of Rs.500 an amount of Rs.400 shall be refunded.",
        "This fee of Rs.250 shall be refunded in due course.",
    ])))
    fees = [item for item in reading["requirements"] if item["type"] == "fee"]
    assert [item["value"]["amounts"] for item in fees] == [[500], [250]]
    assert all("400" not in str(item["value"]["amounts"]) for item in fees)


def test_signature_size_on_the_following_lines_stays_with_that_signature():
    reading = read_notice(_pages("\n".join([
        "Railway Recruitment Board",
        "Candidate signature in JPG.",
        "File size: Between 30 KB and 49 KB",
        "Image dimensions: Minimum 140 pixels (width) x 60 pixels (height)",
    ])))
    signature = next(item for item in reading["requirements"] if item["type"] == "signature")
    assert signature["value"]["min_kb"] == 30
    assert signature["value"]["max_kb"] == 49
    assert signature["value"]["min_width"] == 140
    assert signature["value"]["min_height"] == 60


def test_a_fee_mention_without_an_amount_is_not_a_fee_rule():
    reading = read_notice(_pages("University Admission\nNon-payment of Fee within the prescribed date."))
    assert not any(item["type"] == "fee" for item in reading["requirements"])


def test_a_course_title_is_kept_without_inventing_its_eligibility():
    reading = read_notice(_pages("University Admission\nB.A. (Hons.) Arabic"))
    course = next(item for item in reading["requirements"] if item["type"] == "course")
    assert course["value"]["name"] == "B.A. (Hons.) Arabic"
    assert course["value"]["levels"] == []
    assert course["status"] == "NEEDS_CONFIRMATION"
    assert course["evidence"]["page"] == 1


def test_a_table_heading_continues_onto_the_next_page():
    first = "FEE TABLE\n| Application fee | Rs.250 | undergraduate programme |"
    second = "| Application fee | Rs.100 | reserved category seat |"
    reading = read_notice(_pages(first, 1) + _pages(second, 2))
    fees = [item for item in reading["requirements"] if item["type"] == "fee"]
    assert [item["value"]["amounts"] for item in fees] == [[250], [100]]
    assert fees[1]["evidence"]["section"] == "FEE TABLE"
    assert fees[1]["evidence"]["page"] == 2


def test_delhi_bulletin_is_rejected_for_a_bhu_request():
    from app.application_intelligence import identity_conflict

    pages = _pages("UNIVERSITY OF DELHI\nUndergraduate admission bulletin")
    assert identity_conflict("Banaras Hindu University", pages) is True
    assert identity_conflict("University of Delhi", pages) is False


def test_download_failures_keep_their_class_and_certificate_checks():
    import urllib.error
    from app.application_intelligence import describe_download_failure, fetch_official_pdf

    assert describe_download_failure(OSError("CERTIFICATE_VERIFY_FAILED")) == "tls"
    assert describe_download_failure(OSError("503"), status=503) == "http"

    def unavailable(url, timeout=25):
        raise urllib.error.HTTPError(url, 503, "unavailable", {}, None)

    failed = fetch_official_pdf("https://socialjustice.gov.in/example.pdf", "unused.pdf", opener=unavailable)
    assert failed["ok"] is False
    assert failed["status"] == 503
    assert failed["failure"] == "http"
    assert fetch_official_pdf("http://example.test/file.pdf", "unused.pdf")["failure"] == "source_rejected"


def test_eight_categories_share_one_reader():
    samples = {
        "recruitment": "Railway Recruitment Board\nCEN No. 01/2026",
        "scholarship": "National Scholarship",
        "admission": "University Admission",
        "identity_service": "Passport application instructions",
        "scheme": "State housing scheme application",
        "certificate": "Application for a caste certificate in the prescribed format.",
        "private_job": "Private employer job application",
        "education": "National Entrance Examination registration",
    }
    for kind, text in samples.items():
        assert read_notice(_pages(text))["kind"] == kind


def test_a_scholarship_keeps_sc_income_and_class_twelve_but_not_a_missing_institution_list():
    text = "\n".join([
        "Scheme of Top Class Scholarship for SC Students",
        "The Scheme will cover SC students for pursuing studies beyond 12th class.",
        "Those SC students having total annual family income from all sources up to Rs. 8.00 lakh.",
        "The scheme operates only in notified institutions.",
    ])
    reading = read_notice(_pages(text))
    assert reading["kind"] == "scholarship"
    assert any(item["type"] == "category_limit" and item["value"]["allowed"] == ["SC"] for item in reading["requirements"])
    assert any(item["type"] == "qualification" and item["value"] == ["12th"] for item in reading["requirements"])
    shifted = read_notice(_pages("\n".join([
        "Scheme of Top Class Scholarship for SC Students",
        "The Scheme will cover SC students for pursuing studies beyond 12 class.",
    ])))
    assert any(item["type"] == "qualification" and item["value"] == ["12th"] for item in shifted["requirements"])
    income = next(item for item in reading["requirements"] if item["type"] == "income")
    assert income["value"]["maximum"] == 800000
    held = decide(reading, _profile(category="SC", family_income=100000, twelfth_passing_year="2022"))
    assert held["decision"] == "withheld"
    open_text = "\n".join(text.splitlines()[:-1])
    open_reading = read_notice(_pages(open_text))
    met = decide(open_reading, _profile(category="SC", family_income=100000, twelfth_passing_year="2022"))
    blocked = decide(open_reading, _profile(category="UR", family_income=100000, twelfth_passing_year="2022"))
    assert met["decision"] == "eligible"
    assert blocked["decision"] == "ineligible"


def test_a_course_specific_rule_holds_the_result_until_that_course_is_selected():
    reading = read_notice(_pages("\n".join([
        "University Admission",
        "The candidate must have passed Class XII.",
        "B.A. (Hons.) Economics requires the candidate to have passed 10+2.",
    ])))
    profile = _profile(twelfth_passing_year="2024")
    assert decide(reading, profile)["decision"] == "withheld"
    assert decide(reading, profile, post="B.A. (Hons.) Economics")["decision"] == "eligible"
    assert decide(reading, _profile(twelfth_passing_year=""), post="B.A. (Hons.) Economics")["decision"] == "unknown"
    assert decide(reading, profile, post="B.A. (Hons.) History")["decision"] == "withheld"
    both = read_notice(_pages("\n".join([
        "University Admission",
        "The candidate must have passed Class XII.",
        "B.A. (Hons.) Economics requires the candidate to have passed 10+2.",
        "B.A. (Hons.) History requires the candidate to have passed 10+2.",
    ])))
    assert decide(both, profile, post="B.A.")["decision"] == "withheld"
    reading = read_notice(_pages("Scheme of Top Class Scholarship for SC Students"))
    assert reading["kind"] == "scholarship"
    assert reading["conflict"] is False
    reading = read_notice(_pages("\n".join([
        "University Admission",
        "Candidates must appear in the entrance test.",
        "The candidate must have passed Class XII.",
    ])))
    assert reading["kind"] == "admission"
    assert reading["conflict"] is False


def test_a_category_certificate_does_not_bind_every_applicant():
    reading = read_notice(_pages("\n".join([
        "University Admission",
        "5.0 AGE LIMIT 17 to 25 years as on 01.10.2024",
        "Every SC/ST candidate shall submit a Caste Certificate.",
    ])))
    ready = decide(reading, _profile(category="UR"))
    assert ready["documents"]["documents"][0]["status"] == "not_applicable"
    assert ready["decision"] == "eligible"


def test_model_prompt_contains_the_notice_and_no_profile_value():
    seen = []

    def capture(prompt):
        seen.append(prompt)
        raise TimeoutError("timed out")

    read_notice(_pages("University Admission\nClass XII"), model=capture)
    assert "Class XII" in seen[0]
    assert "Asha Kumari" not in seen[0]
    assert "aadhaar" not in seen[0].casefold()
