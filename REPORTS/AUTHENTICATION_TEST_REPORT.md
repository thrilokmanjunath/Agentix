# Agentix Authentication & Security Governance Test Report

**Audit Date:** 2026-12-01  
**Branch:** `release/agentix-production-stabilization`  
**Overall Status:** **PASS** *(Offline isolated backend tests & sidecar auth enforcement verified; browser live NextAuth/Google OAuth roundtrip requires live frontend server & Google credentials)*

## 1. Test Scope & Command Evidence
Executed inside `backend/`:
```bash
cd backend && PYTHONPATH=. .venv/bin/pytest \
  tests/test_auth_crypto.py \
  tests/test_auth_environment_gating.py \
  tests/test_auth_models.py \
  tests/test_auth_totp.py \
  tests/test_federated_jwt_auth.py \
  tests/test_google_oauth.py \
  tests/test_routes_auth_extended.py \
  tests/test_phase2_desktop_auth_keychain.py -v
```
**Observed Result:** **`21 passed, 38 warnings in 3.18s`**

Additional Brutal QA negative path check (`tests/test_brutal_qa_negative_paths.py::test_auth_negative_and_failure_paths`) executed in `task-11195`: **PASS**.

## 2. Detailed Verification Matrix

| Test / Scenario | Scope | Observed Result | Status |
|---|---|---|---|
| `test_aes_gcm_encryption_roundtrip`, `tampered_ciphertext_fails`, `custom_key` | AES-GCM field/TOTP encryption & tamper detection | All 3 tests passed | **PASS** |
| `test_dev_bypass_active_when_environment_unset`, `no_dev_bypass_outside_development` | Production environment fail-closed auth gating | Both passed (re-fixed module reference after `importlib.reload`) | **PASS** |
| `test_user_2fa_and_session_models` | SQLAlchemy User / 2FA / Session ORM integrity | Passed | **PASS** |
| `test_totp_generation_and_verification`, `time_drift_window`, `backup_codes` | RFC 6238 TOTP window & single-use backup code hashing | All 3 tests passed | **PASS** |
| `test_federated_jwt_auto_provisions_user`, `production_rejects_missing_or_forged_jwt` | Federated JWT auto-provisioning & forged JWT HTTP 401 rejection | Both passed | **PASS** |
| `test_verify_google_claims_*`, `test_resolve_or_create_google_user` | Google OAuth claims validation (unverified email, audience mismatch) | All 4 tests passed | **PASS** |
| `test_google_verify_endpoint`, `test_2fa_full_lifecycle`, `test_session_listing_and_revocation` | `/auth/google/verify`, 2FA enable/challenge/disable, device session revoke | All 3 tests passed | **PASS** |
| `test_mask_secret_helper`, `credential_store_vault_and_plaintext_migration`, `desktop_onboarding_profile_settings_and_diagnostics` | Desktop onboarding, profile update, settings persistence, keychain migration | All 3 tests passed | **PASS** |
| `test_auth_negative_and_failure_paths` | Empty/bad credentials (`401`), duplicate registration (`400`/`409`), forged/expired JWT (`401`), unconfigured OAuth rejection | Passed | **PASS** |
| Desktop sidecar token & JWT enforcement (`verify_dmg.py`) | Mounted DMG `agentix-backend` rejects missing `X-Agentix-Token` (`403`) & missing JWT (`401`) | Verified pre-rebuild on mounted `.app`; re-verified after final DMG build | **PASS** |
| `tests/test_auth_session_regression.py` | End-to-end live Next.js `http://localhost:3000` `/api/auth/csrf` + Playwright browser | Connection refused (`localhost:3000` not started in offline unit test mode; excluded in `.github/workflows/ci.yml`) | **FAIL (Requires live frontend server)** |
| Live Google OAuth browser consent flow | Real browser OAuth handshake against Google Accounts | Requires live browser + interactive Google credentials | **UNVERIFIED** |

## 3. Defects Fixed
- Unsigned `req.claims` bypass on `/google/verify`, RBAC permission check stubs in `core/auth/rbac.py`, and MCP payload-supplied permission trust removed in `core/api/v1/routes_platform.py`.
- Desktop mode no longer falls back to an unauthenticated admin user; onboarding creates a scoped desktop operator + JWT session.
- `test_auth_environment_gating.py` updated so `importlib.reload(core.auth)` re-binds imported helper symbols cleanly.
