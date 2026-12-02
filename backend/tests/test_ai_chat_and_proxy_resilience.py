import json
import os
from unittest.mock import MagicMock

import requests
from fastapi.testclient import TestClient

from core.api.main import app
from core.auth import create_access_token
from core.config import settings
from core.engines.execution import ExecutionEngine
from core.hardware.models import ModelRegistry
from core.models.models import User
from core.repositories.database import SessionLocal, init_db
from core.services import http_utils, llm_service


def _auth_headers(email: str = "chat_resilience_tester@agentix.local") -> dict:
    init_db()
    db = SessionLocal()
    try:
        user = db.query(User).filter_by(email=email).first()
        if not user:
            user = User(email=email, full_name="Resilience Tester", hashed_password="hash", role="admin")
            db.add(user)
            db.commit()
            db.refresh(user)
        token = create_access_token({"sub": user.id, "email": user.email, "role": user.role})
        return {"Authorization": f"Bearer {token}"}
    finally:
        db.close()


def test_sanitize_tls_and_dead_proxy_env(monkeypatch, tmp_path):
    missing_pem = str(tmp_path / "proxy_cert_missing.pem")
    monkeypatch.setenv("SSL_CERT_FILE", missing_pem)
    monkeypatch.setenv("REQUESTS_CA_BUNDLE", missing_pem)
    monkeypatch.setenv("HTTP_PROXY", "http://127.0.0.1:59999")
    monkeypatch.setenv("HTTPS_PROXY", "http://127.0.0.1:59999")
    monkeypatch.delenv("NO_PROXY", raising=False)

    http_utils.sanitize_tls_and_proxy_env()

    assert "SSL_CERT_FILE" not in os.environ
    assert "REQUESTS_CA_BUNDLE" not in os.environ
    assert "HTTP_PROXY" not in os.environ
    assert "HTTPS_PROXY" not in os.environ
    assert "127.0.0.1" in os.environ.get("NO_PROXY", "")
    assert "localhost" in os.environ.get("NO_PROXY", "")


def test_cloud_resilience_retries_direct_on_proxy_error():
    calls = []
    ok_resp = MagicMock(status_code=200, ok=True)

    def fake_get(url, **kwargs):
        calls.append(kwargs.get("proxies"))
        if len(calls) == 1:
            raise requests.exceptions.ProxyError("Dead local proxy")
        return ok_resp

    res = http_utils.call_with_cloud_resilience(fake_get, "https://api.openai.com/v1/models", timeout=3.0)
    assert res is ok_resp
    assert len(calls) == 2
    assert calls[1] == {"http": None, "https": None}


def test_local_ollama_bypasses_http_proxy(monkeypatch):
    seen_proxies = []

    class FakeResp:
        status_code = 200

        @staticmethod
        def json():
            return {"models": [{"name": "qwen2.5:3b", "size": 1000, "details": {}}]}

    def fake_get(url, **kwargs):
        seen_proxies.append((url, kwargs.get("proxies")))
        if url.endswith("/api/tags") or url.endswith("/api/ps"):
            return FakeResp()
        raise AssertionError(f"Unexpected URL: {url}")

    monkeypatch.setattr("core.hardware.models.requests.get", fake_get)
    monkeypatch.setattr(ModelRegistry, "inspect_ollama_model", classmethod(lambda cls, name, base_url=None: {"supports_vision": False}))

    models = ModelRegistry.get_ollama_models()
    assert len(models) == 1
    assert models[0]["name"] == "qwen2.5:3b"
    assert all(p == {"http": None, "https": None} for _, p in seen_proxies)


def test_openai_reasoning_models_omit_temperature(monkeypatch):
    captured_payloads = []

    class FakeResp:
        ok = True
        status_code = 200

        @staticmethod
        def json():
            return {"choices": [{"message": {"content": "OK"}}]}

    def fake_post(url, **kwargs):
        captured_payloads.append(kwargs.get("json"))
        return FakeResp()

    monkeypatch.setattr("core.services.llm_service.requests.post", fake_post)
    monkeypatch.setattr(settings, "OPENAI_API_KEY", "sk-test-1234567890")

    assert llm_service._generate_openai("hi", "o4-mini", 10) == "OK"
    assert "temperature" not in captured_payloads[-1]

    assert llm_service._generate_openai("hi", "gpt-4o", 10) == "OK"
    assert captured_payloads[-1]["temperature"] == 0.3


def test_explicit_ollama_provider_never_silently_switches_to_cloud(monkeypatch):
    monkeypatch.setattr(settings, "AI_INFERENCE_MODE", "auto")
    monkeypatch.setattr(settings, "GEMINI_API_KEY", "AIzaSyFakeKeyForTestOnly12345")
    monkeypatch.setattr(ModelRegistry, "get_ollama_models", staticmethod(lambda: []))
    monkeypatch.setattr(ModelRegistry, "get_lm_studio_models", staticmethod(lambda: []))

    # Even with cloud key configured, explicit provider='ollama' must NOT hijack to Gemini
    resolved = ExecutionEngine.select_llm_provider(
        requested_model="researcher-m4:latest",
        requested_provider="ollama",
    )
    assert resolved["provider"] == "none"
    assert resolved["model"] is None


def test_ai_status_and_async_chat_stream(monkeypatch):
    headers = _auth_headers()
    client = TestClient(app)

    monkeypatch.setattr(
        ModelRegistry,
        "get_registry",
        classmethod(
            lambda cls: {
                "active_provider": "ollama",
                "active_model": "qwen2.5:3b",
                "inference_mode": "auto",
                "allow_cloud_fallback": True,
                "has_local_llm": True,
                "ollama_daemon_online": True,
                "local_models": [{"name": "qwen2.5:3b", "provider": "ollama"}],
                "local_ollama_models": [{"name": "qwen2.5:3b", "provider": "ollama"}],
                "installed_local_models": [],
                "local_lm_studio_models": [],
                "cloud_providers": [],
                "available_models": [],
                "gemini_available": False,
                "openai_available": False,
                "anthropic_available": False,
                "openai_compatible_available": False,
                "memory_guidance": {},
            }
        ),
    )

    res_status = client.get("/api/v1/platform/ai/status", headers=headers)
    assert res_status.status_code == 200
    data = res_status.json()["data"]
    assert data["ollama_connection"]["status"] == "connected"
    assert data["ollama_connection"]["models"] == ["qwen2.5:3b"]

    monkeypatch.setattr(
        "core.api.v1.routes_platform._resolve_active_llm",
        lambda requested_model=None, requested_provider=None: ("ollama", "qwen2.5:3b"),
    )

    def fake_stream(**kwargs):
        yield {"type": "token", "delta": "Hello "}
        yield {"type": "token", "delta": "world"}
        yield {"type": "done", "text": "Hello world", "latency_ms": 12.0, "approx_tokens": 2}

    monkeypatch.setattr("core.services.llm_service.stream_generate", fake_stream)

    with client.stream(
        "POST",
        "/api/v1/platform/chat/stream",
        headers=headers,
        json={"query": "Say hello world", "provider": "ollama", "model": "qwen2.5:3b"},
    ) as stream_resp:
        assert stream_resp.status_code == 200
        body = "".join(stream_resp.iter_text())

    assert '"type": "meta"' in body
    assert '"delta": "Hello "' in body
    assert '"type": "done"' in body
    assert '"response": "Hello world"' in body
