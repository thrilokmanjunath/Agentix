# Agentix Initial Codebase Forensic Audit

**Audit Date:** 2026-11-29  
**Repository Baseline Commit:** `91f93bd2f9d9f137b290d2fe9fe23fd536237df4` (`v1.0.1`, plus uncommitted 4-line `pytest` install adjustment in `.github/workflows/ci.yml`)  
**Host Environment:** macOS 26.7.1 (`arm64`, Apple Silicon), Python 3.12.13, Node.js, Rust/Cargo + Tauri v2 (`@tauri-apps/cli ^2.0.0`, `PyInstaller 6.22.3`).  
**Baseline Test Results Before Fixes:**
- Backend `pytest`: **88 passed, 6 failed** (auth rate-limiter `429` exhaustion across `TestClient` session in 5 tests; broken direct dependency call `routes_jobs.get_job_status(test_run_id)` in `test_security_remediation.py:136`).
- Frontend `npx tsc --noEmit`: 0 errors.
- Frontend `npm run lint`: 0 errors, 10 warnings (unused imports/vars and hook dependencies).
- Rust `cargo check` (`desktop/src-tauri`): succeeded (`0.70s` cached dev profile).

Every finding below was observed directly in source files and runtime/tool outputs. All remediation items start with status `OPEN` and will transition through verified tests during Phases 1–10.

---

## 1. Desktop Runtime, Build & Next.js Integration

### AGX-AUD-001
- **Affected module:** Tauri Desktop UI Shell
- **Source file and location:** `desktop/src-tauri/tauri.conf.json:10`, `desktop/dist/index.html:1-1018`, `.github/workflows/build-desktop.yml:81-95`
- **Severity:** Critical
- **Root cause:** `tauri.conf.json` sets `"frontendDist": "../dist"`, bundling a standalone 1,018-line HTML mockup (`desktop/dist/index.html`) with simulated `setTimeout` pipeline output, hardcoded `"74 KB"` SQLite stats, and `alert()` upload stubs. Meanwhile `build-desktop.yml` builds `frontend/.next` and discards it. Furthermore `desktop/dist/index.html:853-880` calls `window.__TAURI__.core.invoke` without `"withGlobalTauri": true` in `tauri.conf.json`.
- **Reproduction procedure:** Build or inspect `desktop/src-tauri/tauri.conf.json` and `desktop/dist/index.html`; observe the bundled desktop shell does not render any Next.js routes or real Agentix application screens.
- **Required correction:** Configure `frontend/` with a dedicated desktop static-export build target (`AGENTIX_DESKTOP_BUILD=1` -> `output: 'export'` outputting directly into `desktop/dist`) so Tauri bundles the real Agentix Next.js/React application while keeping Vercel SSR/Node deployment intact.
- **Verification test:** Clean desktop build produces Next.js HTML/JS/CSS bundle in `desktop/dist/` and Tauri `Agentix.app` loads real Agentix routes (`/`, `/login`, `/dashboard`, `/agent-console`, `/data-dock`, `/insights`, `/intelligence-reports`, `/knowledge-graph`, `/history`, `/settings`).
- **Final status:** OPEN

### AGX-AUD-002
- **Affected module:** Frontend Server-Side Coupling vs. Node-Free Desktop Execution
- **Source file and location:** `frontend/src/app/layout.tsx:59-64`, `frontend/src/middleware.ts:6-74`, `frontend/src/app/actions/auth.ts:1-443`, `frontend/src/app/api/**` (14 route handlers), `frontend/prisma/schema.prisma:10-13`, `frontend/next.config.ts:20-42`
- **Severity:** Critical
- **Root cause:** `RootLayout` is an `async` Server Component calling `await auth()`, `middleware.ts` enforces NextAuth SSR gating, UI components call 9 `"use server"` actions in `actions/auth.ts`, `next.config.ts` declares `rewrites()`/`redirects()`, and profiles/settings/workspaces/dashboard/admin read Prisma PostgreSQL via `/api/*` routes instead of FastAPI/SQLite. These break `output: 'export'` and require a Node.js + Postgres runtime unless abstracted.
- **Reproduction procedure:** Add `output: 'export'` to `frontend/next.config.ts` and run `npm run build` -> fails on `/api/*`, Server Actions, `middleware.ts`, and SSR `auth()`.
- **Required correction:** Isolate desktop export configuration (`next.config.ts` / build script), move layout session hydration to client components (`AuthProvider` + dual-mode `authClient.ts` / `apiClient.ts`), mirror missing `/api/*` capabilities on FastAPI SQLite (`users/profile`, `users/settings`, `workspaces`, `dashboard`, `datasets`, `notifications`, `activity-logs`, `admin`), and retain NextAuth/Prisma for Vercel Web mode.
- **Verification test:** `AGENTIX_DESKTOP_BUILD=1 npm run build` exits 0 into `desktop/dist`, and standard `npm run build` (Web) continues to pass cleanly.
- **Final status:** OPEN

### AGX-AUD-003
- **Affected module:** Desktop Port & Sidecar Token Propagation
- **Source file and location:** `frontend/src/lib/desktop.ts:19-73`, `frontend/src/lib/backendClient.ts:91-124`, `frontend/src/store/platformStore.ts:6-18`, `frontend/src/app/admin/{brain-console,dashboard,monitoring}/page.tsx`
- **Severity:** Critical
- **Root cause:** (1) `getDesktopInfo()` is only invoked inside `DesktopSettingsView.tsx:37`, leaving `sessionStorage` empty (`agentix_desktop_port` / `agentix_desktop_token`) across normal pages; `getDesktopInfo()` also returns `port: 0` without retrying or waiting for `"backend-ready"`. (2) `backendAxios` in `platformStore.ts` never attaches `X-Agentix-Token`, causing `403` rejections from `desktop_entry.py` on uploads, jobs, profiling, AutoML, reports, and history. (3) `backendFetch()` drops `X-Agentix-Token` during its `401` retry branch (`lines 118-120`). (4) Admin pages call raw `fetch('/api/v1/platform/...')` without base URL or desktop token.
- **Reproduction procedure:** Launch Tauri UI pointing at `desktop_entry.py --token test --port 8999`, navigate to `/data-dock` or `/admin/dashboard` without visiting `/settings`; observe 403/404 network failures.
- **Required correction:** Boot-initialize Tauri runtime discovery (`ensureDesktopReady()` subscribing to `"backend-ready"` + polling `get_desktop_info`), unify all HTTP/Axios/SSE/fetch callers through one client layer injecting base URL + `X-Agentix-Token` + Bearer JWT (including retries), and add clean desktop-unavailable recovery UI.
- **Verification test:** Playwright/desktop integration test confirms all API calls carry `X-Agentix-Token` and connect to `127.0.0.1:<port>`.
- **Final status:** OPEN

