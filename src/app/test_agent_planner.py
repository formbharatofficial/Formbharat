"""Deterministic agent_planner.next_step transitions."""

from app.agent_planner import PHASES, next_step
from app.formbharat_agent import FormBharatAgent
from app.model_provider import NullModelProvider


def test_phases_include_expected_names():
    assert "understand_form" in PHASES
    assert "check_eligibility" in PHASES
    assert "prepare_application" in PHASES
    assert "fill_application" in PHASES
    assert "verify_application" in PHASES
    assert "user_handoff" in PHASES
    assert "done" in PHASES


def test_protected_page_hands_off():
    step = next_step({"page_protected": True, "has_observation": True, "profile_ready": True})
    assert step["phase"] == "user_handoff"
    assert step["needs_user"] is True
    assert step["protected"] is True


def test_handoff_required_hands_off():
    step = next_step({"handoff_required": True, "stop_reason": "otp"})
    assert step["phase"] == "user_handoff"
    assert step["reason"] == "otp"
    assert step["needs_user"] is True


def test_no_observation_means_understand():
    step = next_step({"has_observation": False, "profile_ready": True})
    assert step["phase"] == "understand_form"
    assert step["needs_user"] is False


def test_profile_missing_means_prepare():
    step = next_step({"has_observation": True, "profile_ready": False})
    assert step["phase"] == "prepare_application"
    assert step["reason"] == "profile_missing"
    assert step["needs_user"] is True


def test_eligibility_pending_before_fill():
    step = next_step({
        "has_observation": True,
        "profile_ready": True,
        "eligibility_done": False,
    })
    assert step["phase"] == "check_eligibility"


def test_ready_means_fill():
    step = next_step({
        "has_observation": True,
        "profile_ready": True,
        "eligibility_done": True,
        "filled": False,
    })
    assert step["phase"] == "fill_application"
    assert step["reason"] == "ready_to_fill"


def test_filled_not_verified_means_verify():
    step = next_step({
        "has_observation": True,
        "profile_ready": True,
        "eligibility_done": True,
        "filled": True,
        "verified": False,
    })
    assert step["phase"] == "verify_application"


def test_verified_means_done():
    step = next_step({
        "has_observation": True,
        "profile_ready": True,
        "eligibility_done": True,
        "filled": True,
        "verified": True,
    })
    assert step["phase"] == "done"
    assert step["needs_user"] is False


def test_protected_beats_verified():
    step = next_step({
        "page_protected": True,
        "has_observation": True,
        "profile_ready": True,
        "eligibility_done": True,
        "filled": True,
        "verified": True,
    })
    assert step["phase"] == "user_handoff"


def test_agent_next_step_goal():
    agent = FormBharatAgent(provider=NullModelProvider())
    result = agent.run(
        "next_step",
        state={
            "has_observation": True,
            "profile_ready": True,
            "eligibility_done": True,
            "filled": False,
        },
    )
    assert result["success"] is True
    assert result["goal"] == "next_step"
    assert result["data"]["phase"] == "fill_application"
