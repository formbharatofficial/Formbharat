"""Universal person separation for synthetic portal labels (no browser)."""

from app.field_understanding import understand_field

_PROFILE = {
    "name": "Asha Singh",
    "father_name": "Ajit Singh",
    "mother_name": "Sunita Devi",
    "guardian_name": "Ramesh Lal",
}


def _read(**field):
    base = {"id": "synthetic", "type": "text"}
    base.update(field)
    return understand_field(base, profile=_PROFILE)


def test_relative_labels_never_map_to_applicant_name():
    labels = [
        "Name of Father",
        "Father Name",
        "Mother's Name",
        "Name of Mother",
        "Guardian Name",
        "Spouse Name",
        "Full Name as per Records",
    ]
    for label in labels:
        decision = _read(label=label)
        assert decision.get("profile_key") != "name", label


def test_father_mother_guardian_map_to_their_keys():
    assert _read(label="Name of Father")["profile_key"] == "father_name"
    assert _read(label="Mother's Name")["profile_key"] == "mother_name"
    assert _read(label="Guardian Name")["profile_key"] == "guardian_name"


def test_records_name_with_relation_is_relative():
    decision = _read(label="Full Name as per Records", relation="Father")
    assert decision["profile_key"] == "father_name"
    assert decision["person"] == "father"
    assert decision["ambiguous"] is False


def test_records_name_without_relation_stays_ambiguous():
    decision = _read(label="Full Name as per Records")
    assert decision["profile_key"] == ""
    assert decision["ambiguous"] is True


def test_applicant_and_relative_zones_conflict_stays_ambiguous():
    mixed = _read(
        label="Full Name",
        legend="Applicant Information",
        section="Father Details",
    )
    assert mixed["profile_key"] == ""
    assert mixed["ambiguous"] is True
    assert "applicant" in mixed["reason"] and "relative" in mixed["reason"]

    row_conflict = _read(
        label="Full Name",
        section="Applicant Details",
        group="Father",
    )
    assert row_conflict["profile_key"] == ""
    assert row_conflict["ambiguous"] is True


def test_label_pinned_relative_wins_over_applicant_section():
    decision = _read(label="Name of Father", section="Applicant Information")
    assert decision["profile_key"] == "father_name"
    assert decision["person"] == "father"
    assert decision["ambiguous"] is False


def test_model_hint_name_rejected_for_relative_box():
    father = _read(label="Name of Father", model_hint="name")
    assert father["profile_key"] == "father_name"
    records = understand_field(
        {"label": "Full Name as per Records", "type": "text"},
        profile=_PROFILE,
        model_hint="name",
    )
    assert records["profile_key"] == ""
    assert records["ambiguous"] is True