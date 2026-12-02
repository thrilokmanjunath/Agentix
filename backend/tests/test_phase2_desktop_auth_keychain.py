import json
import tempfile
from pathlib import Path
from fastapi.testclient import TestClient

from core.api.main import app
from core.auth import get_current_user
from core.models.models import User, UserSettings, Workspace
from core.repositories.database import SessionLocal
from core.security.credentials import SecureCredentialStore, mask_secret

client = TestClient(app)


def test_mask_secret_helper():
    assert mask_secret("") == ""
    assert mask_secret("short") == "***"
    assert mask_secret("sk-proj-1234567890abcdef") == "sk-pro...cdef"


def test_credential_store_vault_and_plaintext_migration(monkeypatch):
    with tempfile.TemporaryDirectory() as tmpdir:
        monkeypatch.setenv("AGENTIX_DATA_DIR", tmpdir)
        # Force isolated encrypted vault path cleanly without mutating host Keychain
        import keyring
        from keyring.backends import fail
        monkeypatch.setattr(keyring, "get_keyring", lambda: fail.Keyring())

        store = SecureCredentialStore(service_name="com.agentix.test.vault")
        backend_label = store.set_secret("openai", "sk-test-secret-key-987654321")
        assert "Vault" in backend_label
        assert store.get_secret("openai") == "sk-test-secret-key-987654321"

        legacy_json = Path(tmpdir) / "legacy_ai_config.json"
        legacy_json.write_text(
            json.dumps({
                "ai_provider": "anthropic",
                "anthropic_api_key": "sk-ant-legacy-plain-12345",
                "inference_mode": "auto",
            }),
            encoding="utf-8",
        )
        migrated = store.migrate_plaintext_file(legacy_json)
        assert migrated == 1
        assert store.get_secret("anthropic") == "sk-ant-legacy-plain-12345"

        scrubbed = json.loads(legacy_json.read_text(encoding="utf-8"))
        assert "anthropic_api_key" not in scrubbed
        assert scrubbed["ai_provider"] == "anthropic"

        # Verify raw secrets never appear plaintext in vault file
        vault_raw = (Path(tmpdir) / "config" / ".vault.enc").read_text(encoding="utf-8")
        assert "sk-test-secret-key-987654321" not in vault_raw
        assert "sk-ant-legacy-plain-12345" not in vault_raw

        assert store.delete_secret("openai") is True
        assert store.get_secret("openai") is None


def test_desktop_onboarding_profile_settings_and_diagnostics(monkeypatch):
    with tempfile.TemporaryDirectory() as tmpdir:
        monkeypatch.setenv("AGENTIX_DATA_DIR", tmpdir)
        email = "desktop-onboard-test@agentix.local"
        db = SessionLocal()
        try:
            existing = db.query(User).filter(User.email == email).first()
            if existing:
                db.delete(existing)
                db.commit()

            # Ensure onboarding status endpoint responds
            res_status = client.get("/api/v1/auth/desktop/status")
            assert res_status.status_code == 200
            assert res_status.json()["db_integrity"]["ok"] is True

            # Complete onboarding cleanly
            res_ob = client.post(
                "/api/v1/auth/desktop/onboarding",
                json={
                    "full_name": "Ada Lovelace",
                    "email": email,
                    "use_local_operator": True,
                    "ai_provider": "ollama",
                    "inference_mode": "local",
                    "theme": "carbon",
                },
            )
            assert res_ob.status_code == 200, res_ob.text
            ob_data = res_ob.json()
            assert "access_token" in ob_data
            assert ob_data["user"]["full_name"] == "Ada Lovelace"
            assert ob_data["user"]["onboarding_completed"] is True

            token = ob_data["access_token"]
            headers = {"Authorization": f"Bearer {token}"}
            app.dependency_overrides.pop(get_current_user, None)

            # Profile read & update
            res_prof = client.get("/api/v1/platform/users/profile", headers=headers)
            assert res_prof.status_code == 200
            assert res_prof.json()["firstName"] == "Ada"
            assert res_prof.json()["lastName"] == "Lovelace"

            res_upd = client.post(
                "/api/v1/platform/users/profile",
                headers=headers,
                json={"aiPersona": "researcher", "department": "Quantum"},
            )
            assert res_upd.status_code == 200
            assert res_upd.json()["profile"]["aiPersona"] == "researcher"

            # User settings persisted with zero DB API keys
            res_set = client.post(
                "/api/v1/platform/users/settings",
                headers=headers,
                json={"llmProvider": "ollama", "theme": "alabaster", "inferenceMode": "local"},
            )
            assert res_set.status_code == 200

            # Workspace & Desktop dashboard (honest empty state)
            res_ws = client.get("/api/v1/platform/workspaces", headers=headers)
            assert res_ws.status_code == 200
            assert len(res_ws.json()["workspaces"]) >= 1

            res_dash = client.get("/api/v1/platform/desktop/dashboard", headers=headers)
            assert res_dash.status_code == 200
            dash_data = res_dash.json()["data"]
            assert isinstance(dash_data["workflow"]["nodes"], list)

            # Real operational diagnostics
            res_diag = client.get("/api/v1/system/diagnostics", headers=headers)
            assert res_diag.status_code == 200
            diag = res_diag.json()
            assert diag["status"] == "ok"
            assert diag["database"]["ok"] is True
            assert "keychain_backend" in diag["security"]

            # Refresh & Logout
            res_ref = client.post("/api/v1/auth/refresh", headers=headers)
            assert res_ref.status_code == 200
            assert "access_token" in res_ref.json()

            res_out = client.post("/api/v1/auth/logout", headers=headers)
            assert res_out.status_code == 200
            assert res_out.json()["success"] is True
        finally:
            u = db.query(User).filter(User.email == email).first()
            if u:
                db.query(UserSettings).filter(UserSettings.user_id == u.id).delete()
                db.query(Workspace).filter(Workspace.owner_id == u.id).delete()
                db.delete(u)
                db.commit()
            db.close()