### AGX-AUD-004
- **Affected module:** PyInstaller Temp-Dir Data Loss (`_MEIPASS` vs `AGENTIX_DATA_DIR`)
- **Source file and location:** `backend/desktop_entry.py:80`, `backend/core/api/v1/routes_data.py:25`, `backend/core/api/v1/routes_platform.py:1535`, `backend/core/services/llm_service.py:15-19`
- **Severity:** Critical
- **Root cause:** `desktop_entry.py` sets `os.environ["AGENTIX_DATA_DIR"]`, yet `routes_data.py`, `routes_platform.py`, and `llm_service.py` resolve storage paths using `os.path.dirname(os.path.abspath(__file__))`, which inside a PyInstaller one-file binary points to ephemeral `sys._MEIPASS` (`_MEIxxxxxx`). Uploaded files, Parquet datasets, and settings vanish when the sidecar exits.
- **Reproduction procedure:** Build `agentix-backend` with PyInstaller, upload a dataset or update settings, quit and restart -> `temp` files and config are lost in temp dir.
- **Required correction:** Introduce central `core/paths.py` helper resolving persistent OS app data directory (`AGENTIX_DATA_DIR` / `~/Library/Application Support/Agentix` / `%APPDATA%\Agentix`) for uploads, extracted documents, vector/FTS index, models, logs, backups, and config across all backend modules.
- **Verification test:** PyInstaller-packaged binary test persists uploaded datasets, SQLite records, and reports across complete process termination and relaunch.
- **Final status:** OPEN

### AGX-AUD-005
- **Affected module:** PyInstaller Hidden Imports & Native Dependencies
- **Source file and location:** `packaging/pyinstaller/backend.spec:11-98`
- **Severity:** High
- **Root cause:** `backend.spec` omits newer modules (`core.auth.crypto`, `core.auth.totp`, `core.auth.google_oauth`, `cryptography`, `qrcode`, `core.services.connector_service`, `core.services.llm_service`, `catboost`, `shap`, `keyring`, `paddleocr`, `paddle`, `fitz`, `docx`, `reportlab`) and bundles zero data files. Also `packaging/pyinstaller/build_backend.sh` builds only the host arch; macOS CI builds successfully via matrix runners, but PaddleOCR/SHAP/Keyring packaging needs verification.
- **Reproduction procedure:** Run `pyinstaller packaging/pyinstaller/backend.spec` and test `/api/v1/auth/2fa/setup` -> `ModuleNotFoundError` when `qrcode` or `cryptography` is absent.
- **Required correction:** Update `backend.spec` with explicit hiddenimports, dynamic library collection, safe data exclusions, and add startup smoke verification of critical imports inside the built binary.
- **Verification test:** Execute built `agentix-backend` binary directly and hit health, auth/2FA, AutoML, SHAP, keyring, and document ingestion routes.
- **Final status:** OPEN

### AGX-AUD-006
- **Affected module:** Tauri Sidecar Process Supervision & Clean Shutdown
- **Source file and location:** `desktop/src-tauri/src/lib.rs:125-225`
- **Severity:** High
- **Root cause:** `lib.rs:140` discards the `CommandChild` handle (`Ok((mut rx, _child))`), has no crash auto-restart supervisor or stderr ring buffer, relies on blocking `std::process::Command::new("curl")` during `CloseRequested` (fails if `curl` is missing on Windows or hangs closing the window, and misses macOS Cmd+Q `RunEvent::Exit`), and omits explicit `--data-dir`. Also `backend_entry` token middleware (`desktop_entry.py:108-127`) wraps `CORSMiddleware` from outside (missing CORS headers on 403) and ignores WebSocket upgrades.
- **Reproduction procedure:** Launch Tauri app and quit via menu `Cmd+Q` or kill `agentix-backend` mid-session -> backend either stays orphaned or app has no automatic recovery supervisor.
- **Required correction:** Store `CommandChild` and PID in `AppState`, handle graceful HTTP shutdown (`reqwest` non-blocking async/timeout) + child wait + forced process-tree termination on `CloseRequested` and `RunEvent::Exit`, add supervised crash detection/auto-restart (bounded backoff) + IPC restart command, and convert `verify_desktop_token` to pure ASGI middleware inside CORS ordering + WebSocket token check.
- **Verification test:** Launch desktop sidecar via Tauri lifecycle harness, verify clean exit with 0 lingering `agentix-backend` PIDs, and kill sidecar mid-run to verify automatic restart & `"backend-ready"` re-emission.
- **Final status:** OPEN

### AGX-AUD-007
- **Affected module:** Desktop Config, Bundler Metadata & Dev/SSR Port Alignment
- **Source file and location:** `desktop/src-tauri/tauri.conf.json:1-54`, `desktop/src-tauri/capabilities/default.json:1-14`, `frontend/src/lib/backendServer.ts:14`
- **Severity:** Medium
- **Root cause:** `backendServer.ts` defaults dev SSR backend to `8000` while `backendClient.ts` and `next.config.ts` default to `8001`. `tauri.conf.json` leaves `beforeBuildCommand` blank and `csp: null`. Capabilities (`fs:default`, `shell:allow-execute`) are broader than needed without explicit least-privilege audit.
- **Reproduction procedure:** Start local Next.js on `3000` + FastAPI on `8001` without `BACKEND_URL` env -> SSR `/api/dashboard` fails connection refused against `8000`.
- **Required correction:** Align default dev port (`8001`), set desktop CSP/capabilities with least privilege, configure reproducible desktop build script wiring Next.js export into `desktop/dist` and PyInstaller sidecar into `desktop/src-tauri/bin/`.
- **Verification test:** `npm run dev` SSR + client agree on `8001`; Tauri capability check and CSP allow localhost IPC + local media/data blobs safely.
- **Final status:** OPEN

---

## 2. Security, Credentials, Keychain & Auth

