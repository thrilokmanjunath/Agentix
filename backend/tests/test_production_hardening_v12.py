"""Comprehensive verification tests for Agentix v1.2.0 production hardening."""
from __future__ import annotations

import hashlib
import os
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

BACKEND_DIR = Path(__file__).resolve().parent.parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from core.api.main import app
from core.api.v1 import routes_auth
from core.api.v1.routes_auth import issue_session_token
from core.auth import create_access_token, get_current_user, get_password_hash, introspect_token, set_user_context
from core.auth.entitlements import reconcile_company_registry, validate_company_registry_records
from core.auth.google_oauth import verify_google_claims
from core.auth.rbac import Permission, Role, get_user_permissions, has_permission
from core.auth.totp import compute_totp_code, generate_totp_secret
from core.models.models import DocumentChunk, DocumentRecord, EntitlementAuditLog, EntitlementEntry, User, UserSession
from core.rag.hybrid import generate_hyde_passage, hybrid_search_documents
from core.repositories.database import Base, SessionLocal, engine
from core.services.data_service import data_service

client = TestClient(app)


@pytest.fixture(autouse=True)
def real_auth_enforcement():
    """Bypass conftest's mock admin override so real JWT and RBAC checks run."""
    Base.metadata.create_all(bind=engine)
    orig_u = app.dependency_overrides.pop(get_current_user, None)
    orig_s = app.dependency_overrides.pop(set_user_context, None)
    try:
        yield
    finally:
        if orig_u is not None:
            app.dependency_overrides[get_current_user] = orig_u
        if orig_s is not None:
            app.dependency_overrides[set_user_context] = orig_s


def _create_user(db, email: str, role: str = "user", password: str = "Str0ngPass!23", tier: str = "standard", active: bool = True) -> User:
    existing = db.query(User).filter_by(email=email).first()
    if existing:
        existing.role = role
        existing.entitlement_tier = tier
        existing.is_active = active
        existing.hashed_password = get_password_hash(password)
        db.commit()
        db.refresh(existing)
        return existing
    u = User(
        email=email,
        full_name=email.split("@")[0],
        hashed_password=get_password_hash(password),
        role=role,
        entitlement_tier=tier,
        is_active=active,
        onboarding_completed=True,
    )
    db.add(u)
    db.commit()
    db.refresh(u)
    return u


def _auth_headers(db, user: User) -> dict:
    token = issue_session_token(db, user)
    return {"Authorization": f"Bearer {token}"}


def test_rbac_deny_by_default_and_pro_never_admin():
    assert get_user_permissions("unknown_custom_role") == []
    assert has_permission("unknown_custom_role", Permission.DATASET_READ) is False
    assert has_permission(Role.PRO_CUSTOMER.value, Permission.SYSTEM_ADMIN) is False
    assert has_permission("pro", Permission.SYSTEM_ADMIN) is False
    assert has_permission(Role.OWNER.value, Permission.SYSTEM_ADMIN) is True


def test_pro_customer_blocked_from_admin_and_ollama_controls():
    db = SessionLocal()
    try:
        pro_user = _create_user(db, "pro_cust@agentix.test", role="user", tier="pro")
        headers = _auth_headers(db, pro_user)
    finally:
        db.close()

    assert client.get("/api/v1/admin/users", headers=headers).status_code == 403
    assert client.get("/api/v1/admin/entitlements", headers=headers).status_code == 403
    assert client.get("/api/v1/admin/audit-logs", headers=headers).status_code == 403
    assert client.post("/api/v1/platform/ai/ollama/start", headers=headers).status_code == 403
    assert client.delete("/api/v1/platform/ai/ollama/models/qwen2.5:3b", headers=headers).status_code == 403


def test_69_id_company_registry_validation_and_reconciliation():
    records = (
        [{"company_account_id": f"ADM-{i:03d}", "entitlement_type": "admin", "email": f"adm{i}@corp.test"} for i in range(1, 11)]
        + [{"company_account_id": f"PRO-{i:03d}", "entitlement_type": "pro_customer", "email": f"cust{i}@corp.test"} for i in range(1, 60)]
    )
    val = validate_company_registry_records(records)
    assert val["exact_69_match"] is True
    assert val["admin_count"] == 10
    assert val["customer_count"] == 59

    # Reject wrong counts cleanly (never fabricating IDs)
    bad = validate_company_registry_records(records[:-1])
    assert bad["exact_69_match"] is False

    db = SessionLocal()
    try:
        owner = _create_user(db, "owner_reg@agentix.test", role="owner")
        cust1 = _create_user(db, "cust1@corp.test", role="user", tier="standard")
        report = reconcile_company_registry(db, records, actor_user_id=owner.id, require_exact_69=True)
        assert report["total_unique"] == 69
        assert report["admin_count"] == 10
        assert report["customer_count"] == 59

        db.refresh(cust1)
        assert cust1.entitlement_tier == "pro"
        assert cust1.company_account_id == "PRO-001"
        assert cust1.role == "user"  # Pro customer never elevated to admin

        owner_headers = _auth_headers(db, owner)
        res = client.get("/api/v1/admin/users?entitlement_tier=pro&q=cust1", headers=owner_headers)
        assert res.status_code == 200
        assert any(u["email"] == "cust1@corp.test" for u in res.json()["users"])
        assert res.json()["registry"]["reconciled_exact_69"] is True
    finally:
        db.close()


