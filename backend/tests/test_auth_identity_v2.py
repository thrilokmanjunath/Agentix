"""Identity v2 regression suite: owner bootstrap, role enforcement, session-bound
tokens, account management, and data-preserving migration.

Runs against the real app with NO auth override (file name matches the
``test_auth_`` exemption in conftest). Each test uses unique emails so suites
sharing the session DB stay independent.
"""
import secrets
import sqlite3
import uuid

import jwt
import pytest
from fastapi.testclient import TestClient

from core.api.main import app
from core.auth import ALGORITHM, SECRET_KEY, get_password_hash, verify_password
from core.models.models import User, UserSession
from core.repositories.database import SessionLocal

client = TestClient(app)
PW = "Correct-horse-9!"


def _email(tag: str) -> str:
    return f"{tag}_{uuid.uuid4().hex[:8]}@example.com"


def _register(email: str, password: str = PW, **extra):
    return client.post("/api/v1/auth/register", json={"email": email, "password": password, **extra})


def _login(email: str, password: str = PW):
    return client.post("/api/v1/auth/login", data={"username": email, "password": password})


def _auth(tok: str) -> dict:
    return {"Authorization": f"Bearer {tok}"}


def _set_role(email: str, role: str):
    db = SessionLocal()
    try:
        u = db.query(User).filter_by(email=email).first()
        u.role = role
        db.commit()
    finally:
        db.close()


@pytest.fixture
def desktop_mode(monkeypatch):
    monkeypatch.setenv("AGENTIX_DESKTOP_MODE", "true")
    yield


@pytest.fixture
def empty_identity(monkeypatch):
    """Simulate a fresh install: make every real user invisible to the bootstrap check."""
    import core.api.v1.routes_desktop as rd

    monkeypatch.setattr(rd, "_count_real_users", lambda db: 0)
    yield


# --------------------------------------------------------------------------- registration / roles

def test_register_ignores_client_supplied_role():
    r = _register(_email("escalate"), role="admin")
    assert r.status_code == 200, r.text
    assert r.json()["user"]["role"] == "user"


def test_login_works_and_wrong_password_rejected():
    e = _email("login")
    assert _register(e).status_code == 200
    assert _login(e).status_code == 200
    assert _login(e, "wrong-password-123").status_code == 401


def test_multibyte_long_password_never_500():
    pw = "пароль-" * 20  # > 72 bytes in UTF-8
    e = _email("mb")
    r = _register(e, pw)
    assert r.status_code == 200, r.text
    assert _login(e, pw).status_code == 200


def test_password_hash_is_backward_compatible_for_ascii():
    import bcrypt

    legacy = bcrypt.hashpw(b"legacy-password-1", bcrypt.gensalt(rounds=4)).decode()
    assert verify_password("legacy-password-1", legacy)


# --------------------------------------------------------------------------- session-bound tokens

def test_logout_revokes_token_immediately():
    e = _email("logout")
    tok = _register(e).json()["access_token"]
    assert client.get("/api/v1/auth/me", headers=_auth(tok)).status_code == 200
    assert client.post("/api/v1/auth/logout", headers=_auth(tok)).status_code == 200
    assert client.get("/api/v1/auth/me", headers=_auth(tok)).status_code == 401


def test_token_carries_session_id():
    tok = _register(_email("sid")).json()["access_token"]
    payload = jwt.decode(tok, SECRET_KEY, algorithms=[ALGORITHM])
    assert payload.get("sid")


def test_desktop_rejects_sessionless_token(desktop_mode):
    e = _email("nosid")
    uid = _register(e).json()["user"]["id"]
    forged = jwt.encode({"sub": uid, "email": e, "role": "user"}, SECRET_KEY, algorithm=ALGORITHM)
    assert client.get("/api/v1/auth/me", headers=_auth(forged)).status_code == 401


def test_desktop_never_provisions_users_from_token_claims(desktop_mode):
    e = _email("ghost")
    forged = jwt.encode({"sub": str(uuid.uuid4()), "email": e, "role": "admin", "sid": "x"}, SECRET_KEY, algorithm=ALGORITHM)
    assert client.get("/api/v1/auth/me", headers=_auth(forged)).status_code == 401
    db = SessionLocal()
    try:
        assert db.query(User).filter_by(email=e).first() is None
    finally:
        db.close()