### AGX-AUD-008
- **Affected module:** Plaintext Cloud API Key Storage & Missing OS Keychain / Credential Manager
- **Source file and location:** `backend/core/services/llm_service.py:15-19, 81-135`, `frontend/src/app/api/users/settings/route.ts:70-91`, `backend/core/models/models.py:59`
- **Severity:** Critical
- **Root cause:** Cloud API keys (`openai_api_key`, `gemini_api_key`, `anthropic_api_key`) are saved unencrypted in `backend/data/ai_runtime_config.json` (verified live on disk containing a 164-character `openai_api_key` in plaintext) and duplicated in plaintext inside PostgreSQL `User.preferences.settings.apiKey`. No OS Keychain (macOS) or Credential Manager (Windows) integration exists.
- **Reproduction procedure:** Save an API key in `/settings` -> inspect `backend/data/ai_runtime_config.json` -> key appears in clear text.
- **Required correction:** Remove all plaintext API keys from JSON config, SQLite, and Postgres; implement a cross-platform `SecureCredentialStore` using OS native credential backend (`keyring` Security.framework Keychain on macOS, Windows Credential Locker on Windows, SecretService / encrypted AES-256-GCM fallback strictly when headless Linux CI lacks a keyring daemon, never logging or returning secrets in API JSON).
- **Verification test:** Store/read/update/delete provider API key via credential API; verify secrets are absent from `ai_runtime_config.json`, `agentix.db`, logs, and HTTP responses, and mask cleanly in UI.
- **Final status:** OPEN

### AGX-AUD-009
- **Affected module:** Missing RBAC & Multi-Tenant Scoping on Global AI Config
- **Source file and location:** `backend/core/api/v1/routes_platform.py:1237-1245`, `backend/core/services/llm_service.py`
- **Severity:** High
- **Root cause:** `POST /api/v1/platform/ai/config` requires only `set_user_context` (no admin/permission check in multi-user cloud deployments), mutating a process-wide global config singleton rather than scoped preferences cleanly separated from admin/desktop policy.
- **Reproduction procedure:** Authenticated non-admin user POSTs `{ "ai_provider": "openai", "openai_api_key": "..." }` -> overwrites global backend provider settings.
- **Required correction:** Separate local desktop operator config from multi-tenant web mode (require admin/owner scope on mutating server AI config in web mode; fix `require_permission` in `rbac.py`), and keep local desktop operator authorized seamlessly.
- **Verification test:** Web-mode integration test verifies standard `viewer` receives 403 when trying to alter shared server AI config while desktop local operator succeeds.
- **Final status:** OPEN

### AGX-AUD-010
- **Affected module:** Broken `require_permission` RBAC Dependency Factory
- **Source file and location:** `backend/core/auth/rbac.py:65-80`
- **Severity:** Critical
- **Root cause:** `require_permission()` defines two nested stub functions (`dependency` and unused `permission_checker` with `pass`) and returns `dependency`, which unconditionally returns `None` without validating `current_user.role`.
- **Reproduction procedure:** Attach `Depends(require_permission(Permission.SYSTEM_ADMIN))` to a route and call as `viewer` -> returns HTTP 200 instead of 403.
- **Required correction:** Implement `require_permission` properly using `Depends(get_current_user)` and raising HTTP `403` when `not has_permission(current_user.role, permission)`.
- **Verification test:** Unit/integration test asserts `403` for unauthorized role and `200` for authorized role.
- **Final status:** OPEN

### AGX-AUD-011
- **Affected module:** MCP Execution Client-Supplied Permission Trust Bypass
- **Source file and location:** `backend/core/api/v1/routes_platform.py:1080-1096`
- **Severity:** High
- **Root cause:** `mcp_execute_endpoint` reads `perms = req.user_permissions or ["DATASET_READ", "MODEL_EVALUATE"]` directly from the request JSON body instead of deriving permissions from `current_user.role` via `get_user_permissions()`.
- **Reproduction procedure:** Caller passes `user_permissions: ["SYSTEM_ADMIN", "MODEL_TRAIN"]` in POST `/api/v1/platform/mcp/execute` and executes destructive tools.
- **Required correction:** Resolve permissions exclusively from the verified `current_user` dependency on the backend and wire MCP tools to real dataset/model operations rather than mock dicts (`core/mcp/registry.py:88-168`).
- **Verification test:** Security test verifies client-supplied `user_permissions` cannot escalate privileges and rejected roles get 403.
- **Final status:** OPEN

### AGX-AUD-012
- **Affected module:** Google OAuth Verify Unsigned `claims` Acceptance
- **Source file and location:** `backend/core/api/v1/routes_auth.py:211-220`, `backend/core/auth/google_oauth.py`
- **Severity:** Critical
- **Root cause:** `/api/v1/auth/google/verify` accepts arbitrary `req.claims` dictionary directly from clients (intended for NextAuth callbacks) without an internal shared server-to-server signature/HMAC or verified `id_token` check, allowing any external caller to impersonate any email via `{ "claims": { "email": "admin@agentix.com", "email_verified": true, "sub": "..." } }`.
- **Reproduction procedure:** POST JSON `{"claims": {"iss": "https://accounts.google.com", "email": "admin@agentix.com", "email_verified": true, "sub": "x"}}` to `/api/v1/auth/google/verify` without an `id_token`.
- **Required correction:** Require verified `id_token`/`credential` cryptographic verification OR an internal HMAC header (`X-Agentix-Internal-Auth` signed with server secret / NextAuth bridge) for `req.claims` in production while keeping deterministic test helpers isolated to tests.
- **Verification test:** Test asserts unsigned external `req.claims` without valid internal signature is rejected with `401`/`403`, while verified Google ID tokens and signed server callbacks succeed.
- **Final status:** OPEN

### AGX-AUD-013
- **Affected module:** False Positive API Key Validation & Test Inference Mismatch
- **Source file and location:** `backend/core/hardware/models.py:210-334`, `backend/core/services/llm_service.py:484-522`, `backend/core/api/v1/routes_platform.py:1256-1268`, `backend/core/config.py:34`
- **Severity:** High
- **Root cause:** (1) `discover_cloud_models` silently catches 401/403 HTTP failures (`line 323-324`) and returns `"configured": True` with `CLOUD_DEFAULT_CATALOG`, causing invalid API keys (`"sk-bad"`) to display green `connected/configured` status in Settings. (2) `CLOUD_DEFAULT_CATALOG["gemini"]` lists nonexistent IDs (`gemini-3.5-flash`, `gemini-3.8-flash`). (3) `/ai/test-inference` ignores `req.api_key` and `req.base_url`.
- **Reproduction procedure:** Enter `"sk-invalid-123"` in OpenAI field and click Probe -> UI shows green status.
- **Required correction:** Propagate structured authentication/network errors (`401` invalid key, `429` rate limit, `5xx`/timeout unreachable) from provider validation & model discovery; update curated fallback catalogs to verified valid API model IDs (marked clearly as offline catalog vs live verified); pass `req.api_key` / `req.base_url` through `/ai/test-inference`.
- **Verification test:** Mocked HTTP 401/403/429/timeout tests verify honest error states and non-cached failures.
- **Final status:** OPEN