def test_google_oauth_fail_closed_when_client_id_missing(monkeypatch):
    monkeypatch.delenv("GOOGLE_CLIENT_ID", raising=False)
    monkeypatch.delenv("NEXT_PUBLIC_GOOGLE_CLIENT_ID", raising=False)
    claims = {
        "iss": "https://accounts.google.com",
        "aud": "fake-client-id",
        "email": "user@corp.test",
        "email_verified": True,
        "exp": time.time() + 300,
    }
    with pytest.raises(ValueError, match="not configured"):
        verify_google_claims(claims)

    monkeypatch.setenv("GOOGLE_CLIENT_ID", "expected-aud")
    with pytest.raises(ValueError, match="Audience mismatch"):
        verify_google_claims(claims)


def test_password_reset_enumeration_resistant_and_revokes_sessions(monkeypatch):
    sent: list[tuple[str, str]] = []
    monkeypatch.setattr(routes_auth, "send_password_reset_email", lambda email, tok, expires_minutes=15: sent.append((email, tok)) or True)

    db = SessionLocal()
    try:
        user = _create_user(db, "reset_target@agentix.test", password="OldPassword123!")
        old_headers = _auth_headers(db, user)
    finally:
        db.close()

    # Non-existent email returns exact same 200 shape (no enumeration)
    r_missing = client.post("/api/v1/auth/forgot-password", json={"email": "nobody_xyz@agentix.test"})
    r_real = client.post("/api/v1/auth/forgot-password", json={"email": "reset_target@agentix.test"})
    assert r_missing.status_code == 200
    assert r_real.status_code == 200
    assert r_missing.json() == r_real.json()
    assert "token" not in r_real.text.lower() or "instructions" in r_real.text.lower()
    assert len(sent) == 1
    raw_token = sent[0][1]

    # Pre-reset session works
    assert client.get("/api/v1/auth/me", headers=old_headers).status_code == 200

    # Complete reset
    r_reset = client.post("/api/v1/auth/reset-password", json={"token": raw_token, "new_password": "NewStrongPassword!99"})
    assert r_reset.status_code == 200
    assert r_reset.json()["success"] is True

    # Old session immediately revoked & single-use token cannot be reused
    assert client.get("/api/v1/auth/me", headers=old_headers).status_code == 401
    assert client.post("/api/v1/auth/reset-password", json={"token": raw_token, "new_password": "AnotherPassword!99"}).status_code == 400


def test_introspect_and_revoke_all_other_sessions():
    db = SessionLocal()
    try:
        user = _create_user(db, "sess_user@agentix.test")
        tok1 = issue_session_token(db, user)
        tok2 = issue_session_token(db, user)
    finally:
        db.close()

    assert introspect_token(tok1)["active"] is True
    assert introspect_token(tok2)["active"] is True

    r = client.post(
        "/api/v1/auth/sessions/revoke",
        json={"revoke_all_others": True},
        headers={"Authorization": f"Bearer {tok2}"},
    )
    assert r.status_code == 200
    assert introspect_token(tok1)["active"] is False
    assert introspect_token(tok2)["active"] is True

    ticket = routes_auth.create_2fa_ticket(user.id, user.email)
    assert introspect_token(ticket)["active"] is False


