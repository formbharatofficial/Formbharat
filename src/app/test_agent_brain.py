"""AI-first brain: structured proposals, validation, NullProvider handoff."""

from app.agent_brain import (
    field_proposer,
    plan,
    understand,
    validate_plan,
    validate_understanding,
)
from app.agent_context import build_observation_pack, profile_key_availability
from app.form_workflow import WorkflowSession
from app.formbharat_agent import FormBharatAgent
from app.model_provider import NullModelProvider


class RecordingProvider:
    name = "recording"

    def __init__(self, responses):
        self.responses = list(responses)
        self.prompts = []
        self.calls = 0

    def available(self):
        return True

    def complete(self, prompt, model=None, timeout=20):
        self.calls += 1
        self.prompts.append(str(prompt))
        if not self.responses:
            return "{}"
        return self.responses.pop(0)


def _obs():
    return {
        "url": "https://recruit.example.gov.in/apply/step1",
        "title": "Candidate Registration",
        "fields": [
            {"id": "cand_name", "name": "cand_name", "label": "Applicant Full Name", "type": "text", "kind": "input"},
            {"id": "father_nm", "name": "father_nm", "label": "Father Name", "type": "text", "kind": "input"},
            {"id": "email_id", "name": "email_id", "label": "Email Address", "type": "email", "kind": "input"},
        ],
        "controls": [
            {"id": "cand_name", "label": "Applicant Full Name", "type": "text"},
            {"id": "father_nm", "label": "Father Name", "type": "text"},
        ],
        "evidence": {"read": True, "protected": False, "page_text": "Apply for recruitment online"},
    }


PROFILE = {
    "name": "Asha Rani",
    "father_name": "Ramesh Lal",
    "email": "synthetic@example.com",
    "mobile": "6000000099",
}


def test_context_pack_has_keys_not_values():
    pack = build_observation_pack(_obs(), profile=PROFILE, user_intent="fill application")
    blob = str(pack)
    assert "Asha Rani" not in blob
    assert "6000000099" not in blob
    assert "name" in pack["profile"]["present_keys"]
    assert "otp" in pack["protected_actions"]
    assert pack["url_host"] == "recruit.example.gov.in"
    assert pack["application_goal"] == "fill application"


def test_context_pack_session_cycle_memory_no_values():
    session = WorkflowSession()
    session.last_agent_cycle = {
        "execution_path": "agent_loop.run_cycle",
        "handoff": True,
        "handoff_reason": "user_handoff_otp_required",
        "provider_used": True,
        "model_attempted": True,
        "verified": [{"target": "email_id", "profile_key": "email"}],
        "failed": [{"target": "cand_name", "reason": "readback_mismatch"}],
        "reobserve": True,
        "click_failed": False,
        "page_unchanged": False,
        "plan": {"stop": ""},
        "stages": {"act": {"engine": "browser_actions"}},
    }
    pack = build_observation_pack(_obs(), session=session, profile=PROFILE, user_intent="apply")
    assert "email" in pack["verified_profile_keys"]
    assert pack["last_agent_cycle"]["reobserve"] is True
    assert pack["last_agent_cycle"]["act_engine"] == "browser_actions"
    assert pack["outstanding_human_action"] == "otp"
    assert "Asha Rani" not in str(pack)


def test_validate_understanding_blocks_relative_key_on_applicant():
    raw = {
        "page_purpose": "application",
        "field_semantics": [
            {"ref": "cand_name", "profile_key": "father_name", "person": "applicant", "confidence": "high"},
        ],
    }
    out = validate_understanding(raw)
    assert out["field_semantics"][0]["profile_key"] == ""
    assert out["field_semantics"][0]["ask_user"] is True


def test_profile_key_availability_no_values():
    info = profile_key_availability(PROFILE)
    assert "name" in info["present_keys"]
    assert "Asha" not in str(info)


def test_validate_understanding_blocks_applicant_on_father_person():
    raw = {
        "page_purpose": "application",
        "field_semantics": [
            {"ref": "father_nm", "profile_key": "name", "person": "father", "confidence": "high"},
        ],
    }
    out = validate_understanding(raw)
    assert out["field_semantics"][0]["profile_key"] == ""
    assert out["field_semantics"][0]["ask_user"] is True


def test_auth_page_with_application_fields_stays_fillable():
    out = validate_understanding({
        "page_purpose": "auth",
        "handoff": True,
        "handoff_reason": "otp",
        "field_semantics": [
            {"ref": "fname", "profile_key": "name", "person": "applicant", "confidence": "high"},
        ],
    })
    assert out["page_purpose"] == "application"
    assert out["handoff"] is False
    assert out["field_semantics"][0]["profile_key"] == "name"


def test_otp_only_auth_page_still_hands_off():
    out = validate_understanding({
        "page_purpose": "auth",
        "field_semantics": [],
    })
    assert out["handoff"] is True