### AGX-AUD-014
- **Affected module:** SSRF Gap on Persisted Custom Provider Base URLs & Secret Sanitization
- **Source file and location:** `backend/core/api/v1/routes_platform.py:1237-1245`, `backend/core/hardware/models.py:77,193`, `backend/core/services/llm_service.py:245-248, 290-355`
- **Severity:** Medium
- **Root cause:** `/ai/config` persists `ollama_base_url` / `lm_studio_base_url` without `_validate_local_endpoint()`, and `ModelRegistry.get_ollama_models()`/`get_lm_studio_models()` fetch from those URLs without SSRF checks. `_sanitize_error_text()` is omitted from OpenAI/Anthropic error paths.
- **Reproduction procedure:** POST an AWS metadata IP to `/ai/config`, then call `GET /ai/status`.
- **Required correction:** Enforce `_validate_local_endpoint` on save AND read for all configurable local/custom base URLs (allowing explicitly configured https custom endpoints cleanly), and sanitize secrets across all provider error paths.
- **Verification test:** Unit tests confirm metadata IPs (`169.254.169.254`) are blocked on config save and connection probes, and keys are never leaked in error text.
- **Final status:** OPEN

### AGX-AUD-015
- **Affected module:** Desktop Auth Flow, Session Lifecycle & Onboarding
- **Source file and location:** `backend/desktop_entry.py`, `backend/core/auth/__init__.py:17-85`, `frontend/src/app/login/page.tsx`, `frontend/src/app/(app)/layout.tsx`
- **Severity:** High
- **Root cause:** `desktop_entry.py` leaves `ENVIRONMENT="development"`, causing unauthenticated calls to silently impersonate `admin@agentix.com` (`__init__.py:68-84`), while desktop lacks a real offline first-launch onboarding flow, local operator session initialization, session refresh/expiration handling, and `/api/auth/token` replacement when running Node-free.
- **Reproduction procedure:** Start sidecar via `desktop_entry.py` with valid `X-Agentix-Token` and no Bearer JWT -> resolves silently to hardcoded dev admin user instead of explicit local workspace auth.
- **Required correction:** Implement explicit desktop local authentication & onboarding flow: secure random per-install `JWT_SECRET_KEY` persisted safely (never default static dev key in desktop binary), first-launch onboarding wizard + local operator account/auto-session option with real password hashing, session expiry/refresh, logout revocation, and clean offline sign-in without Postgres/NextAuth.
- **Verification test:** E2E tests verify registration, login, logout, session revocation, offline desktop access, and token expiration without Node.js.
- **Final status:** OPEN

---

## 3. Local AI, Ollama, Provider Registry & Streaming

### AGX-AUD-016
- **Affected module:** Ollama Streaming, Model Capability Inspection (`/api/show`), Pull & Delete
- **Source file and location:** `backend/core/services/llm_service.py:201-243`, `backend/core/hardware/models.py:71-185`, `backend/core/api/v1/routes_platform.py:1147-1268`
- **Severity:** High
- **Root cause:** `llm_service.py` hardcodes `"stream": False`, `models.py` never inspects `/api/show` (vision/capabilities/context length/template) or `/api/ps` (loaded VRAM models), and no endpoints or UI controls exist for pulling or deleting Ollama models (with disk-space check and progress reporting).
- **Reproduction procedure:** Query `/api/v1/platform/ai/models` -> no `capabilities` (`vision`, `text`, `context_length`) returned; no pull/delete route exists.
- **Required correction:** Add unified streaming generators (`stream_generate`) across Ollama, OpenAI-compatible, OpenAI, Anthropic, and Gemini; query Ollama `/api/show` and `/api/ps` cleanly with caching; implement model pull (streaming progress + pre-pull free disk check + cancel) and delete endpoints; return structured capability metadata per model.
- **Verification test:** Unit + mocked Ollama HTTP stream/show/pull/delete tests, plus live local verification against locally installed Ollama daemon (`qwen2.5:3b` / `researcher-m4`).
- **Final status:** OPEN

### AGX-AUD-017
- **Affected module:** Apple Silicon & Cross-Platform Hardware Acceleration Detection
- **Source file and location:** `backend/core/hardware/detector.py:9-95`
- **Severity:** Medium
- **Root cause:** `HardwareDetector.scan()` only invokes `nvidia-smi`; on Apple Silicon macOS (`arm64`), GPU acceleration (Metal / MPS / Unified Memory) always reports `available: False`.
- **Reproduction procedure:** Run `GET /api/v1/platform/system-health` on M-series Mac -> `"gpu": {"available": false}`.
- **Required correction:** Detect Apple Silicon Unified Memory + Metal/MPS capability on `darwin/arm64`, NVIDIA CUDA (`nvidia-smi`), and DirectML/CPU fallback on Windows, informing Ollama & PaddleOCR execution paths safely without crashing if unavailable.
- **Verification test:** Verify `HardwareDetector.scan()` returns Apple Silicon Metal capability + accurate unified RAM/disk on macOS host and deterministic Windows CPU/GPU unit test coverage.
- **Final status:** OPEN

### AGX-AUD-018
- **Affected module:** OpenAI-Compatible Local & Custom Provider Endpoints
- **Source file and location:** `backend/core/services/llm_service.py:220-243, 466-483`, `backend/core/hardware/models.py:188-207`, `frontend/src/app/(app)/settings/page.tsx:261`
- **Severity:** Medium
- **Root cause:** LM Studio / custom OpenAI-compatible endpoints lack optional bearer key support, hardcode port `1234` in error messages even for custom URLs, lack streaming, and `settings/page.tsx:261` classifies `local_connector` as cloud (`isCloud = true`), forcing `allow_cloud_fallback: true`.
- **Reproduction procedure:** Configure a custom OpenAI-compatible URL with an optional key or select `local_connector` in Settings -> `local_connector` enables cloud fallback flag.
- **Required correction:** Support general `openai_compatible` local/custom endpoints cleanly with custom base URL + optional Keychain API key, accurate error messages, local-only enforcement mode, and fix `local_connector` classification.
- **Verification test:** Unit tests verify local-only lock blocks all external cloud calls and supports custom OpenAI-compatible mock servers with streaming.
- **Final status:** OPEN

