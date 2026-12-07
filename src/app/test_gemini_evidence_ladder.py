"""Telemetry ladder for model evidence — no live API."""

from app.agent_loop import run_cycle
from app.form_workflow import WorkflowSession
from app.model_provider import NullModelProvider
from app.test_agent_brain import RecordingProvider

PROFILE = {
    "name": "Asha Rani",
    "father_name": "Ramesh Lal",
    "email": "synthetic@example.com",
}

OBS = {
    "url": "https://evidence-practice.example.gov.in/step1",
    "marker": "ev-1",
    "fields": [
        {
            "id": "applicant_display_name",
            "name": "applicant_display_name",
            "type": "text",
            "kind": "input",
            "label": "Applicant Full Name",
        },
        {
            "id": "contact_email",
            "name": "contact_email",
            "type": "email",
            "kind": "input",
            "label": "Email Address",
        },
    ],
    "controls": [
        {"id": "applicant_display_name", "label": "Applicant Full Name", "type": "text"},
        {"id": "contact_email", "label": "Email Address", "type": "email"},
    ],
    "evidence": {"read": True, "protected": False, "page_text": "Registration form"},
}


def _understand_json():
    return (
        '{"page_purpose":"application","stage":"details","field_semantics":['
        '{"ref":"applicant_display_name","profile_key":"name","person":"applicant","confidence":"high"},'
        '{"ref":"contact_email","profile_key":"email","person":"applicant","confidence":"high"}'
        '],"required_info":["name"],"handoff":false,"notes":"evidence test"}'
    )


def _plan_json():
    return (
        '{"next_phase":"fill_application","next_actions":['
        '{"action":"type","target":"Applicant Full Name","profile_key":"name","reason":"mapping"}'
        '],"skip":[],"questions":[],"handoff":false}'
    )


def test_null_provider_evidence_ladder_rules_only():
    session = WorkflowSession()
    out = run_cycle(
        NullModelProvider(),
        OBS,
        profile=PROFILE,
        act_mode="none",
        session=session,
    )
    ev = out.get("gemini_evidence") or {}
    assert out["ok"] is True
    assert ev.get("available") is False
    assert ev.get("model_attempted") is False
    assert ev.get("provider_used") is False
    assert ev.get("soft_fallback") is False
    assert ev.get("understand_ok") is False
    assert ev.get("plan_ok") is False
    assert out.get("model_evidence") == ev
    mem = getattr(session, "application_memory", None)
    assert isinstance(mem, dict)
    assert mem.get("last_url_host") == "evidence-practice.example.gov.in"
    assert int(mem.get("cycle_count") or 0) == 1


def test_recording_provider_evidence_provider_used():
    usage = {"model_calls": 0, "model_errors": 0, "last_model_error": ""}
    provider = RecordingProvider([_understand_json(), _plan_json()])
    out = run_cycle(
        provider,
        OBS,
        profile=PROFILE,
        act_mode="none",
        session=WorkflowSession(),
        usage=usage,
    )
    ev = out.get("gemini_evidence") or {}
    assert out["ok"] is True
    assert ev.get("available") is True
    assert ev.get("model_attempted") is True
    assert ev.get("understand_ok") is True
    assert ev.get("plan_ok") is True
    assert ev.get("provider_used") is True
    assert ev.get("soft_fallback") is False
    assert out["provider_used"] is True
    assert usage["model_calls"] >= 2
    blob = str(ev)
    assert "Asha" not in blob
    assert "synthetic@example.com" not in blob