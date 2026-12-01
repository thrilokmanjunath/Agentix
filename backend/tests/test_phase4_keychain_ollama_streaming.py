import json
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from fastapi.testclient import TestClient

from core.api.main import app
from core.auth import create_access_token
from core.config import settings
from core.hardware.models import ModelRegistry
from core.models.models import User
from core.repositories.database import SessionLocal, init_db
from core.services import llm_service


def _auth_headers(email: str = "phase4_tester@agentix.local") -> dict:
    init_db()
    db = SessionLocal()
    try:
        user = db.query(User).filter_by(email=email).first()
        if not user:
            user = User(email=email, full_name="Phase4 Tester", hashed_password="hash", role="admin")
            db.add(user)
            db.commit()
            db.refresh(user)
        token = create_access_token({"sub": user.id, "email": user.email, "role": user.role})
        return {"Authorization": f"Bearer {token}"}
    finally:
        db.close()


def test_save_runtime_config_strips_secrets_and_blocks_ssrf(monkeypatch, tmp_path):
    cfg_file = tmp_path / "ai_runtime_config.json"
    monkeypatch.setattr(llm_service, "_RUNTIME_CONFIG_PATH", str(cfg_file))
    monkeypatch.setenv("AGENTIX_DATA_DIR", str(tmp_path))
    monkeypatch.setattr(settings, "AI_PROVIDER", settings.AI_PROVIDER)
    monkeypatch.setattr(settings, "AI_INFERENCE_MODE", settings.AI_INFERENCE_MODE)
    monkeypatch.setattr(settings, "OPENAI_API_KEY", settings.OPENAI_API_KEY)
    monkeypatch.setattr(settings, "OPENAI_MODEL", settings.OPENAI_MODEL)

    # Fake credential store in memory for isolation
    stored = {}
    monkeypatch.setattr(llm_service.credential_store, "set_secret", lambda p, s, tenant_id="default": stored.setdefault(p, s) and f"{s[:4]}...{s[-4:]}")
    monkeypatch.setattr(llm_service.credential_store, "get_secret", lambda p, tenant_id="default": stored.get(p))
    monkeypatch.setattr(llm_service.credential_store, "delete_secret", lambda p, tenant_id="default": stored.pop(p, None) is not None)
    monkeypatch.setattr(llm_service.credential_store, "storage_backend_name", lambda: "MockKeychain")

    masked = llm_service.save_runtime_ai_config({
        "ai_provider": "openai",
        "active_model": "gpt-4o-mini",
        "inference_mode": "auto",
        "openai_api_key": "sk-test-secret-value-9988",
    })
    assert masked["has_openai_key"] is True
    assert stored["openai"] == "sk-test-secret-value-9988"

    written = json.loads(cfg_file.read_text(encoding="utf-8"))
    assert "openai_api_key" not in written
    assert "9988" not in cfg_file.read_text(encoding="utf-8")

    with pytest.raises(llm_service.LLMUnavailableError):
        llm_service.save_runtime_ai_config({"ollama_base_url": "http://169.254.169.254/latest"})


def test_cloud_discovery_propagates_401_error(monkeypatch):
    class FakeResp:
        status_code = 401
        ok = False
        content = b'{"error":{"message":"Invalid API key"}}'

        @staticmethod
        def json():
            return {"error": {"message": "Invalid API key"}}

    monkeypatch.setattr("core.hardware.models.requests.get", lambda *a, **k: FakeResp())
    disc = ModelRegistry.discover_cloud_models("openai", api_key="sk-bad-key-12345678", force_refresh=True)
    assert disc["auth_error"] is True
    assert disc["valid"] is False
    assert disc["live"] is False
    assert "401" in (disc.get("error") or "")

    conn = llm_service.test_provider_connection("openai", api_key="sk-bad-key-12345678")
    assert conn["status"] == "invalid_key"


def test_ollama_show_vision_and_pull_stream_and_delete(monkeypatch):
    class ShowResp:
        status_code = 200
        content = b"{}"

        @staticmethod
        def json():
            return {
                "capabilities": ["completion", "vision"],
                "details": {"family": "qwen25vl", "parameter_size": "7.6B", "quantization_level": "Q4_K_M"},
                "model_info": {"qwen25vl.context_length": 32768},
            }

    monkeypatch.setattr("core.hardware.models.requests.post", lambda *a, **k: ShowResp())
    info = ModelRegistry.inspect_ollama_model("qwen2.5vl:7b")
    assert info["supports_vision"] is True
    assert info["context_length"] == 32768

    class StreamPullResp:
        ok = True
        status_code = 200

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def iter_lines(self, decode_unicode=True):
            yield json.dumps({"status": "pulling manifest", "total": 100, "completed": 25})
            yield json.dumps({"status": "success", "total": 100, "completed": 100})

    monkeypatch.setattr("core.services.llm_service.requests.post", lambda *a, **k: StreamPullResp())
    monkeypatch.setattr("core.hardware.detector.HardwareDetector.get_disk_info", staticmethod(lambda: {"free_gb": 20.0}))
    events = list(llm_service.pull_ollama_model_stream("qwen2.5:3b"))
    assert events[-1]["done"] is True
    assert events[0]["percent"] == 25.0

    del_resp = MagicMock(ok=True, status_code=200)
    monkeypatch.setattr("core.services.llm_service.requests.delete", lambda *a, **k: del_resp)
    res = llm_service.delete_ollama_model("qwen2.5:3b")
    assert res["deleted"] is True


def test_sse_chat_stream_and_local_lock(monkeypatch):
    monkeypatch.setattr(settings, "AI_INFERENCE_MODE", "local")
    with pytest.raises(llm_service.LLMUnavailableError):
        list(llm_service.stream_generate("Hello", provider="openai"))

    headers = _auth_headers()
    client = TestClient(app)

    monkeypatch.setattr(
        "core.api.v1.routes_platform._resolve_active_llm",
        lambda requested_model=None, requested_provider=None: ("ollama", "qwen2.5:3b"),
    )
    monkeypatch.setattr(
        "core.services.llm_service.stream_generate",
        lambda **kwargs: iter([
            {"type": "token", "delta": "Hello ", "provider": "ollama", "model": "qwen2.5:3b"},
            {"type": "token", "delta": "world", "provider": "ollama", "model": "qwen2.5:3b"},
            {"type": "done", "text": "Hello world", "provider": "ollama", "model": "qwen2.5:3b", "latency_ms": 12.0, "approx_tokens": 2},
        ]),
    )

    resp = client.post(
        "/api/v1/platform/chat/stream",
        headers=headers,
        json={"query": "My email is test@example.com, summarize cleanly."},
    )
    assert resp.status_code == 200
    body = resp.text
    assert '"delta": "Hello "' in body
    assert '"response": "Hello world"' in body

    # Keychain endpoints via API
    monkeypatch.setattr(settings, "OPENAI_API_KEY", settings.OPENAI_API_KEY)
    monkeypatch.setattr(settings, "AI_PROVIDER", settings.AI_PROVIDER)
    monkeypatch.setattr(llm_service.credential_store, "set_secret", lambda p, s: "sk-t...1234")
    monkeypatch.setattr(llm_service.credential_store, "storage_backend_name", lambda: "MockKeychain")
    save_r = client.post(
        "/api/v1/platform/ai/keys/openai",
        headers=headers,
        json={"api_key": "sk-test-api-key-1234"},
    )
    assert save_r.status_code == 200
    assert save_r.json()["data"]["masked"] == "sk-t...1234"
