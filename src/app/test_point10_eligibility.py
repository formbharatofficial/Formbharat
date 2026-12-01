from app.eligibility import assess_eligibility
import app.vacancy as vacancy


def _age(**extra):
    rule = {"field": "age", "minimum": 18, "maximum": 30, "cutoff": "2026-11-06"}
    rule.update(extra)
    return rule


def test_all_explicit_conditions_are_met():
    result = assess_eligibility(
        {"criteria": [
            {"field": "qualification", "level": "graduate", "degree": "B.Sc", "minimum_percentage": 60},
            _age(),
            {"field": "category", "allowed": ["UR", "OBC"]},
            {"field": "gender", "allowed": ["female"]},
            {"field": "domicile", "equals": "Telangana"},
            {"field": "experience", "minimum_years": 2, "field_name": "teaching"},
            {"field": "certification", "name": "B.Ed"},
            {"field": "nationality", "equals": "Indian"},
        ]},
        {
            "graduation_degree": "B.Sc",
            "graduation_percentage": "70",
            "dob": "2000-01-01",
            "category": "OBC",
            "gender": "female",
            "domicile": "Telangana",
            "experience_years": 3,
            "experience_field": "teaching",
            "certifications": ["B.Ed"],
            "nationality": "Indian",
        },
    )
    assert result["status"] == "met"
    assert result["label"] == "Eligible"
    assert result["missing"] == []
    assert all(item["status"] == "met" for item in result["checks"])


def test_education_mismatch_missing_and_combinations():
    graduate = {"field": "qualification", "level": "graduate", "degree": "B.Sc"}
    mismatch = assess_eligibility(
        {"criteria": [graduate]},
        {"graduation_degree": "B.A", "post_graduation_degree": "B.Sc"},
    )
    missing = assess_eligibility({"criteria": [graduate]}, {})
    either = assess_eligibility(
        {"criteria": [{
            "field": "qualification",
            "logic": "any",
            "options": [
                {"level": "graduate", "degree": "B.Sc"},
                {"level": "diploma", "degree": "Diploma in Engineering"},
            ],
        }]},
        {"diploma_name": "Diploma in Engineering"},
    )
    both = assess_eligibility(
        {"criteria": [{
            "field": "qualification",
            "logic": "all",
            "options": [
                {"level": "graduate", "degree": "B.Sc"},
                {"level": "12th"},
            ],
        }]},
        {"graduation_degree": "B.Sc"},
    )
    assert mismatch["status"] == "not_met"
    assert missing["status"] == "unknown"
    assert missing["missing"] == ["degree"]
    assert either["status"] == "met"
    assert both["status"] == "unknown"


def test_age_limits_relaxation_and_missing_dates():
    below = assess_eligibility(
        {"criteria": [_age()]},
        {"dob": "2010-01-01", "category": "UR"},
    )
    above = assess_eligibility(
        {"criteria": [_age()]},
        {"dob": "1990-01-01", "category": "UR"},
    )
    relaxed = assess_eligibility(
        {"criteria": [_age(relaxation=[{"category": "OBC", "years": 3}])]},
        {"dob": "1994-01-01", "category": "OBC"},
    )
    no_dob = assess_eligibility({"criteria": [_age()]}, {"category": "UR"})
    no_cutoff = assess_eligibility(
        {"criteria": [{"field": "age", "minimum": 18, "maximum": 30}]},
        {"dob": "2000-01-01"},
    )
    no_category = assess_eligibility(
        {"criteria": [_age(relaxation=[{"category": "SC", "years": 5}])]},
        {"dob": "1994-01-01"},
    )
    assert below["status"] == "not_met"
    assert above["status"] == "not_met"
    assert relaxed["status"] == "met"
    assert relaxed["details"][0]["relaxation"] == "OBC 3 years"
    assert "2026-11-06" in relaxed["details"][0]["required"]
    assert no_dob["status"] == "unknown"
    assert no_cutoff["status"] == "unknown"
    assert no_cutoff["missing"] == ["cut-off date"]
    assert no_category["status"] == "unknown"


def test_category_gender_and_irrelevant_gender():
    rejected = assess_eligibility(
        {"criteria": [{"field": "category", "allowed": ["SC", "ST"]}]},
        {"category": "OBC"},
    )
    missing = assess_eligibility(
        {"criteria": [{"field": "category", "allowed": ["EWS"]}]},
        {},
    )
    gender_met = assess_eligibility(
        {"criteria": [{"field": "gender", "allowed": ["female"]}]},
        {"gender": "female"},
    )
    gender_unmet = assess_eligibility(
        {"criteria": [{"field": "gender", "allowed": ["female"]}]},
        {"gender": "male"},
    )
    irrelevant = assess_eligibility(
        {"criteria": [{"field": "category", "equals": "UR"}]},
        {"category": "UR", "gender": ""},
    )
    assert rejected["status"] == "not_met"
    assert missing["status"] == "unknown"
    assert gender_met["status"] == "met"
    assert gender_unmet["status"] == "not_met"
    assert irrelevant["status"] == "met"
    assert [item["field"] for item in irrelevant["checks"]] == ["category"]