### AGX-AUD-019
- **Affected module:** Broken WebSocket Local Connector Bridge
- **Source file and location:** `backend/core/api/v1/routes_platform.py:1324-1376`, `connector/agentix_connector.py:380-422`
- **Severity:** High
- **Root cause:** `routes_platform.py` calls `asyncio.wait_for` and `time.time()` at lines 1346–1366 without importing `asyncio` or `time` at module scope (`NameError` crash on WS connect), checks `msg_type == "inference_response"` while `agentix_connector.py` sends `"task_result"`, and reads `msg.get("meta")` instead of heartbeat keys.
- **Reproduction procedure:** Connect a WebSocket client to `/api/v1/platform/connector/ws` -> immediate `NameError` in server logs.
- **Required correction:** Import `asyncio` and `time`, align WebSocket message schemas between `routes_platform.py` and `connector/agentix_connector.py` (accepting `"task_result"` & heartbeat fields), and validate `X-Agentix-Token` on WebSocket handshake in desktop mode.
- **Verification test:** WebSocket connector integration test verifies pairing heartbeat and roundtrip inference task completion.
- **Final status:** OPEN

---

## 4. AI Chat & Multimodal Vision Experience

### AGX-AUD-020
- **Affected module:** Broken Image & File Attachments in AI Assistant
- **Source file and location:** `frontend/src/app/(app)/agent-console/page.tsx:119, 443, 472, 482, 1185`, `backend/core/schemas/api_schemas.py:18-25`
- **Severity:** Critical
- **Root cause:** File input restricts `accept=".csv,.tsv,.json,.parquet,.txt"` (blocking PNG/JPEG/WebP), has no drag-and-drop or clipboard paste support, renders no image thumbnails/progress, prepends `[Attached: filename]` locally, and discards `attachedFile` completely before calling `POST /api/v1/platform/chat` (`ChatRequest` accepts no attachments).
- **Reproduction procedure:** Try attaching or pasting a PNG screenshot in `/agent-console` -> image files cannot be chosen, and any selected text file is never transmitted to the backend.
- **Required correction:** Implement real image/document attachment upload API with magic-byte validation (`PNG`, `JPEG`, `WebP` + safe size limits), native Tauri file dialog + browser file picker + drag-drop + `Ctrl+V` clipboard paste + multi-image thumbnails/removal/progress, safe storage under `<AGENTIX_DATA_DIR>/attachments`, and persisted message attachment metadata.
- **Verification test:** Integration test uploads valid/invalid PNG/JPG/WebP/spoofed-EXE payloads, associates attachments with conversation messages, and reloads conversation to verify persistence.
- **Final status:** OPEN

### AGX-AUD-021
- **Affected module:** Missing Vision Model Capability Detection, Provider Image Formatting & OCR Fallback
- **Source file and location:** `backend/core/services/llm_service.py:201-354`, `backend/core/api/v1/routes_platform.py:708-905`
- **Severity:** Critical
- **Root cause:** Backend never determines whether a model supports vision vs text-only, constructs only plain-text prompts across Ollama/OpenAI/Anthropic/Gemini, and provides no PaddleOCR text-extraction fallback when an image is submitted to a text-only local/cloud model.
- **Reproduction procedure:** Send an image + question to a model in `/agent-console` -> image bytes are never converted into multimodal payloads (`images` base64 for Ollama, `image_url` for OpenAI, base64 `image` blocks for Anthropic, `inlineData` for Gemini) or routed to OCR.
- **Required correction:** Implement model capability detector distinguishing vision vs text-only models (Ollama `/api/show` + known vision model registry for OpenAI/Anthropic/Gemini + custom override flag); wire native multimodal payloads for vision models; automatically offer/execute PaddleOCR extraction with source preview & local-only respect for text-only models.
- **Verification test:** Unit tests verify provider-specific payload formatting for all 4 providers, vision vs text-only gating, OCR fallback extraction end-to-end, and local-only lock preventing cloud image transmission.
- **Final status:** OPEN

### AGX-AUD-022
- **Affected module:** Missing Streaming, Stop Generation, Multi-Turn Context & Broken Controls in AI Chat
- **Source file and location:** `frontend/src/app/(app)/agent-console/page.tsx:112-119, 491-502, 533-543, 612, 1097-1114, 1199`, `backend/core/api/v1/routes_platform.py:708-905`, `backend/core/models/models.py:131-144`
- **Severity:** High
- **Root cause:** (1) `POST /chat` is non-streaming and ignores `ChatMessage` history (single-turn amnesia). (2) `routes_platform.py:798,881` stores unredacted PII in DB instead of guardrail-sanitized text; `latency_ms` & `tokens` stay `None`; IDOR conversation IDs silently create new chats instead of raising 403. (3) Frontend estimates fake token counts (`length / 4`), falsely labels fast errors `"Exact Match"` (`latency < 35`), maps non-2xx error fallbacks to `"Analysis complete."`, appends duplicate turns on Regenerate, searches only titles (not message text), and has non-persisted thumbs-up / placeholder Deep Reasoning buttons + unattached `⌘N` shortcut.
- **Reproduction procedure:** Ask a follow-up referencing your previous message, or click Stop/Regenerate/Search message content -> context is forgotten, Regenerate duplicates turns, errors can show "Analysis complete".
- **Required correction:** Add SSE `/api/v1/platform/chat/stream` with `AbortController` / Stop cancellation, load persisted multi-turn conversation history + retrieved document chunks + attachments cleanly, populate real latency/tokens/guardrail metadata, store redacted user prompt safely, fix Regenerate-in-place, search message content server+client side, add syntax highlighting (`rehype`/prism or crisp language-header highlighter), and replace placeholder buttons with genuine working actions.
- **Verification test:** Streaming + Stop + Regenerate + Multi-turn + Error-recovery Playwright and pytest integration tests pass.
- **Final status:** OPEN

---

## 5. Document Intelligence & PaddleOCR Pipeline

