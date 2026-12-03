"""AI provider regressions: local-only privacy, Ollama request options, in-band errors."""
import pytest

from core.config import settings


def test_local_only_mode_never_contacts_cloud_providers(monkeypatch):
    from core.hardware import models as hm

    monkeypatch.setattr(settings, "AI_INFERENCE_MODE", "local")
    monkeypatch.setattr(settings, "OPENAI_API_KEY", "sk-test-not-real", raising=False)
    called = []
    monkeypatch.setattr(hm.ModelRegistry, "discover_cloud_models", classmethod(lambda cls, p: called.append(p) or {}))
    monkeypatch.setattr(hm.ModelRegistry, "get_ollama_models", staticmethod(lambda *a, **k: []))
    monkeypatch.setattr(hm.ModelRegistry, "get_lm_studio_models", staticmethod(lambda *a, **k: []))
    monkeypatch.setattr(hm.ModelRegistry, "get_installed_ollama_manifests", staticmethod(lambda *a, **k: []))
    hm.ModelRegistry.get_registry()
    assert called == []


def test_ollama_options_keep_model_warm_and_size_context():
    from core.services.llm_service import _ollama_options

    small = _ollama_options("hi", "m")
    assert small["keep_alive"] and "options" not in small  # default context is enough
    big = _ollama_options([{"role": "user", "content": "x" * 40000}], "m")
    assert big["options"]["num_ctx"] >= 8192


def test_ollama_in_band_stream_error_is_raised(monkeypatch):
    import json

    from core.services import llm_service as ls

    class _Resp:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def raise_for_status(self):
            pass

        def iter_lines(self, decode_unicode=True):
            yield json.dumps({"error": "model 'nope' not found"})

    class _Sess:
        def post(self, *a, **k):
            return _Resp()

    monkeypatch.setattr(ls, "_ollama_http", lambda: _Sess())
    with pytest.raises(ls.LLMUnavailableError):
        list(ls.stream_generate("hi", model="nope", provider="ollama"))
