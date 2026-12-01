import io
import json
from PIL import Image, ImageDraw
from fastapi.testclient import TestClient

from core.api.main import app
from core.auth import create_access_token
from core.config import settings
from core.models.models import ChatAttachment, Conversation, User
from core.repositories.database import SessionLocal, init_db


def _user_headers(email: str, role: str = "user") -> tuple[str, dict]:
    init_db()
    db = SessionLocal()
    try:
        user = db.query(User).filter_by(email=email).first()
        if not user:
            user = User(email=email, full_name=email.split("@")[0], hashed_password="h", role=role)
            db.add(user)
            db.commit()
            db.refresh(user)
        token = create_access_token({"sub": user.id, "email": user.email, "role": user.role})
        return user.id, {"Authorization": f"Bearer {token}"}
    finally:
        db.close()


def _make_png_bytes(text: str = "AGENTIX TEST 123") -> bytes:
    im = Image.new("RGB", (300, 100), (255, 255, 255))
    draw = ImageDraw.Draw(im)
    draw.text((20, 40), text, fill=(0, 0, 0))
    buf = io.BytesIO()
    im.save(buf, format="PNG")
    return buf.getvalue()


def test_attachment_magic_bytes_and_ownership(monkeypatch, tmp_path):
    monkeypatch.setenv("AGENTIX_DATA_DIR", str(tmp_path))
    app.dependency_overrides.clear()
    _, h1 = _user_headers("alice_mm@agentix.local", role="user")
    _, h2 = _user_headers("bob_mm@agentix.local", role="user")
    client = TestClient(app)

    # Reject spoofed file claiming .png
    bad = client.post(
        "/api/v1/platform/attachments/image",
        headers=h1,
        files={"file": ("evil.png", b"<script>alert(1)</script>", "image/png")},
    )
    assert bad.status_code == 400

    # Accept genuine PNG
    png_bytes = _make_png_bytes()
    ok = client.post(
        "/api/v1/platform/attachments/image",
        headers=h1,
        files={"file": ("chart.png", png_bytes, "image/png")},
    )
    assert ok.status_code == 200
    att_id = ok.json()["data"]["id"]

    # Owner can fetch raw image; second user cannot
    raw_ok = client.get(f"/api/v1/platform/attachments/{att_id}/raw", headers=h1)
    assert raw_ok.status_code == 200
    assert raw_ok.headers["content-type"].startswith("image/png")

    raw_forbidden = client.get(f"/api/v1/platform/attachments/{att_id}/raw", headers=h2)
    assert raw_forbidden.status_code == 403


def test_vision_and_text_only_ocr_fallback_routing(monkeypatch, tmp_path):
    monkeypatch.setenv("AGENTIX_DATA_DIR", str(tmp_path))
    monkeypatch.setattr(settings, "AI_INFERENCE_MODE", "local")
    _, headers = _user_headers("vision_op@agentix.local", role="admin")
    client = TestClient(app)

    png_bytes = _make_png_bytes("Q4 REVENUE $9.2M")
    up = client.post(
        "/api/v1/platform/attachments/image",
        headers=headers,
        files={"file": ("q4.png", png_bytes, "image/png")},
    )
    assert up.status_code == 200
    att_id = up.json()["data"]["id"]

    captured_calls = []

    def fake_stream_generate(**kwargs):
        captured_calls.append(kwargs)
        yield {"type": "token", "delta": "Confirmed.", "provider": kwargs.get("provider"), "model": kwargs.get("model")}
        yield {"type": "done", "text": "Confirmed.", "provider": kwargs.get("provider"), "model": kwargs.get("model"), "latency_ms": 15.0, "approx_tokens": 1}

    monkeypatch.setattr("core.services.llm_service.stream_generate", fake_stream_generate)

    # Case A: Vision model -> forwards base64 images payload cleanly
    monkeypatch.setattr(
        "core.api.v1.routes_platform._resolve_active_llm",
        lambda requested_model=None, requested_provider=None: ("ollama", "llava:latest"),
    )
    monkeypatch.setattr("core.services.llm_service.model_supports_vision", lambda p, m: True)

    r_vision = client.post(
        "/api/v1/platform/chat/stream",
        headers=headers,
        json={"query": "Describe this chart", "attachment_ids": [att_id]},
    )
    assert r_vision.status_code == 200
    assert captured_calls[-1]["images"] is not None
    assert len(captured_calls[-1]["images"]) == 1
    assert '"vision_fallback_ocr": false' in r_vision.text.lower()

    # Case B: Text-only model -> triggers PaddleOCR locally, injects extracted text, respects local-only
    monkeypatch.setattr(
        "core.api.v1.routes_platform._resolve_active_llm",
        lambda requested_model=None, requested_provider=None: ("ollama", "qwen2.5:3b"),
    )
    monkeypatch.setattr("core.services.llm_service.model_supports_vision", lambda p, m: False)
    monkeypatch.setattr(
        "core.documents.ocr_engine.extract_image_text",
        lambda p: {"ok": True, "engine": "PaddleOCR", "full_text": "Q4 REVENUE $9.2M", "avg_confidence": 0.99, "lines": [], "warnings": []},
    )

    r_text = client.post(
        "/api/v1/platform/chat/stream",
        headers=headers,
        json={"query": "What revenue is shown?", "attachment_ids": [att_id]},
    )
    assert r_text.status_code == 200
    assert captured_calls[-1]["images"] is None
    assert "Q4 REVENUE $9.2M" in captured_calls[-1]["messages"][0]["content"]
    assert '"vision_fallback_ocr": true' in r_text.text.lower()

    # Extract conv_id and message_id from SSE done event, then test feedback & in-place regenerate
    done_payload = None
    for line in r_text.text.splitlines():
        if line.startswith("data:"):
            obj = json.loads(line[5:].strip())
            if obj.get("type") == "done":
                done_payload = obj
    assert done_payload is not None
    conv_id = done_payload["conversation_id"]
    msg_id = done_payload["message_id"]

    fb = client.post(
        f"/api/v1/platform/conversations/{conv_id}/messages/{msg_id}/feedback",
        headers=headers,
        json={"feedback": "up"},
    )
    assert fb.status_code == 200
    assert fb.json()["data"]["feedback"] == "up"

    regen = client.post(
        "/api/v1/platform/chat/stream",
        headers=headers,
        json={"query": "What revenue is shown?", "conversation_id": conv_id, "regenerate_message_id": msg_id},
    )
    assert regen.status_code == 200

    hist = client.get(f"/api/v1/platform/conversations/{conv_id}", headers=headers).json()["data"]
    user_turns = [m for m in hist["messages"] if m["role"] == "user"]
    assert len(user_turns) == 1  # regenerate in-place did not duplicate user message
