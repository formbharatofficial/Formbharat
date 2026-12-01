"""Vision fallback checks. The reader is fake. No network and no database."""

from app.generic_executor import step
from app.page_observation import needs_vision, observe


def _dom(controls, url="http://local/form"):
    return {
        "url": url,
        "marker": "page-1",
        "controls": controls,
        "evidence": {
            "read": True,
            "protected": False,
            "final": False,
            "sensitive_inputs": False,
            "page_text": "Application form",
        },
    }


def _shot(marker="page-1", url="http://local/form"):
    return {"url": url, "marker": marker, "image": b"png", "readable": True}


def _reader(text, identity="box"):
    def read(image, marker):
        assert image == b"png"
        assert marker == "page-1"
        return {
            "readable": True,
            "suggestions": [{"id": identity, "text": text, "confidence": "high"}],
        }
    return read


def test_labeled_dom_does_not_call_vision():
    calls = []

    def reader(image, marker):
        calls.append(marker)
        return {"readable": True, "suggestions": []}

    page = observe(
        _dom([{"id": "name", "kind": "input", "type": "text", "label": "Applicant Name"}]),
        screenshot=_shot(),
        reader=reader,
    )

    assert needs_vision(page["controls"]) is False
    assert page["vision"]["used"] is False
    assert calls == []
    assert page["fields"][0]["label"] == "Applicant Name"


def test_hindi_visual_label_is_only_a_suggestion_for_the_shared_step():
    page = observe(
        _dom([{"id": "father", "kind": "input", "type": "text", "label": ""}]),
        screenshot=_shot(),
        reader=_reader("पिता का नाम", "father"),
    )
    planned = step(page, {"name": "Asha Singh", "father_name": "Ajit Singh"})

    assert page["vision"]["used"] is True
    assert page["fields"][0]["label"] == "पिता का नाम"
    assert planned["actions"][0]["profile_key"] == "father_name"
    assert "x" not in planned["actions"][0]
    assert "y" not in planned["actions"][0]


def test_dom_and_screenshot_mismatch_fails_closed():
    page = observe(
        _dom([{"id": "name", "kind": "input", "type": "text", "label": "Applicant Name"},
              {"id": "blank", "kind": "input", "type": "text", "label": ""}]),
        screenshot=_shot(),
        reader=lambda image, marker: {
            "readable": True,
            "suggestions": [
                {"id": "name", "text": "Father Name", "confidence": "high"},
                {"id": "blank", "text": "Town", "confidence": "high"},
            ],
        },
    )

    assert page["vision_stop"] == "vision_mismatch"
    assert page["evidence"]["read"] is False
    assert step(page, {"name": "Asha"})["actions"] == []


def test_stale_screenshot_is_rejected():
    fresh = _dom([{"id": "blank", "kind": "input", "type": "text", "label": ""}])
    fresh["marker"] = "page-2"
    page = observe(fresh, screenshot=_shot(marker="page-1"), reader=_reader("Town"))

    assert page["vision_stop"] == "vision_stale"
    assert step(page, {})["actions"] == []


def test_ambiguous_or_unreadable_vision_fails_closed():
    blank = _dom([{"id": "blank", "kind": "input", "type": "text", "label": ""}])
    ambiguous = observe(
        blank,
        screenshot=_shot(),
        reader=lambda image, marker: {
            "readable": True,
            "suggestions": [
                {"id": "blank", "text": "Town", "confidence": "low"},
            ],
        },
    )
    unreadable = observe(blank, screenshot={"readable": False, "marker": "page-1", "url": blank["url"]}, reader=_reader("Town"))

    assert ambiguous["vision_stop"] == "vision_ambiguous"
    assert unreadable["vision_stop"] == "vision_unreadable"


def test_protected_visual_label_cannot_become_an_action():
    page = observe(
        _dom([{"id": "secret", "kind": "button", "type": "button", "label": ""}]),
        screenshot=_shot(),
        reader=_reader("Enter OTP", "secret"),
    )
    planned = step(page, {"name": "Asha"})

    assert page["vision_stop"] == "vision_protected"
    assert planned["actions"] == []


def test_generic_page_vision_has_no_site_script():
    page = observe(
        _dom([{"id": "town", "kind": "input", "type": "text", "label": ""}], url="http://local/job"),
        screenshot=_shot(url="http://local/job"),
        reader=_reader("Town", "town"),
    )

    assert page["url"] == "http://local/job"
    assert "sarathi" not in page["fields"][0]["label"].lower()
    assert page["vision"]["ok"] is True


def test_observe_promotes_table_row_captions_into_labels_for_planning():
    page = observe(_dom([
        {"id": "applicant", "kind": "input", "type": "text", "label": "", "row": "Applicant Name"},
        {"id": "mail", "kind": "input", "type": "text", "label": "", "row": "Email"},
        {"id": "mob", "kind": "input", "type": "text", "label": "", "row": "Mobile"},
        {"id": "addr", "kind": "input", "type": "text", "label": "", "row": "Address"},
    ]))
    planned = step(
        page,
        {
            "name": "Asha Rani",
            "email": "synthetic-profile@example.com",
            "mobile": "6000000099",
            "address": "Synthetic Lane",
        },
        proposer=lambda _prompt: {"available": False},
    )

    assert [item["label"] for item in page["fields"]] == [
        "Applicant Name", "Email", "Mobile", "Address",
    ]
    assert {item.get("profile_key") for item in planned["actions"] if item.get("action") == "type"} == {
        "name", "email", "mobile", "address",
    }
    assert planned["plan"]["stop"] != "need_answer"