def test_plan_keeps_fills_when_model_also_says_handoff():
    out = validate_plan({
        "next_phase": "user_handoff",
        "handoff": True,
        "next_actions": [
            {"action": "type", "target": "First Name", "profile_key": "name"},
            {"action": "handoff", "target": "Enter OTP", "reason": "otp"},
        ],
    })
    assert out["handoff"] is False
    assert out["next_phase"] == "fill_application"
    assert any(item["action"] == "type" and item["profile_key"] == "name" for item in out["next_actions"])
    assert any(item["action"] == "handoff" for item in out["next_actions"])


def test_validate_plan_rejects_unknown_keys_and_secret_actions():
    out = validate_plan({
        "next_phase": "fill_application",
        "next_actions": [
            {"action": "type", "target": "Email", "profile_key": "not_a_real_key"},
            {"action": "type", "target": "OTP", "profile_key": "otp"},
            {"action": "type", "target": "Name", "profile_key": "name", "reason": "ok"},
        ],
    })
    actions = out["next_actions"]
    assert any(a["action"] == "ask" for a in actions)
    assert any(a["action"] == "handoff" for a in actions)
    assert any(a["profile_key"] == "name" for a in actions)


def test_understand_calls_provider_and_records_usage():
    provider = RecordingProvider([
        '{"page_purpose":"application","stage":"details","field_semantics":['
        '{"ref":"cand_name","profile_key":"name","person":"applicant","confidence":"high","ask_user":false}],'
        '"required_info":["name"],"handoff":false,"notes":"recruitment form"}'
    ])
    usage = {"model_calls": 0, "model_errors": 0, "last_model_error": ""}
    result = understand(provider, _obs(), profile=PROFILE, usage=usage)
    assert result["ok"] is True
    assert result["source"] == "ai_brain"
    assert usage["model_calls"] == 1
    assert provider.calls == 1
    assert "Asha Rani" not in provider.prompts[0]
    assert result["understanding"]["page_purpose"] == "application"


def test_plan_calls_provider():
    provider = RecordingProvider([
        '{"next_phase":"fill_application","next_actions":['
        '{"action":"type","target":"Applicant Full Name","profile_key":"name","reason":"clear label"}],'
        '"skip":[],"questions":[],"handoff":false}'
    ])
    usage = {"model_calls": 0, "model_errors": 0}
    result = plan(provider, _obs(), profile=PROFILE, usage=usage)
    assert result["ok"] is True
    assert usage["model_calls"] == 1
    assert result["plan"]["next_actions"][0]["profile_key"] == "name"


def test_null_provider_understand_falls_back_without_handoff():
    """No API key → soft failure so App Flow can use Python rules, not invent."""
    result = understand(NullModelProvider(), _obs(), profile=PROFILE)
    assert result["ok"] is False
    assert result["handoff"] is False
    assert "no_model" in str(result.get("error") or result.get("handoff_reason") or "")


def test_agent_understand_form_uses_ai_when_available():
    provider = RecordingProvider([
        '{"page_purpose":"registration","stage":"start","field_semantics":[],'
        '"required_info":["name","email"],"handoff":false,"notes":"ok"}'
    ])
    agent = FormBharatAgent(provider=provider, workflow=WorkflowSession())
    out = agent.run("understand_form", observation=_obs(), profile=PROFILE)
    assert out["success"] is True
    assert out["data"]["source"] == "ai_brain"
    assert out["data"]["provider_used"] is True
    assert provider.calls >= 1


def test_agent_understand_form_rules_fallback_without_model():
    agent = FormBharatAgent(provider=NullModelProvider())
    out = agent.run("understand_form", observation=_obs(), profile=PROFILE)
    assert out["success"] is True
    assert out["data"]["source"] == "page_intelligence"
    assert out["data"]["provider_used"] is False
    assert out["data"]["ai_attempted"] is False
    assert out["data"]["ai_ok"] is False


def test_agent_understand_form_failed_model_does_not_claim_provider_used():
    class Boom(RecordingProvider):
        def complete(self, prompt, model=None, timeout=20):
            raise TimeoutError("slow")

    agent = FormBharatAgent(provider=Boom([]), workflow=WorkflowSession())
    out = agent.run("understand_form", observation=_obs(), profile=PROFILE)
    assert out["success"] is True
    assert out["data"]["source"] == "page_intelligence"
    assert out["data"]["provider_used"] is False
    assert out["data"]["ai_attempted"] is True
    assert out["data"]["ai_ok"] is False
    assert out["data"].get("ai_error")


def test_agent_cycle_failed_understand_does_not_claim_provider_used():
    class Boom(RecordingProvider):
        def complete(self, prompt, model=None, timeout=20):
            raise TimeoutError("slow")

    agent = FormBharatAgent(provider=Boom([]), workflow=WorkflowSession())
    out = agent.run("agent_cycle", observation=_obs(), profile=PROFILE)
    assert out["success"] is True
    data = out["data"]
    assert data["provider_used"] is False
    assert data.get("model_attempted") is True
    assert data["stages"]["understand"]["ok"] is False


