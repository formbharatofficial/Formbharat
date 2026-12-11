"""Isolated Gemini caller for semantic proposals.

It is not used unless FORMBHARAT_SEMANTIC_PROVIDER is exactly "1".
It never chooses a browser action, and it never switches models.
"""

import json
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from app.runtime_config import gemini_api_key


MODEL_ID = "gemini-flash-lite-latest"
PROVIDER_FLAG = "FORMBHARAT_SEMANTIC_PROVIDER"
ENDPOINT = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
MAX_REQUESTS = 5
MAX_INPUT_TOKENS = 50000
MAX_OUTPUT_TOKENS = 10000
MAX_OUTPUT_PER_CALL = 4096


class ProposalLimit(ValueError):
    """A measured limit stopped the provider before another guess."""


class ProposalMeter:
    """Counts requests and tokens. Thinking tokens count as output."""

    def __init__(self, max_requests=MAX_REQUESTS, max_input=MAX_INPUT_TOKENS, max_output=MAX_OUTPUT_TOKENS):
        self.max_requests = max_requests
        self.max_input = max_input
        self.max_output = max_output
        self.requests = 0
        self.input_tokens = 0
        self.output_tokens = 0
        self.thinking_tokens = 0
        self.stopped = ""

    def allow(self):
        if self.stopped:
            raise ProposalLimit(self.stopped)
        if self.requests >= self.max_requests:
            raise ProposalLimit("request_limit")
        if self.max_output - self.output_tokens < 1:
            self.stopped = "token_limit"
            raise ProposalLimit("token_limit")
        self.requests += 1

    def output_cap(self):
        return min(MAX_OUTPUT_PER_CALL, self.max_output - self.output_tokens)

    def account(self, usage):
        cap = self.output_cap()
        if not isinstance(usage, dict):
            self.stopped = "usage_missing"
            raise ProposalLimit("usage_missing")
        prompt = usage.get("promptTokenCount")
        answer = usage.get("candidatesTokenCount")
        thinking = usage.get("thoughtsTokenCount", 0)
        if thinking is None:
            thinking = 0
        if not all(isinstance(value, int) for value in (prompt, answer, thinking)):
            self.stopped = "usage_missing"
            raise ProposalLimit("usage_missing")
        produced = answer + thinking
        self.input_tokens += prompt
        self.output_tokens += produced
        self.thinking_tokens += thinking
        if (
            self.input_tokens > self.max_input
            or self.output_tokens > self.max_output
            or produced > cap
        ):
            self.stopped = "token_limit"
            raise ProposalLimit("token_limit")


class ProviderHTTPStatus(OSError):
    """A generateContent HTTP status. The response body is not kept."""

    def __init__(self, code):
        super().__init__("provider_http_error")
        self.code = code


def default_transport(url, body, headers, timeout):
    """One generateContent call. Callers must already have checked the meter."""
    request = Request(url, data=body, headers=headers, method="POST")
    try:
        with urlopen(request, timeout=timeout) as response:
            return json.loads(response.read().decode("utf-8"))
    except TimeoutError:
        raise
    except HTTPError as error:
        error.read()
        raise ProviderHTTPStatus(error.code) from None
    except URLError as error:
        raise OSError("provider_unavailable") from None


class GeminiSemanticProvider:
    """Return proposal text and usage. The browser is not available here."""

    def __init__(self, transport=None, key_reader=None, meter=None, timeout=30):
        self.transport = transport or default_transport
        self.key_reader = key_reader or gemini_api_key
        self.meter = meter or ProposalMeter()
        self.timeout = timeout
        import os
        self.model = (
            os.environ.get("FORMBHARAT_GEMINI_FILLER", "").strip()
            or os.environ.get("FORMBHARAT_GEMINI_PLANNER", "").strip()
            or MODEL_ID
        )

    def ask(self, prompt):
        try:
            self.meter.allow()
        except ProposalLimit as limited:
            return {"available": False, "reason": str(limited)}
        key = str(self.key_reader() or "").strip()
        if not key:
            return {"available": False, "reason": "unavailable"}
        from app.model_client import redact_outbound

        cap = self.meter.output_cap()
        body = json.dumps({
            "contents": [{"parts": [{"text": redact_outbound(prompt)}]}],
            "generationConfig": {
                "temperature": 0,
                "maxOutputTokens": cap,
                "responseMimeType": "application/json",
            },
        }).encode("utf-8")
        headers = {
            "Content-Type": "application/json",
            "Accept": "application/json",
            "x-goog-api-key": key,
        }
        payload = None
        for attempt in range(2):
            try:
                payload = self.transport(
                    ENDPOINT.format(model=self.model),
                    body,
                    headers,
                    self.timeout,
                )
                break
            except TimeoutError:
                raise
            except ProviderHTTPStatus as error:
                if error.code not in {429, 503} or attempt == 1:
                    return {"available": False, "reason": "unavailable"}
                try:
                    self.meter.allow()
                except ProposalLimit as limited:
                    return {"available": False, "reason": str(limited)}
            except (OSError, ValueError, TypeError):
                return {"available": False, "reason": "unavailable"}
        usage = payload.get("usageMetadata") if isinstance(payload, dict) else None
        try:
            self.meter.account(usage)
        except ProposalLimit as limited:
            return {"available": False, "reason": str(limited)}
        return {"text": _proposal_text(payload), "usageMetadata": usage}


def _proposal_text(payload):
    candidates = payload.get("candidates") if isinstance(payload, dict) else None
    parts = ((candidates or [{}])[0].get("content") or {}).get("parts") or []
    texts = [
        str(part.get("text") or "")
        for part in parts
        if isinstance(part, dict) and part.get("text") and not part.get("thought")
    ]
    return "\n".join(texts)


def enabled_provider():
    """The live provider, only when this process explicitly enables it."""
    import os

    if os.environ.get(PROVIDER_FLAG, "").strip() != "1":
        return None
    return GeminiSemanticProvider().ask
