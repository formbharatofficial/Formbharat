"""Swappable model provider for FormBharat Agent.

Gemini is the default implementation. Callers talk only to ModelProvider.
Python safety and browser actions stay outside this module.
"""

from app import model_client
from app.runtime_config import gemini_api_key


class ModelProvider:
    """One complete() entry. Subclasses may target another HTTP API later."""

    name = "base"

    def available(self):
        return False

    def complete(self, prompt, model=None, timeout=20):
        raise NotImplementedError("model provider is not configured")


class GeminiModelProvider(ModelProvider):
    """Uses the shared model_client.complete path. No browser decisions here."""

    name = "gemini"
    DEFAULT_MODEL = "gemini-flash-lite-latest"

    def __init__(self, key=None, model=None):
        self._key = str(key if key is not None else gemini_api_key() or "").strip()
        # Planner env wins for this provider. The filler env is passed per call.
        chosen = model
        if not chosen:
            import os
            chosen = (
                os.environ.get("FORMBHARAT_GEMINI_PLANNER", "").strip()
                or os.environ.get("FORMBHARAT_GEMINI_FILLER", "").strip()
                or self.DEFAULT_MODEL
            )
        self._model = str(chosen).strip()
        self.last_error = ""
        self.calls = 0

    def available(self):
        return bool(self._key)

    def complete(self, prompt, model=None, timeout=20):
        if not self.available():
            self.last_error = "no_api_key"
            raise ValueError("no_api_key")
        chosen = str(model or self._model).strip() or self.DEFAULT_MODEL
        self.calls += 1
        try:
            text = model_client.complete(chosen, prompt, self._key, timeout=timeout)
            self.last_error = ""
            return text
        except Exception as error:
            self.last_error = str(error) or type(error).__name__
            raise


class NullModelProvider(ModelProvider):
    """Deterministic offline mode. Never invents form values."""

    name = "null"

    def available(self):
        return False

    def complete(self, prompt, model=None, timeout=20):
        raise ValueError("no_model")


def default_provider():
    """Prefer Gemini when a key exists; otherwise stay offline."""
    gemini = GeminiModelProvider()
    if gemini.available():
        return gemini
    return NullModelProvider()