def test_domicile_is_not_taken_from_the_address():
    missing = assess_eligibility(
        {"criteria": [{"field": "domicile", "equals": "Telangana"}]},
        {"address": "Hyderabad, Telangana", "state": "Telangana"},
    )
    met = assess_eligibility(
        {"criteria": [{"field": "domicile", "equals": "Telangana"}]},
        {"domicile_state": "Telangana", "address": "Delhi"},
    )
    assert missing["status"] == "unknown"
    assert met["status"] == "met"
    assert met["details"][0]["actual"] == "Telangana"


def test_experience_and_certification_are_explicit():
    met = assess_eligibility(
        {"criteria": [
            {"field": "experience", "minimum_years": 2, "field_name": "accounts"},
            {"field": "certification", "name": "CA"},
        ]},
        {"experience_years": "4", "experience_field": "accounts", "certifications": ["CA"]},
    )
    short = assess_eligibility(
        {"criteria": [{"field": "experience", "minimum_years": 5}]},
        {"experience_years": 2, "other_qualification": "5 years experience"},
    )
    unknown = assess_eligibility(
        {"criteria": [{"field": "experience", "minimum_years": 1}]},
        {"description": "worked for years"},
    )
    missing_certificate = assess_eligibility(
        {"criteria": [{"field": "certification", "name": "B.Ed"}]},
        {"other_qualification": "B.Ed"},
    )
    assert met["status"] == "met"
    assert short["status"] == "not_met"
    assert unknown["status"] == "unknown"
    assert missing_certificate["status"] == "unknown"


def test_one_failure_overrides_missing_information():
    result = assess_eligibility(
        {"criteria": [
            {"field": "category", "equals": "SC"},
            {"field": "gender", "allowed": ["female"]},
        ]},
        {"category": "OBC"},
    )
    assert result["status"] == "not_met"
    assert result["label"] == "Not Eligible"
    assert result["checks"][0] == {"field": "category", "status": "not_met"}


def test_malformed_rules_do_not_pass(monkeypatch, tmp_path):
    monkeypatch.setattr(vacancy, "DB_PATH", tmp_path / "point10.db")
    vacancy.init_vacancy_db()
    for criteria in (
        [{"field": "age", "minimum": 40, "maximum": 18, "cutoff": "2026-11-06"}],
        [{"field": "qualification", "level": "nearby"}],
        [{"field": "group", "logic": "maybe", "rules": []}],
        [{"field": "mystery"}],
    ):
        try:
            vacancy.create_vacancy(
                title="Rule",
                organization="Board",
                official_link="https://ssc.gov.in/rules",
                criteria=criteria,
            )
        except ValueError as error:
            assert "explicit" in str(error)
        else:
            raise AssertionError("malformed rule was stored")
    direct = assess_eligibility(
        {"criteria": [{"field": "age", "minimum": 40, "maximum": 18, "cutoff": "2026-11-06"}]},
        {"dob": "2000-01-01"},
    )
    assert direct["status"] == "unknown"
    assert direct["reason"] == "a criterion is not explicit"


def test_point9_equals_and_structured_results_stay_compatible():
    equals = assess_eligibility(
        {"criteria": [{"field": "category", "equals": "OBC"}]},
        {"category": "obc"},
    )
    structured = assess_eligibility(
        {
            "minimum_age": "18",
            "maximum_age": "30",
            "application_end": "2026-11-06",
            "qualification": "B.Sc",
        },
        {"dob": "2000-01-01", "graduation_degree": "B.Sc"},
    )
    free_text = assess_eligibility(
        {"eligibility": "Graduate"},
        {"graduation_degree": "Graduate"},
    )
    assert equals["status"] == "met"
    assert equals["checks"] == [{"field": "category", "status": "met"}]
    assert structured["status"] == "met"
    assert free_text["status"] == "unknown"
    assert "free-text" in free_text["reason"]


def test_saved_rule_remains_unverified_and_does_not_copy_profile_secrets(monkeypatch, tmp_path):
    monkeypatch.setattr(vacancy, "DB_PATH", tmp_path / "point10.db")
    vacancy.init_vacancy_db()
    vacancy_id = vacancy.create_vacancy(
        title="Teacher",
        organization="Board",
        official_link="https://ssc.gov.in/teacher",
        criteria=[{"field": "qualification", "level": "graduate", "degree": "B.Ed"}],
    )
    saved = vacancy.get_vacancy(vacancy_id)
    result = assess_eligibility(saved, {
        "graduation_degree": "B.Ed",
        "email": "hidden@example.com",
        "mobile": "9999999999",
    })
    assert saved["trust_status"] == "unverified"
    assert saved["criteria"][0]["options"][0]["degree"] == "B.Ed"
    assert result["status"] == "met"
    encoded = str(result)
    assert "hidden@example.com" not in encoded
    assert "9999999999" not in encoded