def test_web_federated_provisioning_never_grants_admin():
    e = _email("fed")
    tok = jwt.encode({"sub": str(uuid.uuid4()), "email": e, "role": "admin"}, SECRET_KEY, algorithm=ALGORITHM)
    r = client.get("/api/v1/auth/me", headers=_auth(tok))
    assert r.status_code == 200
    assert r.json()["role"] == "user"


def test_disabled_user_gets_403_on_login_and_token_use():
    e = _email("disabled")
    tok = _register(e).json()["access_token"]
    db = SessionLocal()
    try:
        db.query(User).filter_by(email=e).update({"is_active": False})
        db.commit()
    finally:
        db.close()
    assert _login(e).status_code == 403
    assert client.get("/api/v1/auth/me", headers=_auth(tok)).status_code == 403


# --------------------------------------------------------------------------- password change

def test_change_password_requires_current_and_revokes_other_sessions():
    e = _email("chpw")
    tok1 = _register(e).json()["access_token"]
    tok2 = _login(e).json()["access_token"]
    bad = client.post("/api/v1/auth/change-password", headers=_auth(tok1),
                      json={"current_password": "nope-nope-1", "new_password": "New-password-77"})
    assert bad.status_code == 401
    weak = client.post("/api/v1/auth/change-password", headers=_auth(tok1),
                       json={"current_password": PW, "new_password": "short"})
    assert weak.status_code == 400
    ok = client.post("/api/v1/auth/change-password", headers=_auth(tok1),
                     json={"current_password": PW, "new_password": "New-password-77"})
    assert ok.status_code == 200, ok.text
    assert client.get("/api/v1/auth/me", headers=_auth(tok2)).status_code == 401  # other session revoked
    assert client.get("/api/v1/auth/me", headers=_auth(tok1)).status_code == 200  # current session kept
    assert _login(e, "New-password-77").status_code == 200
    assert _login(e).status_code == 401


# --------------------------------------------------------------------------- first-run bootstrap

def test_onboarding_refuses_once_real_users_exist(desktop_mode):
    victim = _email("victim")
    _register(victim)
    r = client.post("/api/v1/auth/desktop/onboarding",
                    json={"email": victim, "password": "Attacker-pass-1", "full_name": "x"})
    assert r.status_code == 409
    assert _login(victim).status_code == 200            # password unchanged
    assert _login(victim, "Attacker-pass-1").status_code == 401


def test_first_run_onboarding_creates_owner(desktop_mode, empty_identity):
    e = _email("owner")
    r = client.post("/api/v1/auth/desktop/onboarding", json={"email": e, "password": "Owner-pass-123", "full_name": "Owner"})
    assert r.status_code == 200, r.text
    assert r.json()["user"]["role"] == "owner"
    assert _login(e, "Owner-pass-123").status_code == 200


def test_first_run_onboarding_requires_password(desktop_mode, empty_identity):
    r = client.post("/api/v1/auth/desktop/onboarding", json={"email": _email("nopw"), "full_name": "x"})
    assert r.status_code == 400


def test_quick_login_never_issues_credential_free_token(desktop_mode):
    r = client.post("/api/v1/auth/desktop/quick-login")
    assert r.status_code in (401, 403, 410)
    assert "access_token" not in r.text


def test_desktop_status_reports_bootstrap_state(desktop_mode):
    r = client.get("/api/v1/auth/desktop/status")
    assert r.status_code == 200
    body = r.json()
    assert "has_registered_operator" in body and "has_owner" in body


# --------------------------------------------------------------------------- owner recovery

def test_owner_recovery_requires_filesystem_code(desktop_mode, tmp_path, monkeypatch):
    import core.api.v1.routes_desktop as rd

    e = _email("recover")
    _register(e)
    _set_role(e, "owner")
    monkeypatch.setattr(rd, "_recovery_code_path", lambda: tmp_path / "owner-recovery.txt")
    monkeypatch.setattr(rd, "_find_owner", lambda db: db.query(User).filter_by(email=e).first())

    assert client.post("/api/v1/auth/desktop/recovery/request").status_code == 200
    code = (tmp_path / "owner-recovery.txt").read_text().split()[-1]
    bad = client.post("/api/v1/auth/desktop/recovery/complete", json={"code": "WRONG", "new_password": "Recovered-pass-1"})
    assert bad.status_code == 401
    ok = client.post("/api/v1/auth/desktop/recovery/complete", json={"code": code, "new_password": "Recovered-pass-1"})
    assert ok.status_code == 200, ok.text
    assert _login(e, "Recovered-pass-1").status_code == 200
    # one-time: reuse fails
    again = client.post("/api/v1/auth/desktop/recovery/complete", json={"code": code, "new_password": "Recovered-pass-2"})
    assert again.status_code == 401


