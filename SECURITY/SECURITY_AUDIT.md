# Agentix Desktop & Platform Security Audit Report

**Audit Date:** 2026-11-30  
**Target Branch:** `feature/native-desktop`  
**Scope:** Native Tauri 2 desktop shell (`desktop/`), FastAPI local sidecar & web API (`backend/`), Next.js 15 frontend (`frontend/`), credential storage, document ingestion/OCR, backup & restore, and IPC boundaries.

---

## 1. Credential & Secret Management

| Control | Implementation | Status |
|---|---|---|
| OS Keychain / Credential Manager storage | `backend/core/security/credentials.py` uses `keyring` (`macOS Keychain` / `Windows Credential Locker`) under service `com.agentix.desktop` | **Verified** |
| Fallback vault when OS keyring unavailable (Linux CI / headless) | HKDF-SHA256 derived machine key + AES-256-GCM (`cryptography.hazmat.primitives.ciphers.aead.AESGCM`) with `0600` POSIX permissions | **Verified** |
| Zero plaintext API keys in JSON/DB | `backend/core/services/llm_service.py` auto-migrates legacy plaintext `*_api_key` fields out of `ai_runtime_config.json` into OS Keychain and persists non-secret preferences only | **Verified** |
| API key redaction in HTTP responses & logs | `/api/v1/platform/ai/status` and `/api/v1/platform/ai/keys` return booleans (`has_key`) and masked prefixes/last-4 (`sk-...1234`) only | **Verified** |
| Backup secret isolation | `backend/core/system/backup.py` excludes Keychain entries and recursively strips secret keys (`*_api_key`, `password`, `token`, `secret`) before ZIP creation | **Verified** |

---

## 2. Sidecar Process Isolation & Local IPC Security

| Control | Implementation | Status |
|---|---|---|
| Loopback-only binding | Sidecar binds strictly to `127.0.0.1:<ephemeral_port>` (`--host 127.0.0.1 --port 0`) — never `0.0.0.0` | **Verified** |
| Per-launch shared secret (`X-Agentix-Token`) | Tauri generates a 256-bit CSPRNG token passed to the backend via `AGENTIX_SIDECAR_TOKEN` and exposed exclusively to the Tauri webview via `get_backend_connection` command | **Verified** |
| Single-instance & orphan cleanup | Tauri `RunEvent::Exit` / `ExitRequested` + `lib.rs` shutdown hooks cleanly terminate the supervised Python sidecar so zero background Python daemons remain after quit | **Verified on macOS** |
| Production authentication enforcement | `backend/core/auth/__init__.py` refuses unauthenticated `admin@agentix.com` fallback whenever `AGENTIX_DESKTOP_MODE=true` or `ENVIRONMENT=production` | **Verified** |
| Desktop admin & RBAC separation | First-run onboarding (`/api/v1/auth/desktop/onboarding`) provisions the local workspace administrator; standard web accounts retain least-privilege RBAC and system backup/restore routes require `get_current_admin` | **Verified** |

---

## 3. Input Validation, File Ingestion & Network Guards

| Control | Implementation | Status |
|---|---|---|
| Image upload validation | `backend/core/services/attachments.py` enforces allowed extensions (`.png`, `.jpg`, `.jpeg`, `.webp`), magic byte signature inspection, 15 MB size limit, and Pillow image verification | **Verified** |
| Path traversal & Zip Slip prevention | `core/paths.py::is_safe_subpath` validates resolved canonical paths across dataset downloads, AutoML `.joblib` loading, attachment reads, and `_safe_extract_zip` (rejecting `..`, absolute paths, Windows drive prefixes, POSIX symlinks, and >2 GiB decompression bombs) | **Verified** |
| SQLite pre-restore integrity verification | `restore_backup` verifies `SQLite format 3` header and `PRAGMA integrity_check == ok` on a staging directory BEFORE disposing connections or replacing the live database | **Verified** |
| SSRF guards on model endpoints | `llm_service.py` enforces `_validate_local_endpoint` (loopback-only for local Ollama/LM Studio URLs) and `_validate_external_endpoint` (blocks metadata/link-local/loopback targets on `openai_compatible_base_url`) | **Verified** |
| Prompt / telemetry PII redaction | `/chat` and `/chat/stream` store `guardrail_engine.redact(query)` in telemetry and pass redacted payloads safely | **Verified** |
| Tauri CSP & Capabilities | `desktop/src-tauri/tauri.conf.json` configures explicit `csp` (no remote script execution) and `capabilities/default.json` scopes permissions strictly to local app window + core shell/dialog capabilities | **Verified** |

---

## 4. Platform Verification Matrix

| Platform / Check | Result |
|---|---|
| Keychain migration & `test_phase2_desktop_auth_keychain.py` + `test_phase4_keychain_ollama_streaming.py` | **PASSED** on macOS ARM64 |
| Image magic-byte & OCR fallback (`test_phase5_multimodal_chat.py`) | **PASSED** on macOS ARM64 |
| Document parsing & FTS5 (`test_phase6_document_pipeline.py`) | **PASSED** on macOS ARM64 |
| Backup secret exclusion, restore roundtrip, Zip-Slip & corrupt DB rejection (`test_phase8_backup_restore.py`) | **PASSED** (`2 passed` on macOS ARM64) |
| Windows x64 live host Credential Manager & `.msi` installer runtime | **UNVERIFIED on native Windows host** (CI/Windows validation required when targeting physical Windows hardware) |
