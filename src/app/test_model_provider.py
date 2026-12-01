from app.model_provider import GeminiModelProvider, NullModelProvider, default_provider


def test_null_provider_is_unavailable_and_refuses_complete():
    provider = NullModelProvider()
    assert provider.available() is False
    assert provider.name == "null"
    try:
        provider.complete("hello")
        assert False, "expected ValueError"
    except ValueError as error:
        assert "no_model" in str(error)


def test_gemini_provider_without_key_is_unavailable(monkeypatch):
    monkeypatch.setattr("app.model_provider.gemini_api_key", lambda: "")
    provider = GeminiModelProvider(key="")
    assert provider.available() is False
    try:
        provider.complete("hello")
        assert False, "expected ValueError"
    except ValueError as error:
        assert "no_api_key" in str(error)


def test_gemini_provider_uses_model_client(monkeypatch):
    calls = []

    def fake_complete(model, prompt, key, timeout=20):
        calls.append((model, prompt, key, timeout))
        return '{"ok":true}'

    monkeypatch.setattr("app.model_provider.model_client.complete", fake_complete)
    provider = GeminiModelProvider(key="test-key", model="gemini-flash-lite-latest")
    assert provider.available() is True
    assert provider.complete("plan this") == '{"ok":true}'
    assert calls == [("gemini-flash-lite-latest", "plan this", "test-key", 20)]
    assert provider.calls == 1


def test_default_provider_falls_back_to_null(monkeypatch):
    monkeypatch.setattr("app.model_provider.gemini_api_key", lambda: "")
    provider = default_provider()
    assert provider.name == "null"
    assert provider.available() is False
