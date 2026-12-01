"""Fake Gemini transport only. No live request is made."""

import json

from app.form_workflow import WorkflowSession, plan_page
from app.gemini_semantic_provider import (
    MODEL_ID,
    PROVIDER_FLAG,
    GeminiSemanticProvider,
    ProposalMeter,
    ProviderHTTPStatus,
    enabled_provider,
)
from app.generic_executor import step
from app.semantic_proposal import consider_unmapped


_PROFILE = {
    "name": "Asha Singh",
    "father_name": "Ajit Singh",
    "mother_name": "Meera Singh",
    "guardian_name": "Ramesh Lal",
    "state": "Uttar Pradesh",
}


def _page(fields):
    return {
        "url": "http://local/provider",
        "fields": fields,
        "controls": [{"kind": "button", "type": "button", "label": "Next"}],
        "evidence": {
            "read": True,
            "protected": False,
            "final": False,
            "sensitive_inputs": False,
            "page_text": "Service desk",
        },
    }


def _payload(key, confidence="high", clarify=False, meaning="the applicant", usage=None, action=None):
    body = {
        "semantic_meaning": meaning,
        "proposed_profile_key": key,
        "confidence": confidence,
        "explanation": "mock provider reading",
        "clarification_required": clarify,
    }
    if action:
        body = action
    measured = usage if usage is not None else {
        "promptTokenCount": 20,
        "candidatesTokenCount": 10,
        "thoughtsTokenCount": 4,
    }
    text = json.dumps(body)
    return {
        "candidates": [{"content": {"parts": [{"text": text}]}}],
        "usageMetadata": measured,
    }


def _provider(payloads, meter=None, key="unit-test-key"):
    sent = []

    def transport(url, body, headers, timeout):
        sent.append({
            "url": url,
            "body": json.loads(body.decode("utf-8")),
            "header_names": sorted(headers),
            "timeout": timeout,
        })
        if not payloads:
            raise OSError("no more responses")
        return payloads.pop(0)

    provider = GeminiSemanticProvider(
        transport=transport,
        key_reader=lambda: key,
        meter=meter or ProposalMeter(),
    )
    return provider, sent


def test_provider_parses_a_measured_response_without_browser_controls():
    provider, sent = _provider([_payload("name")])

    result = provider.ask("Classify Enrollee")

    assert sent[0]["url"].endswith(f"/models/{MODEL_ID}:generateContent")
    assert "tools" not in sent[0]["body"]
    assert "thinkingConfig" not in sent[0]["body"]["generationConfig"]
    assert sent[0]["body"]["generationConfig"]["maxOutputTokens"] <= 4096
    assert "x-goog-api-key" in sent[0]["header_names"]
    assert result["usageMetadata"]["thoughtsTokenCount"] == 4
    assert "click" not in result["text"]
    assert provider.meter.thinking_tokens == 4
    assert provider.meter.output_tokens == 14


def test_enabled_step_sends_only_the_unmapped_field_to_the_provider(monkeypatch):
    sent = []
    payloads = [_payload("name", meaning="the person enrolling")]

    def transport(url, body, headers, timeout):
        sent.append({
            "url": url,
            "body": json.loads(body.decode("utf-8")),
        })
        return payloads.pop(0)

    monkeypatch.setenv(PROVIDER_FLAG, "1")
    monkeypatch.setattr("app.gemini_semantic_provider.default_transport", transport)
    monkeypatch.setattr("app.gemini_semantic_provider.gemini_api_key", lambda: "unit-test-key")

    planned = step(
        _page([
            {"id": "known", "label": "Applicant Name", "type": "text"},
            {"id": "enrollee", "label": "Enrollee", "type": "text"},
            {"id": "father", "label": "Father Name", "type": "text"},
            {"id": "mother", "label": "Mother Name", "type": "text"},
            {"id": "guardian", "label": "Guardian Name", "type": "text"},
        ]),
        _PROFILE,
        session=WorkflowSession(),
    )

    assert len(sent) == 1
    assert sent[0]["url"].endswith(f"/models/{MODEL_ID}:generateContent")
    assert "Enrollee" in sent[0]["body"]["contents"][0]["parts"][0]["text"]
    assert "Asha Singh" not in sent[0]["body"]["contents"][0]["parts"][0]["text"]
    assert planned["plan"]["proposals"][0]["validated"] == "accept"
    assert {item["profile_key"] for item in planned["plan"]["fills"]} == {
        "name", "father_name", "mother_name", "guardian_name",
    }
    assert any(item["action"] == "type" for item in planned["actions"])
    assert not any(item.get("target") == "Submit" for item in planned["actions"])


