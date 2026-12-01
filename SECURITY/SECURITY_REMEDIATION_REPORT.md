# Agentix Security Remediation Report

**Audit & Remediation Date:** 2026-12-01  
**Branch:** `release/agentix-production-stabilization`  
**Status:** Pre-Push Security Controls Implemented & Verified

---

## 1. Secret Exposure Assessment & Remediation
1. **Exposed Local Configuration Key:**
   - **Finding:** `backend/data/ai_runtime_config.json` contained a 164-character plaintext `openai_api_key` on local disk (`AGX-AUD-008`).
   - **Action:** Migrated the key into the OS Keychain via `SecureCredentialStore.migrate_plaintext_file`, stripping `openai_api_key` from `ai_runtime_config.json` (verified only non-secret keys remain: `['ai_provider', 'active_model', 'inference_mode', 'allow_cloud_fallback', 'ollama_base_url', 'gemini_model', 'ollama_model']`).
   - **Verification:** `backend/core/services/llm_service.py` now writes API keys exclusively to `credential_store` (`macOS Keychain` / `Windows Credential Locker` or HKDF+AES-256-GCM fallback vault with `0600` permissions) and strips secret fields from disk, logs, HTTP responses (masked as `sk-...1234`), and ZIP backups (`test_phase8_backup_restore.py` **PASS**).
2. **Tracked `.env` & Repository Secret Scan:**
   - Checked `git ls-files`: only `.env.example`, `.env.production.example`, and `backend/.env.example` are tracked. Zero `.env`, `.env.local`, `.db`, `logs/`, or `.dmg`/`.msi` binaries are tracked (`.gitignore` updated).
   - Ran `rg` scan across source tree (`sk-...`, `AIza...`, `AKIA...`, `ghp_...`): zero real credentials found (only intentional AWS sample string `AKIAIOSFODNN7EXAMPLE` in `test_enterprise_layers.py` PII redaction test).
   - Note on `backend/.env`: untracked local environment file contains a local `GEMINI_API_KEY`; protected by `.gitignore` and must never be staged or pushed.

---

## 2. Authentication, Authorization & Session Security
- **Desktop Anonymous Bypass Eliminated:** `core/auth/__init__.py` blocks the dev fallback (`admin@agentix.com`) whenever `AGENTIX_DESKTOP_MODE=true` or `ENVIRONMENT != "development"` (`test_auth_environment_gating.py`, `verify_dmg.py` `401` check **PASS**).
- **Per-Install JWT Secret:** `desktop_entry.py` & `lib.rs` generate a cryptographically random 64-char secret stored in `<AppData>/config/.jwt_secret` (`0600` permissions on POSIX) instead of a static hardcoded secret.
- **RBAC Enforcement:** Fixed `core/auth/rbac.py::require_permission` (previously a broken stub returning `None`). Backup, restore, and integrity routes enforce `get_current_admin` (`403` for `viewer`, verified in `test_phase8_backup_restore.py`).
- **MCP Privilege Escalation Closed:** `/api/v1/platform/mcp/execute` derives permissions exclusively from DB `current_user.role`, ignoring client-supplied `user_permissions` (`test_security_remediation.py`).
- **Google OAuth Hardening:** `/api/v1/auth/google/verify` rejects unsigned external `req.claims` without a verified Google `id_token` or signed internal server HMAC (`test_brutal_qa_negative_paths.py` **PASS**).
- **Password Hashing & Registration:** Native `bcrypt` password hashing; registration enforces role=`"user"`, rejecting empty/invalid emails and weak passwords (`400`/`422`).

---

## 3. Sidecar IPC, Filesystem, Network & Input Controls
- **Loopback + Per-Launch Token:** Sidecar binds strictly to `127.0.0.1:<ephemeral_port>` with `DesktopTokenASIMiddleware` enforcing `X-Agentix-Token` on both HTTP and WebSocket scopes (`403` without token, CORS headers preserved on `403`).
- **Upload & Path Traversal Protection:**
  - Image uploads validate extension (`.png`, `.jpg`, `.jpeg`, `.webp`), magic byte signatures, 15 MB cap, and Pillow decode (`test_phase5_multimodal_chat.py` **PASS**).
  - Dataset `/upload/init` rejects zero-byte (`<= 0`) files and enforces real assembled byte size limits; Document `/documents/upload` rejects `.exe` / unsupported types cleanly (`test_brutal_qa_negative_paths.py` **PASS**).
  - Backup restore (`_safe_extract_zip`) rejects Zip Slip (`..`, absolute/drive paths), POSIX symlinks, >2 GiB decompression bombs, and corrupted SQLite databases BEFORE touching live data (`test_phase8_backup_restore.py` **PASS**).
- **SSRF & PII Controls:** `_validate_local_endpoint` restricts Ollama/LM Studio URLs to loopback; `_validate_external_endpoint` blocks loopback/link-local/metadata IPs on custom endpoints. Chat stores PII-redacted `guardrail_engine.redact(query)` (`test_security_remediation.py` **PASS**).
- **CSP & Tauri Permissions:** `tauri.conf.json` configures explicit CSP blocking remote script execution; `capabilities/default.json` limits permissions to local shell sidecar + file dialog/app window.

---

## 4. Dependency & Audit Summary
- **Backend (`backend/.venv/bin/pip check`):** `No broken requirements found.` (**PASS**).
- **Frontend (`npm audit --omit=dev`):** **BLOCKED** by local TLS inspection proxy (`UNABLE_TO_VERIFY_LEAF_SIGNATURE` contacting `registry.npmjs.org` advisory API). Recommend running `npm audit` on clean CI runner.
