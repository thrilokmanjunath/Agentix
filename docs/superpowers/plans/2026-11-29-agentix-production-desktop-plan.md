# Agentix Production Desktop & Intelligence Platform — Implementation Plan

> **For agentic execution:** Execute strictly phase-by-phase with TDD (`pytest` + `tsc` + `lint` + Playwright + native Tauri/sidecar checks), marking each defect in `AUDIT/INITIAL_CODEBASE_AUDIT.md` verified only after passing tests. Preserve Vercel Web (`next build`) alongside Desktop Export (`AGENTIX_DESKTOP_BUILD=1`).

**Spec:** [docs/superpowers/specs/2026-11-29-agentix-production-desktop-design.md](file:///Users/thrilokm/Downloads/agentix-recovery-backup-2026/docs/superpowers/specs/2026-11-29-agentix-production-desktop-design.md)  
**Audit:** [AUDIT/INITIAL_CODEBASE_AUDIT.md](file:///Users/thrilokm/Downloads/agentix-recovery-backup-2026/AUDIT/INITIAL_CODEBASE_AUDIT.md)

---

## Dependency Graph & Modular Ownership

```
Phase 1: Stabilization, Test Hygiene, Central Paths (core/paths.py), Security Baseline Fixes
   │
   ├─► Phase 2: Tauri Runtime, Sidecar Lifecycle (lib.rs + desktop_entry.py), Desktop Export Pipeline (frontend -> desktop/dist)
   │      │
   │      └─► Phase 3: Monochrome Logo + Unified Client Runtime Adapter + Offline Auth + Onboarding + App Console
   │
   ├─► Phase 4: Native OS Keychain (core/security/credentials.py) + Ollama/Provider Abstraction + Streaming SSE
   │      │
   │      └─► Phase 5: Multimodal Attachments + Vision/OCR Fallback + Full Chat UI/UX
   │             │
   │             └─► Phase 6: PaddleOCR Document Intelligence Pipeline (Stages 1–8) + FTS5 Retrieval + Document Reports
   │
   └─► Phase 7: Data Dock + AutoML CV/Model Persistence/SHAP + Executive PDF Reports + Knowledge Graph + History/Dashboard
          │
          ▼
   Phase 8: Security Audit (SECURITY/SECURITY_AUDIT.md), Backup/Restore, Recovery & Hardware Awareness
          │
          ▼
   Phase 9 & 10: Cross-Platform Packaging (macOS DMG + Windows MSI CI/scripts) & Final Verification Report
```

---

## Phase 1 — Architecture & Core Stabilization (`AGX-AUD-004, 007, 010, 011, 012, 019, 031`)
- **Files:**
  - `backend/core/paths.py` (new): single persistent data root (`AGENTIX_DATA_DIR`, fallback macOS `~/Library/Application Support/Agentix` in desktop mode or `./data` in repo dev) + subdirectories (`db`, `uploads`, `datasets`, `documents`, `attachments`, `models/paddleocr`, `models/automl`, `reports`, `backups`, `logs`, `config`).
  - `backend/requirements.txt`: pin tested compatible versions including `keyring`, `cryptography`, `pymupdf`, `python-docx`, `python-pptx`, `reportlab`, `shap`, `paddlepaddle>=3.0.0`, `paddleocr>=3.0.0`, `pytest`, `httpx`.
  - `backend/core/auth/rbac.py`: replace stub `require_permission` with real FastAPI dependency enforcing `current_user.role` against `Permission`.
  - `backend/core/api/v1/routes_platform.py`: fix `mcp_execute_endpoint` RBAC derivation (`current_user.role`), fix missing module imports (`asyncio`, `time`), fix WS connector message schema (`task_result` / heartbeat metadata), align dataset paths to `core.paths`.
  - `backend/core/api/v1/routes_auth.py` & `google_oauth.py`: harden `google/verify` (require cryptographically verified `id_token`/`credential` or signed `X-Agentix-Internal-Auth` HMAC header; reject unsigned raw `claims`).
  - `backend/core/api/v1/routes_data.py` & `core/repositories/database.py`: route `TEMP_UPLOAD_DIR` & SQLite/backups through `core.paths`, add DB columns & additive migrations (`User.full_name`, `User.onboarding_completed`, `User.preferences_json`; `Workspace`, `DocumentRecord`, `DocumentChunk`, `DocumentJob`, `DocumentReport`, `ChatAttachment`, `DatasetVersion`, `NotificationItem`, `ActivityEntry`).
  - `frontend/src/lib/backendServer.ts`: align fallback port to `8001`.
  - `backend/tests/conftest.py` & `tests/test_security_remediation.py`: isolate test DB to temp dir (`tempfile`), reset `SecurityMiddleware` rate-limiter state cleanly between tests, fix `test_jobs_idor_and_tenant_isolation` calling HTTP / passing `current_user`.
- **Verification:** `pytest` passes 100% cleanly on full backend suite without mutating `backend/agentix.db`.

## Phase 2 — Desktop Runtime, Sidecar Lifecycle & Unified Static Export (`AGX-AUD-001, 002, 003, 005, 006, 015`)
- **Files:**
  - `backend/desktop_entry.py`: convert `verify_desktop_token` to pure ASGI middleware (inside `CORSMiddleware` + checking WebSocket query/header `X-Agentix-Token`); generate/load per-install 64-char `JWT_SECRET_KEY`; add `PRAGMA wal_checkpoint(TRUNCATE)` & clean task cancellation on shutdown; configure `PADDLEX_HOME`/`HF_HOME` to `core.paths.models_dir()`.
  - `desktop/src-tauri/src/lib.rs`, `Cargo.toml`, `tauri.conf.json`, `capabilities/default.json`:
    - Hold `CommandChild` + PID + restart state + ring-buffered stdout/stderr logs in `AppState`.
    - Pass `--port 0 --token <token> --data-dir <app_data_dir>` and `AGENTIX_JWT_SECRET` from OS Keychain / 0600 file.
    - Non-blocking `reqwest` graceful shutdown + child wait + forced process kill on `CloseRequested` AND `RunEvent::Exit` (macOS Cmd+Q / Windows quit).
    - Bounded auto-restart supervisor on unexpected sidecar exit + `restart_backend` & `get_sidecar_logs` & `pick_files` & `save_export_file` IPC commands.
    - Least-privilege capabilities + clean CSP (`http://127.0.0.1:* ws://127.0.0.1:* data: blob:`).
  - `packaging/pyinstaller/backend.spec` & `build_backend.sh` / `build_backend.bat`: include complete `hiddenimports` & dynamic libs + smoke verification flag `--smoke-check` for packaged binary self-test.
  - `frontend/next.config.ts`, `frontend/scripts/build-desktop.mjs`, `desktop/package.json`: clean isolated desktop static export (`AGENTIX_DESKTOP_BUILD=1`) producing the actual Next.js app directly into `desktop/dist/`.
  - `frontend/src/lib/desktop.ts`, `frontend/src/lib/backendClient.ts`, `frontend/src/lib/authClient.ts`, `frontend/src/store/platformStore.ts`: boot-initialize `getDesktopInfo()` awaiting `"backend-ready"` + retry backoff; propagate `X-Agentix-Token` & `Authorization` across `backendFetch`, `backendAxios`, SSE `fetch` streams, and all admin pages.

## Phase 3 — Branding Restoration, Offline Desktop Auth, Onboarding & App Console (`AGX-AUD-015, 029, 030`)
- **Files:**
  - `frontend/src/components/AgentixLogo.tsx`, `frontend/public/*` icons/SVGs/OG, `desktop/src-tauri/icons/*` (all `.png`, `.icns`, `.ico`, macOS/Windows icons), `frontend/src/app/(app)/layout.tsx`, `page.tsx`, `login/page.tsx`, `agent-console/page.tsx`, `admin/layout.tsx`, `frontend/src/lib/themes.ts`:
    - Restore crisp black-and-white monochrome A-infinity emblem everywhere (`monochrome` / `currentColor` adaptive to light Warm Alabaster & dark Carbon Onyx), remove `<Compass />` / Solar Gold branding overrides, deduplicate `carbon` theme.
  - `backend/core/api/v1/routes_desktop.py` (or extended `routes_auth.py` + `routes_platform.py`): desktop local identity endpoints (`/api/v1/auth/desktop/status`, `/api/v1/auth/desktop/onboarding`, `/api/v1/auth/refresh`, `/api/v1/users/profile`, `/api/v1/users/settings`, `/api/v1/workspaces`, `/api/v1/dashboard`, `/api/v1/notifications`, `/api/v1/system/diagnostics`, `/api/v1/system/logs`, `/api/v1/system/db-stats`).
  - `frontend/src/app/layout.tsx`, `frontend/src/components/providers/AuthProvider.tsx`, `frontend/src/components/DesktopOnboardingModal.tsx`, `frontend/src/components/DesktopRecoveryBanner.tsx`: client auth hydration for desktop offline mode + interactive first-launch Onboarding Wizard + backend crash/recovery banner + real Application Console, Overview, Command Palette (`Cmd+K`), Notifications, Settings Storage/DB tab, and Admin views with ZERO hardcoded/placeholder metrics.

## Phase 4 — OS Keychain, Ollama Lifecycle, Cloud Provider Registry & SSE Streaming (`AGX-AUD-008, 009, 013, 014, 016, 017, 018`)
- **Files:**
  - `backend/core/security/credentials.py`: native OS credential store (`keyring` -> macOS Keychain / Windows Credential Manager, plus encrypted vault fallback strictly on headless systems without keyring daemon). Migrate & purge any plaintext API keys out of `ai_runtime_config.json` & Postgres settings; never log or return raw keys.
  - `backend/core/hardware/detector.py` & `models.py`: Apple Silicon Metal/MPS & unified memory detection, Windows CUDA/DirectML/CPU detection, Ollama `/api/show` capability & `/api/ps` VRAM inspection, strict SSRF URL validation, honest cloud validation (raising real 401/429/timeout status cleanly), curated valid fallback model catalogs.
  - `backend/core/services/llm_service.py` & `backend/core/api/v1/routes_platform.py`:
    - `POST /api/v1/platform/ai/ollama/pull` (SSE progress + free-disk validation + cancel) & `DELETE /api/v1/platform/ai/ollama/models/{name}`.
    - `GET/POST/DELETE /api/v1/platform/ai/keys/{provider}` backed by `SecureCredentialStore`.
    - Unified `stream_generate()` supporting Ollama, LM Studio, custom OpenAI-compatible, OpenAI, Anthropic, Gemini with strict `inference_mode == "local"` cloud egress prevention.
  - `frontend/src/app/(app)/settings/page.tsx`: Keychain-backed key add/update/verify/delete UI, Ollama install/start/pull/delete with disk check & progress bar, custom OpenAI-compatible endpoint config, real storage/DB stats.

## Phase 5 — Multimodal AI Chat, Attachments & Vision/OCR Routing (`AGX-AUD-020, 021, 022`)
- **Files:**
  - `backend/core/services/attachments.py` & routes (`/api/v1/platform/attachments`, `/api/v1/platform/chat/stream`, `/api/v1/platform/chat/search`):
    - Magic-byte signature check (`PNG`, `JPEG`, `WebP` + safe docs), filename sanitization, size limits, `<AGENTIX_DATA_DIR>/attachments/` storage, persisted `ChatAttachment` rows, retention delete cleanup.
    - Capability-based vision router: vision model -> multimodal image payload (`images`, `image_url`, `image` block, `inline_data`); text-only model -> automatic PaddleOCR extraction fallback (respecting local-only lock!).
    - Real SSE token streaming + cancellation, multi-turn history loading, redacted PII storage, real `latency_ms` & token telemetry, in-place message regenerate, full-text conversation search.
  - `frontend/src/app/(app)/agent-console/page.tsx`: native/browser picker, drag-drop zone, clipboard `Ctrl+V` paste, multi-image preview strip, remove button, upload progress, vision vs OCR-fallback indicator pill, streaming output + Stop generation + Retry + Copy + syntax-highlighted code blocks + document selector (`@doc`) & clickable page citations.

## Phase 6 — Operational PaddleOCR Document Intelligence Pipeline (`AGX-AUD-023, 024`)
- **Files:**
  - `backend/core/documents/ocr_engine.py`: lazy-loaded `PaddleOCR` (`PP-OCR`) + `PPStructureV3` wrapper with safe CPU/Apple Silicon execution, model readiness/download trigger, bounded concurrency, and clear diagnostics if model download/network unavailable.
  - `backend/core/documents/parsers.py` & `pipeline.py`:
    - All 9 formats (`PDF`, `PNG`, `JPG/JPEG`, `WebP`, `TXT`, `CSV`, `XLSX`, `DOCX`, `PPTX`) through Stage 1 (validate/checksum/store) -> Stage 2 (classify digital vs scanned PDF vs image vs office) -> Stage 3 (extract native text + PaddleOCR/PP-StructureV3 layout & tables + coordinates) -> Stage 4 (normalize canonical `NormalizedDocument` JSON) -> Stage 5 (quality validation warnings/empty detection) -> Stage 6 (structure-aware chunking + SQLite FTS5 + optional real Ollama embeddings in `core/rag/retriever.py`) -> Stage 7 (document-scoped retrieval in AI Chat with page citations) -> Stage 8 (export JSON/Markdown/CSV/PDF extraction reports).
    - Background job worker (`DocumentJob`) persisted in SQLite supporting queue status, cancel, retry, reprocess, and delete cleanup.
  - `backend/core/api/v1/routes_documents.py`: `/api/v1/documents/*` (upload, list, status, cancel, reprocess, pages/chunks/tables preview, OCR health/init, export, delete).
  - `frontend/src/app/(app)/data-dock/page.tsx` + Document Intelligence view (`frontend/src/app/(app)/documents/page.tsx` or integrated Document Intelligence workspace inside Data Dock + navigation): document queue, real stage progress, extracted pages/tables preview, download JSON/MD/CSV/PDF report buttons, "Ask in AI Chat" shortcut.

## Phase 7 — Data Dock, AutoML CV/SHAP, Reports, Knowledge Graph & History (`AGX-AUD-025, 026, 027, 028`)
- **Files:**
  - `frontend/src/app/(app)/data-dock/page.tsx`, `backend/core/api/v1/routes_data.py`, `core/agents/profiling_agent.py`: support `.csv,.tsv,.xlsx,.json,.jsonl,.ndjson,.parquet`, Latin-1 CSV sniffing, real IQR outlier computation, dataset list/switch/preview rows/column stats, target column selection, dataset version snapshot/rollback, safe delete.
  - `backend/core/automl/engine.py`, `preprocessing.py`, `routes_platform.py`, `frontend/src/app/(app)/insights/page.tsx`: fix `automl/run` kwargs & `filepath` & DB persistence; move frequency encoding/scaling/imputation inside fit step (zero leakage); run real `StratifiedKFold`/`KFold`/`TimeSeriesSplit` CV folds; persist trained pipeline + model `.joblib`; implement genuine `POST /predict` scoring on new rows; compute real `shap` values cleanly (with honest fallback labeling); display real cleaning telemetry & dynamic algorithm catalog length.
  - `backend/core/reports/exporter.py` & `/api/v1/platform/reports/export` & `frontend/src/app/(app)/intelligence-reports/page.tsx`: real `reportlab` PDF + Markdown + JSON + CSV exports across Ingestion, Profiling, AutoML, XAI, Diagnostics; remove fake `alert()` and `'0.9420'`.
  - `backend/core/api/v1/routes_platform.py` (`/knowledge-graph`) & `frontend/src/app/(app)/knowledge-graph/page.tsx`, `history/page.tsx`, `platformStore.ts`: fix `/experiment-runs` shape & activity timestamps; real entity/document/dataset/model Knowledge Graph without `'CatBoost'`/`0.942`.

## Phase 8 — Security Audit, Persistence & Recovery (`AGX-AUD-008..031`)
- **Files:** `backend/core/system/backup.py`, `/api/v1/system/backup`, `/api/v1/system/restore`, `/api/v1/system/integrity`, `SECURITY/SECURITY_AUDIT.md`.
- Implement SQLite WAL checkpoint, online `sqlite3.Connection.backup` ZIP export (DB + metadata, zero Keychain secrets), safe validated restore, corruption check, upgrade migration preservation test, input/file/URL/command security review, and finalize `SECURITY/SECURITY_AUDIT.md`.

## Phase 9 & 10 — Packaging, Cross-Platform Installers & Full Verification
- **Apple Silicon macOS (`release/macos/Agentix.dmg`):**
  - Build PyInstaller `agentix-backend-aarch64-apple-darwin` -> build Next.js desktop bundle -> run `npx tauri build --target aarch64-apple-darwin` -> stage & codesign `.app` + `release/macos/Agentix.dmg` + `SHA256SUMS.txt`.
  - Verify live on this Apple Silicon Mac: mount DMG, launch `Agentix.app`, verify zero external browser/terminal, backend auto-start & port/token handshake, offline operation, local Ollama inference, image vision + OCR fallback, PaddleOCR PDF ingestion & retrieval, Data Dock & AutoML, PDF report export, backup/restore, clean Cmd+Q exit with **zero remaining Python processes**, crash auto-recovery, and persistent restart survival.
- **Windows x64 (`release/windows/Agentix.msi`):**
  - Update `.github/workflows/build-desktop.yml` + `scripts/build-windows.ps1` + WiX/Tauri MSI configuration so `windows-latest` compiles PyInstaller + Next.js desktop export + Tauri MSI, runs automated Windows integration verification (install, first launch checks or sidecar + binary smoke test), and uploads `Agentix.msi` + checksums. Trigger CI workflow via `gh` or inspect exact run status; document exact PASS/UNVERIFIED status honestly in `RELEASE/AGENTIX_FINAL_RELEASE_REPORT.md`.