def test_disabled_provider_is_not_used_by_the_generic_step(monkeypatch):
    monkeypatch.delenv(PROVIDER_FLAG, raising=False)

    assert enabled_provider() is None
    planned = step(
        _page([{"id": "enrollee", "label": "Enrollee", "type": "text"}]),
        _PROFILE,
        session=WorkflowSession(),
    )

    assert planned["plan"]["proposals"][0]["model_called"] is False
    assert planned["plan"]["fills"] == []


def test_wrong_relative_and_ambiguous_household_are_not_filled():
    provider, _sent = _provider([
        _payload("father_name", meaning="a parent"),
        _payload("guardian_name", meaning="some adult in the home"),
    ])

    plan = plan_page(
        _page([
            {"id": "enrollee", "label": "Enrollee", "type": "text"},
            {"id": "adult", "label": "Named adult", "legend": "Origin household", "type": "text"},
        ]),
        _PROFILE,
        session=WorkflowSession(),
        proposer=provider.ask,
    )

    assert plan["fills"] == []
    assert [item["validated"] for item in plan["proposals"]] == ["reject", "ask"]
    assert len(plan["questions"]) == 2


def test_low_confidence_malformed_timeout_and_unavailable_ask_the_user():
    low, _sent = _provider([_payload("name", confidence="low")])
    low_plan = plan_page(
        _page([{"id": "enrollee", "label": "Enrollee", "type": "text"}]),
        _PROFILE,
        session=WorkflowSession(),
        proposer=low.ask,
    )
    malformed = consider_unmapped(
        {"id": "bad", "label": "Enrollee"},
        ask=GeminiSemanticProvider(
            transport=lambda *args: {"candidates": [{"content": {"parts": [{"text": "not json"}]}}], "usageMetadata": {
                "promptTokenCount": 1, "candidatesTokenCount": 1, "thoughtsTokenCount": 0,
            }},
            key_reader=lambda: "unit-test-key",
            meter=ProposalMeter(),
        ).ask,
    )

    def explode(*_args):
        raise TimeoutError("slow")

    timed = consider_unmapped(
        {"id": "slow", "label": "Enrollee"},
        ask=GeminiSemanticProvider(
            transport=explode,
            key_reader=lambda: "unit-test-key",
            meter=ProposalMeter(),
        ).ask,
    )
    down = consider_unmapped(
        {"id": "down", "label": "Enrollee"},
        ask=GeminiSemanticProvider(
            transport=lambda *_args: (_ for _ in ()).throw(OSError("down")),
            key_reader=lambda: "unit-test-key",
            meter=ProposalMeter(),
        ).ask,
    )

    assert low_plan["fills"] == []
    assert low_plan["questions"]
    assert malformed["status"] == "malformed"
    assert timed["status"] == "timeout"
    assert down["status"] == "unavailable"
    assert {item["validated"] for item in (malformed, timed, down)} == {"ask"}


def test_protected_fields_and_submit_actions_never_fill():
    provider, sent = _provider([
        _payload("name", action={"action": "click", "target": "Submit", "proposed_profile_key": "name", "confidence": "high", "clarification_required": False}),
    ])
    plan = plan_page(
        _page([
            {"id": "otp", "label": "Enter OTP", "type": "text"},
            {"id": "captcha", "label": "CAPTCHA", "type": "text"},
            {"id": "password", "label": "Password", "type": "password"},
            {"id": "payment", "label": "Pay now", "type": "text"},
            {"id": "enrollee", "label": "Enrollee", "type": "text"},
        ]),
        _PROFILE,
        session=WorkflowSession(),
        proposer=provider.ask,
    )

    assert len(sent) == 1
    assert plan["stop"] == "protected"
    assert plan["fills"] == []
    assert plan["proposals"][0]["validated"] == "reject"