# --------------------------------------------------------------------------- admin user management

def _user_and_admin():
    ue, ae = _email("plain"), _email("admin")
    utok = _register(ue).json()
    _register(ae)
    _set_role(ae, "admin")
    atok = _login(ae).json()["access_token"]
    return ue, utok["user"]["id"], utok["access_token"], ae, atok


def test_admin_routes_enforce_role():
    ue, uid, utok, ae, atok = _user_and_admin()
    assert client.get("/api/v1/admin/users", headers=_auth(utok)).status_code == 403
    r = client.get("/api/v1/admin/users", headers=_auth(atok))
    assert r.status_code == 200
    assert any(u["email"] == ue for u in r.json()["users"])
    assert all("hashed_password" not in u for u in r.json()["users"])


def test_admin_can_disable_and_reset_user_but_user_cannot_escalate():
    ue, uid, utok, ae, atok = _user_and_admin()
    assert client.patch(f"/api/v1/admin/users/{uid}", headers=_auth(utok), json={"role": "admin"}).status_code == 403
    r = client.patch(f"/api/v1/admin/users/{uid}", headers=_auth(atok), json={"is_active": False})
    assert r.status_code == 200
    assert _login(ue).status_code == 403
    client.patch(f"/api/v1/admin/users/{uid}", headers=_auth(atok), json={"is_active": True})
    r = client.post(f"/api/v1/admin/users/{uid}/reset-password", headers=_auth(atok), json={"new_password": "Admin-set-pass-9"})
    assert r.status_code == 200
    assert client.get("/api/v1/auth/me", headers=_auth(utok)).status_code == 401  # sessions revoked
    assert _login(ue, "Admin-set-pass-9").status_code == 200


def test_admin_cannot_modify_owner_or_grant_owner():
    ue, uid, utok, ae, atok = _user_and_admin()
    oe = _email("theowner")
    oid = _register(oe).json()["user"]["id"]
    _set_role(oe, "owner")
    assert client.patch(f"/api/v1/admin/users/{oid}", headers=_auth(atok), json={"is_active": False}).status_code == 403
    assert client.patch(f"/api/v1/admin/users/{oid}", headers=_auth(atok), json={"role": "user"}).status_code == 403
    assert client.patch(f"/api/v1/admin/users/{uid}", headers=_auth(atok), json={"role": "owner"}).status_code in (400, 403)


def test_ai_policy_change_requires_admin():
    ue, uid, utok, ae, atok = _user_and_admin()
    r = client.post("/api/v1/platform/ai/config", headers=_auth(utok), json={"inference_mode": "auto", "allow_cloud_fallback": True})
    assert r.status_code == 403


# --------------------------------------------------------------------------- migration

def _make_legacy_db(path):
    con = sqlite3.connect(path)
    con.executescript(
        """
        CREATE TABLE users (id VARCHAR PRIMARY KEY, email VARCHAR UNIQUE NOT NULL, full_name VARCHAR,
            hashed_password VARCHAR NOT NULL, role VARCHAR, is_active BOOLEAN, onboarding_completed BOOLEAN,
            preferences_json TEXT, created_at DATETIME, two_factor_enabled BOOLEAN NOT NULL DEFAULT 0,
            two_factor_secret_encrypted VARCHAR, two_factor_confirmed_at DATETIME);
        """
    )
    rows = [
        ("guest_user", "guest@agentix.local", "!disabled", "guest", 1, "2026-01-01"),
        ("u-old-user", "first@x.com", "h", "user", 1, "2026-01-02"),
        ("u-admin-b", "adminb@x.com", "h", "admin", 1, "2026-01-05"),
        ("u-admin-a", "admina@x.com", "h", "admin", 1, "2026-01-03"),
        ("u-weird", "weird@x.com", "h", "superuser", 1, "2026-01-06"),
    ]
    con.executemany(
        "INSERT INTO users (id,email,hashed_password,role,is_active,created_at,two_factor_enabled) VALUES (?,?,?,?,?,?,0)",
        rows,
    )
    con.commit()
    con.close()