def test_totp_replay_guard_and_setup_protection():
    secret = generate_totp_secret()
    db = SessionLocal()
    try:
        from core.auth.crypto import encrypt_secret
        user = _create_user(db, "totp_guard@agentix.test")
        user.two_factor_enabled = True
        user.two_factor_secret_encrypted = encrypt_secret(secret)
        user.last_totp_time_step = None
        db.commit()
        headers = _auth_headers(db, user)
        uid, email = user.id, user.email
    finally:
        db.close()

    # Active 2FA prevents overwriting secret on /2fa/setup
    assert client.post("/api/v1/auth/2fa/setup", headers=headers).status_code == 409

    # Challenge succeeds once per time step, then rejects replay of same code
    ticket = routes_auth.create_2fa_ticket(uid, email)
    code = compute_totp_code(secret, int(time.time() // 30))
    r1 = client.post("/api/v1/auth/2fa/challenge", json={"ticket": ticket, "code": code})
    assert r1.status_code == 200
    ticket2 = routes_auth.create_2fa_ticket(uid, email)
    r2 = client.post("/api/v1/auth/2fa/challenge", json={"ticket": ticket2, "code": code})
    assert r2.status_code == 401


def test_upload_session_idor_and_ssrf_blocked():
    db = SessionLocal()
    try:
        u1 = _create_user(db, "tenant1@agentix.test")
        u2 = _create_user(db, "tenant2@agentix.test")
        u1_id, u2_id = u1.id, u2.id
        h1 = _auth_headers(db, u1)
        h2 = _auth_headers(db, u2)
    finally:
        db.close()

    init_res = client.post(
        "/api/v1/dataset/upload/init",
        json={"file_name": "sales.csv", "total_size": 128, "total_chunks": 1, "chunk_size": 128},
        headers=h1,
    )
    assert init_res.status_code == 200
    upload_id = init_res.json()["upload_id"]

    # Another user cannot inspect or write chunks into tenant1's upload session
    assert client.get(f"/api/v1/dataset/upload/{upload_id}/status", headers=h2).status_code == 403
    assert client.post(
        "/api/v1/dataset/upload/complete",
        json={"upload_id": upload_id, "file_name": "sales.csv"},
        headers=h2,
    ).status_code == 403

    # SSRF internal metadata address rejected
    ssrf_res = client.post(
        "/api/v1/platform/ai/test-connection",
        json={"provider": "ollama", "base_url": "http://169.254.169.254/latest/meta-data"},
        headers=h1,
    )
    # Non-admins are now refused before the URL is even validated (403);
    # for admins the SSRF validator still answers 400 (covered in
    # test_rbac_matrix / test_security_remediation).
    assert ssrf_res.status_code in (400, 403)

    # DataService isolation: tenant2 never reads tenant1's cache entry
    data_service.store_dataset("shared_name.csv", {"target_column": "secret_col"}, user_id=u1_id)
    assert data_service.get_dataset("shared_name.csv", user_id=u2_id) is None


def test_multifile_batch_ingestion_isolation_and_hybrid_retrieval():
    db = SessionLocal()
    try:
        u1 = _create_user(db, "rag_u1@agentix.test")
        u2 = _create_user(db, "rag_u2@agentix.test")
        h1 = _auth_headers(db, u1)
        h2 = _auth_headers(db, u2)
    finally:
        db.close()

    doc_good_1 = (
        b"# Institutional Security Policy\n\n"
        b"All Agentix API keys are encrypted via OS Keychain isolation and never written to disk.\n"
    )
    doc_good_2 = (
        b"Quarter,Revenue,Latency_ms\n"
        b"Q1,1200000,14.2\n"
        b"Q2,1850000,11.8\n"
    )
    doc_bad = b"%NOT_A_REAL_PDF_CORRUPT"

    res = client.post(
        "/api/v1/documents/upload-batch?run_sync=true",
        headers=h1,
        data={"batch_name": "Hardening QA Batch"},
        files=[
            ("files", ("policy.md", doc_good_1, "text/markdown")),
            ("files", ("metrics.csv", doc_good_2, "text/csv")),
            ("files", ("corrupt.pdf", doc_bad, "application/pdf")),
        ],
    )
    assert res.status_code == 200
    payload = res.json()["data"]
    batch_id = payload["batch"]["id"]
    assert payload["batch"]["status"] == "partial_failure"
    assert len(payload["documents"]) == 2
    assert len(payload["errors"]) == 1

    # Tenant isolation on batches & search
    assert client.get(f"/api/v1/documents/batches/{batch_id}", headers=h2).status_code == 403
    s2 = client.post("/api/v1/documents/search", json={"query": "OS Keychain", "batch_id": batch_id}, headers=h2)
    assert s2.status_code == 200
    assert s2.json()["data"]["count"] == 0

    # Hybrid + HyDE + Rerank search succeeds for owner without emitting hypothetical text as citation
    s1 = client.post(
        "/api/v1/documents/search",
        json={"query": "How are API keys protected?", "batch_id": batch_id, "use_hyde": True, "use_rerank": True},
        headers=h1,
    )
    assert s1.status_code == 200
    hits = s1.json()["data"]["results"]
    assert len(hits) >= 1
    assert hits[0]["filename"] == "policy.md"
    assert s1.json()["data"]["retrieval_meta"]["hyde_used"] is True
    assert "Technical documentation discussing" not in hits[0]["snippet"]

    # Reindex & clean deletion including generated doc report
    doc_id = payload["documents"][0]["id"]
    reidx = client.post(f"/api/v1/documents/{doc_id}/reindex?run_sync=true", headers=h1)
    assert reidx.status_code == 200
    assert client.delete(f"/api/v1/documents/{doc_id}", headers=h1).status_code == 200
    assert client.get(f"/api/v1/documents/{doc_id}", headers=h1).status_code == 404