def test_desktop_quick_login_guard_and_google_config(monkeypatch):
    # Outside desktop mode, quick-login must be blocked with 403
    monkeypatch.setenv("AGENTIX_DESKTOP_MODE", "false")
    res_blocked = client.post("/api/v1/auth/desktop/quick-login")
    assert res_blocked.status_code == 403

    # Google OAuth config returns runtime availability cleanly without crashing
    res_g = client.get("/api/v1/auth/google/config")
    assert res_g.status_code == 200
    g_data = res_g.json()
    assert "configured" in g_data
    assert "desktop_mode" in g_data

    # Inside desktop mode, quick-login provisions or returns an active admin operator
    db = SessionLocal()
    pre_existing_operator = db.query(User).filter(User.email == "operator@agentix.local").first() is not None
    db.close()
    try:
        monkeypatch.setenv("AGENTIX_DESKTOP_MODE", "true")
        res_ok = client.post("/api/v1/auth/desktop/quick-login")
        assert res_ok.status_code == 200, res_ok.text
        payload = res_ok.json()
        assert "access_token" in payload
        assert payload["user"]["onboarding_completed"] is True
        assert payload["user"]["role"] == "admin"
    finally:
        if not pre_existing_operator:
            db = SessionLocal()
            op = db.query(User).filter(User.email == "operator@agentix.local").first()
            if op:
                db.query(UserSettings).filter(UserSettings.user_id == op.id).delete()
                db.query(Workspace).filter(Workspace.owner_id == op.id).delete()
                db.delete(op)
                db.commit()
            db.close()


def test_custom_openai_normalization_and_desktop_headers(monkeypatch):
    from core.security.credentials import normalize_secret_provider
    from core.hardware import models as hw_models

    assert normalize_secret_provider("custom_openai") == "openai_compatible"
    assert normalize_secret_provider("openai-compatible") == "openai_compatible"

    hw_models._CLOUD_MODEL_CACHE[("openai_compatible", "test_key")] = (9999999999.0, {"models": ["test-model"]})
    hw_models.ModelRegistry.clear_cloud_cache("custom_openai")
    assert ("openai_compatible", "test_key") not in hw_models._CLOUD_MODEL_CACHE

    monkeypatch.setenv("AGENTIX_DESKTOP_MODE", "true")
    res = client.options(
        "/api/v1/platform/ai/status",
        headers={
            "Origin": "tauri://localhost",
            "Access-Control-Request-Method": "GET",
            "Access-Control-Request-Headers": "Authorization, X-Agentix-Token, Cache-Control",
        },
    )
    assert res.status_code in (200, 204)
    assert res.headers.get("access-control-allow-origin") == "tauri://localhost"
    assert "strict-transport-security" not in res.headers