def test_identity_migration_promotes_one_owner_preserves_rows_and_is_idempotent(tmp_path):
    from core.auth.identity_migration import migrate_identity

    db = tmp_path / "legacy.db"
    _make_legacy_db(db)
    report = migrate_identity(str(db), backup_dir=str(tmp_path / "backups"))
    assert report["owner_id"] == "u-admin-a"  # oldest active admin
    assert report["backup_path"] and (tmp_path / "backups").exists()
    con = sqlite3.connect(db)
    roles = dict(con.execute("select id, role from users").fetchall())
    con.close()
    assert len(roles) == 5
    assert roles["u-admin-a"] == "owner"
    assert roles["u-admin-b"] == "admin"
    assert roles["u-weird"] == "user"  # unknown role normalised, row kept
    assert roles["guest_user"] == "guest"
    second = migrate_identity(str(db), backup_dir=str(tmp_path / "backups"))
    assert second["changed"] is False
    con = sqlite3.connect(db)
    assert con.execute("select count(*) from users where role='owner'").fetchone()[0] == 1
    con.close()


def test_identity_migration_without_admin_promotes_oldest_real_user(tmp_path):
    from core.auth.identity_migration import migrate_identity

    db = tmp_path / "legacy2.db"
    _make_legacy_db(db)
    con = sqlite3.connect(db)
    con.execute("update users set role='user' where role='admin'")
    con.commit()
    con.close()
    report = migrate_identity(str(db), backup_dir=str(tmp_path / "b"))
    assert report["owner_id"] == "u-old-user"


def test_identity_migration_web_mode_never_promotes_plain_user(tmp_path):
    from core.auth.identity_migration import migrate_identity_engine
    from sqlalchemy import create_engine

    db = tmp_path / "web.db"
    _make_legacy_db(db)
    con = sqlite3.connect(db)
    con.execute("update users set role='user' where role='admin'")
    con.commit()
    con.close()
    eng = create_engine(f"sqlite:///{db}")
    report = migrate_identity_engine(eng, backup_dir=str(tmp_path / "b"), allow_user_promotion=False)
    eng.dispose()
    assert report["owner_id"] is None
    con = sqlite3.connect(db)
    assert con.execute("select count(*) from users where role='owner'").fetchone()[0] == 0
    con.close()


def test_web_sessionless_tokens_revoked_by_logout():
    import time as _t

    e = _email("websess")
    uid = _register(e).json()["user"]["id"]
    old = jwt.encode({"sub": uid, "email": e, "iat": int(_t.time()) - 10, "exp": int(_t.time()) + 3600}, SECRET_KEY, algorithm=ALGORITHM)
    assert client.get("/api/v1/auth/me", headers=_auth(old)).status_code == 200
    tok = _login(e).json()["access_token"]
    client.post("/api/v1/auth/logout", headers=_auth(tok))
    assert client.get("/api/v1/auth/me", headers=_auth(old)).status_code == 401


def test_logout_revokes_only_current_session_unless_all_requested():
    e = _email("multisess")
    tok_a = _register(e).json()["access_token"]
    tok_b = _login(e).json()["access_token"]
    assert client.get("/api/v1/auth/me", headers=_auth(tok_a)).status_code == 200
    assert client.get("/api/v1/auth/me", headers=_auth(tok_b)).status_code == 200

    assert client.post("/api/v1/auth/logout", headers=_auth(tok_a)).status_code == 200
    assert client.get("/api/v1/auth/me", headers=_auth(tok_a)).status_code == 401
    assert client.get("/api/v1/auth/me", headers=_auth(tok_b)).status_code == 200

    tok_c = _login(e).json()["access_token"]
    assert client.post("/api/v1/auth/logout?all_sessions=true", headers=_auth(tok_b)).status_code == 200
    assert client.get("/api/v1/auth/me", headers=_auth(tok_b)).status_code == 401
    assert client.get("/api/v1/auth/me", headers=_auth(tok_c)).status_code == 401