def test_missing_usage_stops_the_meter_and_does_not_fill():
    calls = []

    def transport(*_args):
        calls.append(1)
        return {"candidates": [{"content": {"parts": [{"text": "{\"proposed_profile_key\":\"name\",\"confidence\":\"high\",\"clarification_required\":false}"}]}}]}

    meter = ProposalMeter()
    provider = GeminiSemanticProvider(transport=transport, key_reader=lambda: "unit-test-key", meter=meter)
    plan = plan_page(
        _page([{"id": "enrollee", "label": "Enrollee", "type": "text"}]),
        _PROFILE,
        session=WorkflowSession(),
        proposer=provider.ask,
    )
    again = provider.ask("again")

    assert calls == [1]
    assert meter.stopped == "usage_missing"
    assert plan["fills"] == []
    assert plan["questions"]
    assert again["reason"] == "usage_missing"


def test_omitted_thinking_tokens_are_counted_as_zero():
    provider, _sent = _provider([
        _payload("name", usage={"promptTokenCount": 8, "candidatesTokenCount": 5}),
    ])
    result = provider.ask("classify Enrollee")

    assert "text" in result
    assert provider.meter.thinking_tokens == 0
    assert provider.meter.requests == 1
    assert not provider.meter.stopped


def test_request_and_token_limits_block_the_next_call():
    meter = ProposalMeter(max_requests=1, max_output=5)
    provider, sent = _provider([
        _payload("name", usage={"promptTokenCount": 2, "candidatesTokenCount": 4, "thoughtsTokenCount": 3}),
        _payload("name"),
    ], meter=meter)

    first = provider.ask("one")
    second = provider.ask("two")

    assert first["reason"] == "token_limit"
    assert second["reason"] == "token_limit"
    assert len(sent) == 1
    assert meter.stopped == "token_limit"


def test_empty_key_does_not_touch_the_transport():
    provider, sent = _provider([_payload("name")], key="")

    result = provider.ask("Classify")

    assert sent == []
    assert result == {"available": False, "reason": "unavailable"}


def test_provider_request_removes_identity_numbers_before_sending():
    provider, sent = _provider([_payload("name")])

    provider.ask(
        "Label: Mobile Number. Value already typed: 9876543210. "
        "PAN ABCDE1234F. Aadhaar 1234 5678 9012. Mail synthetic-profile@example.com. "
        "Born 1998-04-12. password=secret-value"
    )
    text = sent[0]["body"]["contents"][0]["parts"][0]["text"]
    assert "9876543210" not in text
    assert "ABCDE1234F" not in text
    assert "1234 5678 9012" not in text
    assert "synthetic-profile@example.com" not in text
    assert "1998-04-12" not in text
    assert "secret-value" not in text
    assert "Mobile Number" in text
    assert "x-goog-api-key" not in json.dumps(sent[0]["body"])


def test_one_unavailable_status_is_retried_and_a_client_error_is_not():
    provider, sent = _provider([_payload("district", meaning="city")])

    def transport(url, body, headers, timeout):
        sent.append({"url": url})
        if len(sent) == 1:
            raise ProviderHTTPStatus(503)
        return {
            "candidates": [{"content": {"parts": [{"text": "{\"proposed_profile_key\":\"district\"}"}]}}],
            "usageMetadata": {"promptTokenCount": 4, "candidatesTokenCount": 4, "thoughtsTokenCount": 0},
        }

    provider.transport = transport
    recovered = provider.ask("Classify City")
    assert len(sent) == 2
    assert recovered["text"]
    assert provider.meter.requests == 2

    denied, denied_sent = _provider([])

    def client_error(url, body, headers, timeout):
        denied_sent.append({"url": url})
        raise ProviderHTTPStatus(400)

    denied.transport = client_error
    missed = denied.ask("Classify City")
    assert len(denied_sent) == 1
    assert missed == {"available": False, "reason": "unavailable"}