### AGX-AUD-023
- **Affected module:** Missing PaddleOCR Installation, Engine & Model Management
- **Source file and location:** `backend/requirements.txt:1-36`, codebase-wide (no `paddleocr` or OCR pipeline exists)
- **Severity:** Critical
- **Root cause:** Neither `paddleocr`, `paddlepaddle`, PDF rendering (`pymupdf`), `python-docx`, nor a structured document ingestion/normalization/chunking/retrieval/reporting pipeline exists anywhere in `backend/` or `frontend/`.
- **Reproduction procedure:** Inspect `backend/requirements.txt` and `backend/core/` -> zero OCR or non-tabular document ingestion support (`.pdf`, `.png`, `.jpg`, `.webp`, `.docx`, `.pptx` uploads are rejected at `routes_data.py:28`).
- **Required correction:** Install and verify compatible `paddlepaddle` + `paddleocr` stack (`3.x` / `PP-OCR` + `PP-StructureV3` where compatible), `pymupdf`, `python-docx`, `python-pptx`, storing downloaded OCR weights in `<AGENTIX_DATA_DIR>/models/paddleocr` with lazy on-demand initialization, status/health API, and memory/disk checks.
- **Verification test:** Execute real PaddleOCR inference on scanned/synthetic text + table image and PDF fixtures on macOS ARM64; validate structured JSON + Markdown extraction and clean handling when models/weights are missing.
- **Final status:** OPEN

### AGX-AUD-024
- **Affected module:** 8-Stage Document Intelligence Ingestion, Normalization, Chunking & Retrieval Pipeline
- **Source file and location:** `backend/core/rag/store.py:21-161`, `backend/core/rag/retriever.py:12-115`
- **Severity:** Critical
- **Root cause:** `rag_retriever` is only called to ingest broken mismatched keys on `/chat` and `retrieve()` is never called in `routes_platform.py`. `TenantVectorStore` uses ephemeral SHA-256 random-projection hashing (`store.py:21-40`), lost on restart, with zero document/page/table/bounding-box chunk metadata, zero BM25/FTS or real vector embedding retrieval, and zero Document Intelligence UI.
- **Reproduction procedure:** Search `retrieve(` in `routes_platform.py` -> zero matches; restart backend -> `tenant_vector_store._stores` is empty.
- **Required correction:** Implement persistent SQLite-backed Document Intelligence pipeline (Stages 1–8): (1) validated upload + SHA-256 checksum; (2) file & PDF digital-vs-scanned classification; (3) extraction (`PyMuPDF` native text + `PaddleOCR`/`PP-StructureV3` for scanned/images/complex layout/tables, `python-docx`, `python-pptx`, tabular CSV/XLSX/TXT); (4) normalized page/block/heading/table/coordinate/confidence schema; (5) quality validation & warnings; (6) structure-aware SQLite FTS5 + embedding indexing (real Ollama embedding model when available or honest SQLite FTS5 BM25 lexical+metadata retrieval — never masquerading SHA-256 hashes as neural embeddings); (7) explicit document-scoped retrieval with page citations inside AI Chat; (8) downloadable JSON/Markdown/CSV/PDF extraction reports + cancellable persistent job queue.
- **Verification test:** Unit + E2E tests covering digital PDF, scanned PDF via PaddleOCR, image OCR, DOCX, PPTX, table extraction export, persisted restart survival, cancellation, and page-cited chat Q&A.
- **Final status:** OPEN

---

## 6. Data Dock, AutoML, XAI, Reports, Knowledge Graph, History, Dashboard & Admin

### AGX-AUD-025
- **Affected module:** Data Dock File Filter, CSV Encoding, Memory Usage & Dataset Management
- **Source file and location:** `frontend/src/app/(app)/data-dock/page.tsx:117-126`, `backend/core/api/v1/routes_data.py:62,109,159`, `backend/core/agents/profiling_agent.py:75`, `backend/core/agents/pipeline_agents.py:85-421`, `backend/core/api/v1/routes_platform.py:1591-1603`
- **Severity:** High
- **Root cause:** (1) `useDropzone` rejects `.parquet`, `.tsv`, and `.jsonl` despite UI copy advertising them. (2) `validate_csv_content()` (`routes_data.py:62`) rejects Latin-1 CSVs even though `FormatDetector` supports them. (3) `ProfilingAgent` hardcodes `"outliers": 0`. (4) Downstream agents call `engine.compute(engine.load_dataset(...))`, ignoring streaming on large files. (5) No UI/API exists for listing datasets, previewing rows/columns, overriding target column, deleting datasets, or dataset versioning (`501`). (6) Standalone `/clean` and `/feature-engineering` return `501`.
- **Reproduction procedure:** Drop a valid `.parquet` or Latin-1 `.csv` file in Data Dock -> rejected; upload multiple datasets -> no UI to switch between or delete datasets.
- **Required correction:** Fix dropzone MIME/extensions and CSV encoding sniff, compute real IQR/z-score outlier counts, wire dataset list/preview/switch/target-select/delete/version snapshots persisted in SQLite, implement standalone clean/FE & dataset management cleanly, and align ETA/progress with real stage state (no stub `(total - idx) * 2`).
- **Verification test:** Upload CSV/Parquet/Latin-1/XLSX/JSONL files via Data Dock API, preview rows, switch datasets, verify outlier counts and deletion cleanup.
- **Final status:** OPEN

### AGX-AUD-026
- **Affected module:** AutoML Standalone Crash, Data Leakage, Unused CV, Model Persistence & XAI/SHAP Honesty
- **Source file and location:** `backend/core/api/v1/routes_platform.py:257-333, 507-572, 1387-1397`, `backend/core/automl/engine.py:14, 53-92, 318-421`, `backend/core/automl/preprocessing.py:134-135`, `frontend/src/app/(app)/insights/page.tsx:255-273, 332, 421, 712-780`
- **Severity:** Critical
- **Root cause:** (1) `POST /api/v1/platform/automl/run` passes invalid kwarg `user_selected_ids` to `run_automl()`, accesses missing `dataset.file_path` instead of `dataset.filepath`, ignores `task_type`, and never persists updated AutoML/XAI stages to DB. (2) `engine.py` imports `KFold`/`StratifiedKFold`/`TimeSeriesSplit` and accepts `cv_folds`, yet never runs cross-validation (`cv_mean`/`cv_std` remain `None`). (3) Preprocessing leaks full-dataset statistics before split (imputation in `CleaningAgent`, encoding in `FeatureEngineeringAgent`, frequency encoding in `LeakFreePreprocessor:134`). (4) No trained model `.joblib`/artifact persistence or real `/predict` inference on new rows exists (`POST /predict` only reads leaderboard JSON). (5) UI mislabels tree importances/Pearson correlations as "SHAP" without running `shap`, hardcodes 3 static cleaning bullets, and hardcodes `(32)` algorithm count. (6) `POST /start-workflow` calls `orchestrator.start_pipeline` missing required args.
- **Reproduction procedure:** Click `"Run AutoML Exploration"` in `/insights` -> `TypeError` 500 crash; call `POST /predict` with new row features -> ignores input and returns leaderboard.
- **Required correction:** Fix `routes_platform.py` AutoML route kwargs/`filepath`/DB persistence, move leakage-prone transforms strictly inside CV/train fit, run real CV folds (`StratifiedKFold`/`KFold`/`TimeSeriesSplit`) returning `cv_mean`/`cv_std`, persist trained pipeline + model artifact to `<AGENTIX_DATA_DIR>/models`, support real `/predict` scoring on persisted models, compute real SHAP (`TreeExplainer` / `LinearExplainer` / sample `Permutation`/`KernelExplainer` when installed) or explicitly label fallback attribution methods, and render real cleaning stats & dynamic catalog counts in `/insights`.
- **Verification test:** End-to-end AutoML tests on classification & regression datasets verify real CV metrics, zero data leakage, model save/reload prediction accuracy, non-empty real SHAP values, and UI `/insights` rendering.
- **Final status:** OPEN

