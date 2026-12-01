"""Aggressive negative & failure-path QA suite covering Auth, AI, Ingestion, OCR, and Backup."""

import io
import json
import zipfile
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

import jwt
from fastapi.testclient import TestClient

from core.api.main import app
from core.auth import ALGORITHM, SECRET_KEY, get_current_user
from core.config import settings
from core.models.models import User
from core.repositories.database import SessionLocal, init_db


def test_auth_negative_and_failure_paths(monkeypatch):
    app.dependency_overrides.clear()
    init_db()
    client = TestClient(app)

    # 1. Empty credentials & invalid email & weak password on /auth/register
    assert client.post("/api/v1/auth/register", json={"email": "", "password": ""}).status_code == 422
    assert client.post("/api/v1/auth/register", json={"email": "not-an-email", "password": "StrongPass!123"}).status_code in (400, 422)
    assert client.post("/api/v1/auth/register", json={"email": "weak@agentix.local", "password": "123"}).status_code in (400, 422)

    # 2. Duplicate registration rejected cleanly (never silently elevates role)
    reg1 = client.post(
        "/api/v1/auth/register",
        json={"email": "qa_dup@agentix.local", "password": "StrongPass!123", "full_name": "QA User", "role": "admin"},
    )
    if reg1.status_code == 200:
        assert reg1.json()["user"]["role"] != "admin"
    reg2 = client.post(
        "/api/v1/auth/register",
        json={"email": "qa_dup@agentix.local", "password": "StrongPass!123", "full_name": "QA User"},
    )
    assert reg2.status_code in (400, 409)

    try:
        # 3. Invalid credentials on login (OAuth2PasswordRequestForm uses form data)
        bad_login = client.post("/api/v1/auth/login", data={"username": "qa_dup@agentix.local", "password": "WrongPassword!99"})
        assert bad_login.status_code == 401

        # 4. Expired & corrupted JWTs rejected on protected routes (with desktop mode gating active)
        monkeypatch.setenv("AGENTIX_DESKTOP_MODE", "true")
        expired_tok = jwt.encode(
            {"sub": "qa-id", "email": "qa_dup@agentix.local", "exp": datetime.now(timezone.utc) - timedelta(minutes=5)},
            SECRET_KEY,
            algorithm=ALGORITHM,
        )
        assert client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {expired_tok}"}).status_code == 401
        assert client.get("/api/v1/auth/me", headers={"Authorization": "Bearer not.a.valid.jwt"}).status_code == 401

        # 5. Missing Google OAuth configuration fails honestly without crashing local auth
        monkeypatch.delenv("GOOGLE_CLIENT_ID", raising=False)
        monkeypatch.delenv("GOOGLE_CLIENT_SECRET", raising=False)
        g_bad = client.post("/api/v1/auth/google/verify", json={"id_token": "fake-unsigned-token"})
        assert g_bad.status_code in (400, 401, 403, 503)
    finally:
        db = SessionLocal()
        try:
            u = db.query(User).filter_by(email="qa_dup@agentix.local").first()
            if u:
                db.delete(u)
                db.commit()
        finally:
            db.close()


def test_ai_negative_paths_and_local_only_privacy(monkeypatch):
    init_db()
    client = TestClient(app)

    # 1. Local-only privacy mode blocks cloud inference requests
    monkeypatch.setattr(settings, "AI_INFERENCE_MODE", "local")
    monkeypatch.setattr(settings, "AI_ALLOW_CLOUD_FALLBACK", False)
    r_block = client.post(
        "/api/v1/platform/chat",
        json={"query": "Summarize confidential data", "provider": "openai", "model": "gpt-4o"},
    )
    assert r_block.status_code in (200, 400, 403)
    if r_block.status_code == 200:
        payload = r_block.json()
        # Local-only mode MUST NEVER dispatch to cloud OpenAI
        assert payload.get("data", {}).get("provider") != "openai"

    # 2. Ollama unreachable handled gracefully without crashing
    from core.services.llm_service import test_provider_connection
    res = test_provider_connection("ollama", base_url="http://127.0.0.1:59999")
    assert res["status"] in ("offline", "error", "unreachable", "disconnected")


def test_ingestion_and_document_negative_paths(tmp_path):
    init_db()
    client = TestClient(app)

    # 1. Unsupported extension rejected at upload/init
    bad_ext = client.post(
        "/api/v1/dataset/upload/init",
        json={"file_name": "payload.exe", "total_chunks": 1, "total_size": 100},
    )
    assert bad_ext.status_code in (400, 415, 422)

    # 2. Zero-byte dataset rejected cleanly
    empty_init = client.post(
        "/api/v1/dataset/upload/init",
        json={"file_name": "empty.csv", "total_chunks": 1, "total_size": 0},
    )
    assert empty_init.status_code in (400, 422)

    # 3. Corrupt PDF & unsupported document extension rejected cleanly on /documents/upload
    bad_doc_ext = client.post(
        "/api/v1/documents/upload",
        files={"file": ("malware.exe", b"MZ\x90\x00evil", "application/octet-stream")},
    )
    assert bad_doc_ext.status_code in (400, 415, 422)

    bad_pdf = client.post(
        "/api/v1/documents/upload",
        files={"file": ("corrupt.pdf", b"%PDF-1.4\ncorrupted-garbage-bytes", "application/pdf")},
    )
    assert bad_pdf.status_code in (200, 400, 422)
    if bad_pdf.status_code == 200:
        doc_id = bad_pdf.json()["data"]["id"]
        # Poll briefly — must either fail cleanly or record warnings, never crash the server
        import time
        for _ in range(20):
            st = client.get(f"/api/v1/documents/{doc_id}")
            assert st.status_code == 200
            if st.json()["data"]["status"] in ("completed", "failed"):
                break
            time.sleep(0.25)

    # 4. Empty/malformed ZIP rejected on /system/restore
    bad_zip = client.post(
        "/api/v1/system/restore",
        files={"file": ("notazip.zip", b"not-a-zip-archive", "application/zip")},
    )
    assert bad_zip.status_code == 400

    # 5. Cleanup QA user if created
    db = SessionLocal()
    try:
        u = db.query(User).filter_by(email="qa_dup@agentix.local").first()
        if u:
            db.delete(u)
            db.commit()
    finally:
        db.close()