def test_agent_next_step_ai_when_observation_present():
    provider = RecordingProvider([
        '{"next_phase":"fill_application","next_actions":['
        '{"action":"type","target":"Applicant Full Name","profile_key":"name"}],'
        '"handoff":false}'
    ])
    agent = FormBharatAgent(provider=provider)
    out = agent.run(
        "next_step",
        state={"has_observation": True, "profile_ready": True, "eligibility_done": True},
        observation=_obs(),
        profile=PROFILE,
    )
    assert out["success"] is True
    assert out["data"]["source"] == "ai_brain"
    assert out["data"]["phase"] == "fill_application"


def test_agent_cycle_invokes_understand_and_plan():
    provider = RecordingProvider([
        '{"page_purpose":"application","field_semantics":['
        '{"ref":"cand_name","profile_key":"name","person":"applicant","confidence":"high"}],'
        '"handoff":false}',
        '{"next_phase":"fill_application","next_actions":['
        '{"action":"type","target":"Applicant Full Name","profile_key":"name"}],'
        '"handoff":false}',
    ])
    agent = FormBharatAgent(provider=provider, workflow=WorkflowSession())
    out = agent.run("agent_cycle", observation=_obs(), profile=PROFILE)
    assert out["success"] is True
    data = out["data"]
    assert data["provider_used"] is True
    assert data["stages"]["understand"]["source"] == "ai_brain"
    assert data["stages"]["plan_ai"]["ok"] is True
    assert provider.calls >= 2


def _half_filled_form():
    return {
        "url": "https://sarathi.example/eKycOTPAuth.do",
        "title": "Learner's Licence",
        "fields": [
            {
                "id": "fname",
                "label": "Name of the Applicant",
                "type": "text",
                "kind": "input",
                "value": "SHIV",
            },
            {
                "id": "presDistrict",
                "label": "District",
                "type": "select",
                "kind": "select",
                "value": "Select",
                "options": [{"label": "Select"}, {"label": "Fatehpur"}, {"label": "Bindki"}],
            },
            {"id": "otp", "label": "Enter OTP", "type": "text", "kind": "input", "value": ""},
        ],
        "controls": [],
        "evidence": {
            "read": True,
            "protected": True,
            "page_text": "Enter Valid Captcha\nSelect District\nOTP 482913\nMobile 9015085550",
        },
    }


def test_clerk_view_reads_the_red_line_and_hides_secrets():
    pack = build_observation_pack(
        _half_filled_form(),
        profile={"name": "Shiv Singh", "district": "Fatehpur", "mobile": "9015085550"},
    )
    view = pack["clerk_view"]
    blob = str(pack)
    assert "Shiv Singh" not in blob
    assert "9015085550" not in blob
    assert "482913" not in blob
    assert "SHIV" not in blob
    assert "Enter Valid Captcha" in " ".join(view["lines"])
    about = [item["about"] for item in view["complaints"]]
    assert about[:2] == ["captcha", "district"]
    district = next(row for row in view["fields"] if row["ref"] == "District")
    assert district["state"] == "placeholder"
    assert district["option_count"] == 2
    name = next(row for row in view["fields"] if row["ref"] == "Name of the Applicant")
    assert name["state"] == "filled"
    otp = next(row for row in view["fields"] if row["ref"] == "Enter OTP")
    assert otp["human_only"] is True


def test_plan_follows_the_red_line_and_leaves_captcha_to_the_person():
    provider = RecordingProvider([
        '{"clerk_thought":"The form is open and the page asks for the district.",'
        '"next_phase":"user_handoff","handoff":true,"handoff_reason":"otp",'
        '"next_actions":[{"action":"handoff","target":"page","reason":"otp url"}]}'
    ])
    observation = _half_filled_form()
    out = plan(
        provider,
        observation,
        profile={"name": "Shiv Singh", "district": "Fatehpur", "mobile": "9015085550"},
    )
    actions = out["plan"]["next_actions"]
    assert actions[0]["action"] == "select"
    assert actions[0]["profile_key"] == "district"
    assert actions[0]["target"] == "District"
    assert any(item["action"] == "handoff" and item["reason"] == "human_owns_captcha" for item in actions)
    assert out["plan"]["handoff"] is False
    assert out["plan"]["next_phase"] == "fill_application"
    assert "Shiv Singh" not in provider.prompts[0]
    assert "9015085550" not in provider.prompts[0]
    assert "clerk_view" in provider.prompts[0]


def test_field_proposer_compatible_with_empty_on_error():
    class Boom(RecordingProvider):
        def complete(self, prompt, model=None, timeout=20):
            raise TimeoutError("slow")

    ask = field_proposer(Boom([]), usage={"model_calls": 0, "model_errors": 0})
    result = ask("classify field")
    assert result["available"] is False