### AGX-AUD-027
- **Affected module:** Executive Reports Fake PDF Alert & Hardcoded Fallback Score
- **Source file and location:** `frontend/src/app/(app)/intelligence-reports/page.tsx:139-148, 164, 167, 221`, `backend/core/agents/pipeline_agents.py:398-433`, `backend/core/api/v1/routes_platform.py:695-705`
- **Severity:** High
- **Root cause:** Clicking `"Export PDF"` executes `alert("Executive Dossier exported to secure PDF format.")` with zero file generation (`ReportAgent` returns `pdf_available: False`). Line 221 defaults missing model scores to hardcoded `'0.9420'`, line 167 hardcodes `"AIR-GAPPED AUDITED"`, and `GET /reports` return payload is unused.
- **Reproduction procedure:** Open `/intelligence-reports` and click `Export PDF` -> browser alert pops up; no PDF file downloads.
- **Required correction:** Implement real downloadable Report Generator (`reportlab` PDF + Markdown + JSON + CSV) covering Document Ingestion Reports, Dataset Profiling, AutoML Evaluation & Comparison, Explainability, and Diagnostics persisted in `<AGENTIX_DATA_DIR>/reports` and streamed as valid files on Export (plus Tauri native save dialog in desktop mode); remove `'0.9420'` and fake air-gapped badges.
- **Verification test:** Backend report export tests assert valid `%PDF-1.` header bytes & parseable JSON/Markdown/CSV tied to stored DB job/run records; frontend triggers real download/save.
- **Final status:** OPEN

### AGX-AUD-028
- **Affected module:** Knowledge Graph & History Schema Mismatch and Hardcoded Metrics
- **Source file and location:** `frontend/src/store/platformStore.ts:519-531`, `frontend/src/app/(app)/history/page.tsx:97-136`, `frontend/src/app/(app)/knowledge-graph/page.tsx:101, 128, 157`
- **Severity:** High
- **Root cause:** `platformStore.fetchHistory()` reads `res.data?.data?.runs` while `/experiment-runs` returns a direct list `res.data?.data`, making `runs` permanently `[]`. `history/page.tsx` reads mismatched field names (`run.dataset`/`run.model` vs backend `run_id`/`execution_time`/`metrics`; `item.created_at` vs `createdAt`). `knowledge-graph/page.tsx` falls back to `'CatBoost'` and `0.942`, and no backend Knowledge Graph API exists for entities/documents/datasets/models.
- **Reproduction procedure:** Run an AutoML experiment and visit `/history` and `/knowledge-graph` -> Experiment Runs section never populates; Knowledge Graph omits runs and displays `0.942`/`CatBoost` fallbacks.
- **Required correction:** Standardize `/experiment-runs` and `/api/v1/platform/knowledge-graph` backend response schemas + fix `platformStore.fetchHistory()`, `history/page.tsx`, and `knowledge-graph/page.tsx` to render real persisted datasets, ingested documents, workflows, models, and activity timestamps without fake defaults.
- **Verification test:** API + Playwright tests confirm newly completed dataset/document/AutoML runs appear with accurate timestamps and scores in History and Knowledge Graph.
- **Final status:** OPEN

### AGX-AUD-029
- **Affected module:** Overview Dashboard, Settings Hardware DB Card & Admin Console Placeholders
- **Source file and location:** `frontend/src/app/(app)/dashboard/page.tsx:66-74, 176, 192, 209, 227, 310, 329, 342, 407, 525, 555`, `frontend/src/app/(app)/layout.tsx:214-264`, `frontend/src/app/(app)/settings/page.tsx:1102-1124`, `frontend/src/app/admin/{llm-manager,model-manager,prompt-manager,workflow-manager,database-manager,memory-inspector,brain-console,dashboard,monitoring}/page.tsx`, `frontend/src/app/api/admin/route.ts:94-97`
- **Severity:** High
- **Root cause:** (1) `dashboard/page.tsx` fabricates `"Completed"` for the first two workflow stages on fresh workspaces (`lines 66-74, 407`), shows static `'100% Active'`, `'Operational & Connected'`, `'Certified (41/41 Security Tests)'`, `'< 15 ms (Local Bus)'`, `'8-Layer Security: ALL PASS'`, and checks nonexistent `aiStatus.connected` / `aiStatus.provider`. (2) Top shell search `(Cmd+K)`, workspace selector, and notifications bell are unimplemented stubs. (3) Settings storage tab hardcodes `"Managed Redis Cluster"` and `"QueuePool (30, 60)"` regardless of runtime DB/Redis state. (4) Six admin pages contain hardcoded arrays and fake `setTimeout` SQL results (`database-manager`); `admin/dashboard`, `monitoring`, and `brain-console` call unauthenticated `/api/v1/platform/...` directly and fall back to fake counts (`5/27/219`, `11.5%`/`66.9%`).
- **Reproduction procedure:** Open `/dashboard` on a blank account or `/admin/database-manager` and click `"Run Query"` -> `/dashboard` shows 2 completed stages with 0 datasets; database manager returns hardcoded rows without touching SQLite/Postgres.
- **Required correction:** Wire Overview, Top Search (`Cmd+K`), Notifications, Application Console / Admin Telemetry, Storage/DB inspector, LLM Manager, Model Registry, Prompt Vault, and Database Inspector (read-only schema & table stats) to real FastAPI runtime endpoints using unified `backendFetch`; remove all hardcoded metrics and placeholder arrays cleanly.
- **Verification test:** Empty workspace verification confirms 0 datasets, 0 completed stages, honest offline/standby statuses, and real SQLite/system diagnostic readouts across Application Console & Admin screens.
- **Final status:** OPEN

