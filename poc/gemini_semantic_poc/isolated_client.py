"""Test-only Gemini client. Not used by the production agent."""

import json
import re
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

MODEL_ID = "gemini-3.8-flash"
MAX_REQUESTS = 5
MAX_INPUT_TOKENS = 50000
MAX_OUTPUT_TOKENS = 10000
MAX_OUTPUT_PER_CALL = 4096
ENDPOINT = "https://generativelanguage.googleapis.com/v1beta/models/{model}"


class PocStop(RuntimeError):
    """The isolated test cannot continue without breaking a limit."""


def scrub(text):
    return re.sub(r"AIza[0-9A-Za-z_\-]{8,}", "[redacted]", str(text or ""))


class IsolatedGemini:
    """One measured Free Tier client for this PoC. It never selects another model."""

    def __init__(self, key, requests_already=0):
        if not str(key or "").strip():
            raise PocStop("no API key is configured")
        self._key = str(key)
        allowed = set("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789_-.")
        if len(self._key) < 20 or any(character not in allowed for character in self._key):
            raise PocStop("the configured value is not a usable Gemini key")
        self.requests = int(requests_already)
        self.input_tokens = 0
        self.output_tokens = 0
        self.thinking_tokens = 0
        self.calls = []

    def _send(self, method, url, body=None):
        if self.requests >= MAX_REQUESTS:
            raise PocStop("request limit reached")
        self.requests += 1
        data = None if body is None else json.dumps(body).encode("utf-8")
        headers = {"Accept": "application/json", "x-goog-api-key": self._key}
        if data is not None:
            headers["Content-Type"] = "application/json"
        request = Request(url, data=data, headers=headers, method=method)
        try:
            with urlopen(request, timeout=90) as response:
                payload = json.loads(response.read().decode("utf-8"))
        except HTTPError as error:
            detail = scrub(error.read().decode("utf-8", errors="replace")[:500])
            raise PocStop(f"HTTP {error.code} {url.split('?', 1)[0]}: {detail}") from None
        except URLError as error:
            raise PocStop(f"network error: {scrub(error.reason)}") from None
        return payload

    def count_input(self, prompt):
        payload = self._send(
            "POST",
            ENDPOINT.format(model=MODEL_ID) + ":countTokens",
            {"contents": [{"parts": [{"text": prompt}]}]},
        )
        total = payload.get("totalTokens")
        if not isinstance(total, int):
            raise PocStop("input token count was not returned")
        if self.input_tokens + total > MAX_INPUT_TOKENS:
            raise PocStop("input token limit would be exceeded")
        return total

    def generate(self, prompt, counted_input):
        remaining_output = MAX_OUTPUT_TOKENS - self.output_tokens
        if remaining_output < 256:
            raise PocStop("output token limit would be exceeded")
        limit = min(MAX_OUTPUT_PER_CALL, remaining_output)
        payload = self._send(
            "POST",
            ENDPOINT.format(model=MODEL_ID) + ":generateContent",
            {
                "contents": [{"parts": [{"text": prompt}]}],
                "generationConfig": {
                    "temperature": 0,
                    "maxOutputTokens": limit,
                    "responseMimeType": "application/json",
                    "thinkingConfig": {"thinkingLevel": "low"},
                },
            },
        )
        usage = payload.get("usageMetadata")
        if not isinstance(usage, dict):
            raise PocStop("usageMetadata was missing")
        prompt_tokens = usage.get("promptTokenCount")
        answer_tokens = usage.get("candidatesTokenCount")
        thought_tokens = usage.get("thoughtsTokenCount")
        if not isinstance(prompt_tokens, int) or not isinstance(answer_tokens, int):
            raise PocStop("usageMetadata did not include input and output counts")
        if not isinstance(thought_tokens, int):
            raise PocStop("thinking token count could not be measured")
        produced = answer_tokens + thought_tokens
        if produced > limit:
            raise PocStop("the service exceeded the output token cap")
        self.input_tokens += prompt_tokens
        self.output_tokens += produced
        self.thinking_tokens += thought_tokens
        if self.input_tokens > MAX_INPUT_TOKENS or self.output_tokens > MAX_OUTPUT_TOKENS:
            raise PocStop("cumulative token limit was exceeded")
        candidate = (payload.get("candidates") or [{}])[0]
        parts = (candidate.get("content") or {}).get("parts") or []
        texts = [
            str(part.get("text") or "")
            for part in parts
            if isinstance(part, dict) and part.get("text") and not part.get("thought")
        ]
        text = "\n".join(texts)
        record = {
            "model": MODEL_ID,
            "counted_input_before_send": counted_input,
            "prompt_tokens": prompt_tokens,
            "candidate_tokens": answer_tokens,
            "thinking_tokens": thought_tokens,
            "output_tokens_including_thinking": produced,
            "max_output_tokens": limit,
            "finish_reason": candidate.get("finishReason"),
        }
        self.calls.append(record)
        return text, record
