"""One HTTP call shared by the planner and the field filler.

The caller parses the text. This module does not decide a form action
and it does not send a request unless a model name and key are present.
Sensitive numbers and secrets are removed before the request is built.
"""

import json
import re
from urllib.error import HTTPError
from urllib.request import Request, urlopen


ENDPOINT = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
FALLBACK_MODEL = "gemini-flash-lite-latest"
_PAN = re.compile(r"\b[A-Z]{5}[0-9]{4}[A-Z]\b", re.IGNORECASE)
_AADHAAR = re.compile(r"\b\d{4}\s?\d{4}\s?\d{4}\b")
_EMAIL = re.compile(r"\b[A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,}\b", re.IGNORECASE)
_MOBILE = re.compile(r"(?<!\d)(?:\+91[\s-]?)?[6-9]\d{9}(?!\d)")
_DATE = re.compile(r"\b(?:\d{4}-\d{2}-\d{2}|\d{2}[-/]\d{2}[-/]\d{4})\b")
_SECRET_VALUE = re.compile(
    r"(?i)\b(password|otp|captcha|cvv|upi|pin)\b\s*[:=]\s*\S+"
)


def redact_outbound(text):
    """Remove identity numbers and secrets from text that may leave the machine."""
    cleaned = str(text or "")
    cleaned = _SECRET_VALUE.sub(r"\1=[redacted]", cleaned)
    cleaned = _PAN.sub("[redacted]", cleaned)
    cleaned = _AADHAAR.sub("[redacted]", cleaned)
    cleaned = _EMAIL.sub("[redacted]", cleaned)
    cleaned = _MOBILE.sub("[redacted]", cleaned)
    cleaned = _DATE.sub("[redacted]", cleaned)
    return cleaned


def _send(model, prompt, key, timeout):
    body = json.dumps({
        "contents": [{"parts": [{"text": redact_outbound(prompt)}]}],
        "generationConfig": {
            "temperature": 0,
            "maxOutputTokens": 256,
            "responseMimeType": "application/json",
        },
    }).encode("utf-8")
    request = Request(
        ENDPOINT.format(model=str(model).strip()),
        data=body,
        headers={
            "Content-Type": "application/json",
            "x-goog-api-key": str(key),
        },
        method="POST",
    )
    try:
        with urlopen(request, timeout=timeout) as response:
            payload = json.loads(response.read().decode("utf-8"))
    except HTTPError as error:
        error.read()
        raise ValueError(f"model_http_{error.code}") from None
    parts = payload["candidates"][0]["content"]["parts"]
    return str(parts[0].get("text") or "")


def complete(model, prompt, key, timeout=20):
    """Return the model's raw text. No key means no network call."""
    if not str(model or "").strip() or not str(key or "").strip():
        raise ValueError("a model name and key are required")
    chosen = str(model).strip()
    try:
        return _send(chosen, prompt, key, timeout)
    except (TimeoutError, ValueError) as error:
        if chosen == FALLBACK_MODEL:
            raise
        status = str(error)
        if isinstance(error, ValueError) and not any(
            token in status for token in ("model_http_404", "model_http_429", "model_http_503")
        ):
            raise
        return _send(FALLBACK_MODEL, prompt, key, timeout)