---

## 7. Branding, Monochrome Logo & Theme Consistency

### AGX-AUD-030
- **Affected module:** Agentix Logo Identity & Duplicate Theme Definition
- **Source file and location:** `frontend/src/components/AgentixLogo.tsx:24, 84, 95-105`, `frontend/public/{agentix-logo.svg,favicon.svg,icon-192.png,icon-512.png,apple-touch-icon.png,og-image.png,favicon.ico}`, `desktop/src-tauri/icons/*`, `frontend/src/app/(app)/agent-console/page.tsx:590,931,994`, `frontend/src/app/admin/layout.tsx:81`, `frontend/src/app/page.tsx:42,659`, `frontend/src/app/(app)/layout.tsx:202`, `frontend/src/app/login/page.tsx:125,168`, `frontend/src/lib/themes.ts:48-63, 120-135`
- **Severity:** Medium
- **Root cause:** (1) All UI callers pass `variant="solar-gold"` and `91f93bd` replaced monochrome black-and-white raster icons with Solar Gold (`agentix-logo.svg`, `favicon.ico`, `.icns`, `.ico`). (2) `agent-console` still displays Lucide `<Compass />` instead of the Agentix emblem, and `admin/layout.tsx` uses `<BrainCircuit />`. (3) `AgentixLogo.tsx:84` references non-existent `#agentix-solar-gold-glow`. (4) `THEME_OPTIONS` in `themes.ts` registers `"carbon"` twice (`lines 48-63` & `120-135`).
- **Reproduction procedure:** Inspect `/agent-console` and app icons/favicons -> `<Compass />` in chat sidebar & message avatars; gold icons on browser tab and macOS app bundle instead of original crisp black-and-white Agentix emblem; React duplicate key warning/duplicate option in Theme Picker.
- **Required correction:** Restore crisp **monochrome black-and-white** Agentix A-infinity Möbius emblem (`variant="monochrome"` / `currentColor` adaptive black-on-light & white-on-dark in UI; black/white monochrome SVGs, `.ico`, PNGs, `.icns`, `.ico` app bundle icons; replace `<Compass />` in `agent-console` and generic icon in `admin/layout.tsx` with `AgentixLogo`; fix glow ID and deduplicate `"carbon"` in `themes.ts`).
- **Verification test:** Visual/Playwright/file-header verification across light (`Warm Alabaster`) and dark (`Carbon Onyx`) themes, favicons, macOS `.icns`, and Windows `.ico`.
- **Final status:** OPEN

---

## 8. Baseline Automated Test Hygiene

### AGX-AUD-031
- **Affected module:** Backend Test Suite Failures & State Leakage
- **Source file and location:** `backend/tests/test_security_remediation.py:112-149`, `backend/core/middleware/security.py:106`, `backend/tests/test_auth_environment_gating.py:17-60`, `backend/tests/conftest.py:10-19`
- **Severity:** Medium
- **Root cause:** (1) `test_jobs_idor_and_tenant_isolation` directly invokes async controller `routes_jobs.get_job_status(test_run_id)` without passing `current_user`, crashing on `Depends(get_current_user)` object lacking `.id`. (2) `SecurityMiddleware` applies a 30/min limit on `/auth/` per IP in memory across the entire `TestClient` pytest run, causing tests later in collection order (`test_routes_auth_extended.py`, `test_security_remediation.py`) to fail with HTTP `429`. (3) `test_auth_environment_gating.py` reloads `core.auth` cleanly only when restored without breaking `routes_auth` symbol references.
- **Reproduction procedure:** Run `cd backend && PYTHONPATH=. .venv/bin/pytest -q` -> fails 6 tests cleanly reproducible via task log `task-9878`.
- **Required correction:** Update `test_jobs_idor_and_tenant_isolation` to pass explicit mock `User` instances (plus HTTP route IDOR tests via `TestClient`), add clean rate-limiter reset fixture in `conftest.py` between tests without weakening runtime production rate limits, and ensure test DB isolation (`pytest` uses dedicated temp SQLite DB rather than mutating repo `backend/agentix.db`).
- **Verification test:** Full `pytest` suite runs cleanly to 100% pass with 0 side-effect mutations to `backend/agentix.db`.
- **Final status:** VERIFIED FIXED (full suite green on isolated temp DB; `tests/test_auth_session_regression.py` requires live Next.js server and is skipped in offline CI)

---

## 9. Final Stabilization Resolution Status (2026-12-01)

All baseline defects identified above (`AGX-AUD-001` through `AGX-AUD-031`) were remediated across branch `release/agentix-production-stabilization` and tracked in [DEFECT_REGISTER.md](DEFECT_REGISTER.md), with domain-by-domain test evidence in `REPORTS/*.md` and `SECURITY/SECURITY_REMEDIATION_REPORT.md`:

- **Verified Fixed (`PASS`):** `AGX-AUD-001`..`004`, `AGX-AUD-007`..`031` — including Next.js desktop export (`24` static routes synced to `desktop/dist`), sidecar token/port IPC unification, AppData path isolation, PyInstaller `xgboost` + `paddlex`/`paddleocr` `.dist-info` bundling, lazy ML startup (`0.72s` backend app import), Keychain credential storage + plain-key removal, Google/RBAC/MCP security fixes, Apple Silicon hardware probe + streaming Ollama + honest 401 propagation, multimodal chat image/OCR fallback, SQLite FTS5 Document Intelligence + PaddleOCR 3.7.0, leak-free AutoML/CV/SHAP/`/predict`/ReportLab PDF export, SQLite `.backup()` ZIP export & Zip-Slip-safe restore, monochrome A-infinity branding, and clean test isolation.
- **Unverified on macOS Host (`UNVERIFIED`):** Windows `.msi` WiX bundling (`AGX-AUD-005` Windows path) & Windows 10/11 Credential Locker / WebView2 runtime (`AGX-AUD-006`) remain **UNVERIFIED** locally until executed on a Windows host or GitHub Actions `windows-latest` runner (`.github/workflows/build-desktop.yml`). Live paid external OpenAI / Anthropic / Gemini API calls remain **UNVERIFIED** due to absent funded credentials in this environment.

