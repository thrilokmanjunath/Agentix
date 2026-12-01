# Agentix Native Desktop & Platform Production Transformation — Design Specification

**Date:** 2026-11-29  
**Target Branch:** `feature/native-desktop`  
**Audit Reference:** [AUDIT/INITIAL_CODEBASE_AUDIT.md](file:///Users/thrilokm/Downloads/agentix-recovery-backup-2026/AUDIT/INITIAL_CODEBASE_AUDIT.md)

---

## 1. Unified Architecture Decision (One App, Dual Delivery)

Agentix preserves a **single frontend codebase (`frontend/`)**, **single FastAPI/ML/AI engine (`backend/`)**, and **zero-terminal native Tauri 2 desktop shell (`desktop/`)**:

1. **Vercel Web Deployment (Preserved):**
   - `next build` with default Next.js Node server, `NextAuth` (Google OAuth + Credentials + 2FA), Prisma PostgreSQL (Neon), `/download/{mac,windows}` release redirects, and `/api/*` proxies to the hosted backend.
2. **Native Desktop Bundle (`macOS ARM64/Intel` `.dmg` & `Windows x64` `.msi`):**
   - Built with `AGENTIX_DESKTOP_BUILD=1` configuring `next.config.ts` with `output: 'export'`, `images: { unoptimized: true }`, outputting into `desktop/dist/`.
   - **Zero bundled Node.js runtime & zero Postgres dependency.**
   - A unified client runtime layer (`frontend/src/lib/runtime.ts`, `frontend/src/lib/authClient.ts`, `frontend/src/lib/apiClient.ts`) routes all UI screens seamlessly:
     - **Web mode:** Uses NextAuth session cookies + `/api/*` where Postgres-backed, and `backendFetch()` with Bearer JWT.
     - **Desktop mode (`isDesktopApp()`):** Bypasses `/api/*` and NextAuth Server Actions; waits for Tauri `"backend-ready"` / `get_desktop_info()` (`http://127.0.0.1:<port>` + `X-Agentix-Token`) and communicates directly with FastAPI SQLite + OS Keychain endpoints using Desktop JWT + `X-Agentix-Token`.

### Static-Export Decoupling Plan
- `frontend/src/app/layout.tsx`: Remove server `await auth()` call; render client `AuthProvider` wrapping app content with `Suspense` boundaries cleanly around URL search param consumers.
- `frontend/src/middleware.ts`: Only runs in Next.js server builds; ignored cleanly by `output: 'export'`. Desktop protection is enforced client-side by `AuthGuard` in `(app)/layout.tsx` and `/admin/layout.tsx`, plus enforced server-side on every FastAPI route.
- `frontend/next.config.ts`: Conditionally apply `output: 'export'`, `distDir` copy/export to `../desktop/dist` (or copy `frontend/out/` -> `desktop/dist/` in build script so `desktop/dist/` is strictly Next.js output; Exclude `/api` & `/download` route files only during desktop static export via an isolated build staging copy or Next.js build wrapper so Web source files stay untouched!).
  - *Important Next.js detail:* `output: 'export'` rejects route files containing `actions` or dynamic `export const dynamic = 'force-dynamic'` in `src/app/api/*` and `src/app/download/*`. Our desktop build script (`scripts/build_desktop_frontend.mjs`) will stage a temporary clean mirror (or swap/restore cleanly in CI/build script without leaving dirty git state) omitting `src/app/api`, `src/app/download`, and server-only `"use server"` modules, swapping `actions/auth.ts` -> client adapter `actions/auth.desktop.ts`, running `next build` into `desktop/dist`, and restoring workspace cleanly! This guarantees **100% shared page & component code** with zero risk to Vercel builds.

---

## 2. Tauri 2 Supervisor & Python Sidecar Lifecycle

### Rust Host (`desktop/src-tauri/src/lib.rs`)
- **Process Ownership:** Store spawned sidecar `CommandChild` and PID inside `AppState` (`Arc<Mutex<Option<SidecarHandle>>>`), plus crash/restart counter and rolling stderr buffer for Application Console diagnostics.
- **Port, Data Dir & Token Handshake:**
  - Generate cryptographically random 64-char `X-Agentix-Token` per launch and ensure a persistent per-install 64-hex `JWT_SECRET_KEY` is loaded/created inside OS Keychain (`com.agentix.desktop` service, `"jwt-signing-key"`), or fallback 0600 file inside `<AppData>/Agentix/.jwt_secret` if headless keyring unavailable.
  - Resolve OS App Data dir (`app.path().app_data_dir()` -> `~/Library/Application Support/Agentix` on macOS, `%APPDATA%\Agentix` on Windows) and pass `--port 0 --token <token> --data-dir <dir>` to `agentix-backend`.
- **Supervisor Auto-Recovery:** Background monitor task reads sidecar stdout/stderr; if the child exits unexpectedly while the app is not shutting down, mark status `restarting`, emit `"backend-status"` events, restart with capped exponential backoff (up to 3 automatic restarts, plus manual `"restart_backend"` IPC command exposed to UI error recovery banner).
- **Clean Shutdown (macOS & Windows):**
  - Handle BOTH `WindowEvent::CloseRequested` (last window) AND `RunEvent::ExitRequested` / `RunEvent::Exit` (macOS `Cmd+Q` / Dock Quit / Windows WM_CLOSE).
  - Send non-blocking `reqwest::Client` `POST http://127.0.0.1:<port>/api/v1/system/shutdown` with `X-Agentix-Token` (short 1.5s timeout) so Uvicorn stops background workers, flushes SQLite WAL checkpoint (`PRAGMA wal_checkpoint(TRUNCATE)`), and exits cleanly; if child has not exited within 2s, explicitly terminate `CommandChild` (and child group on Unix / `taskkill` fallback if needed) so **zero orphaned `agentix-backend` processes remain**.
- **Native Capabilities & Commands:**
  - Add IPC commands: `get_desktop_info`, `restart_backend`, `check_backend_health`, `get_sidecar_logs`, `open_data_folder`, `pick_files` (using `tauri-plugin-dialog` for native macOS/Windows file pickers with MIME/extension filters), `save_export_file` (native save dialog), `keychain_set`, `keychain_get`, `keychain_delete` (or keep OS keyring unified cleanly in backend `core/security/credentials.py` verified via Keychain/Credential Manager — keeping Rust IPC surface minimal and strictly validated!).
  - Restrict `capabilities/default.json` to least privilege (`core:default`, `dialog:default`, `process:default`, `shell:allow-execute` scoped strictly to `agentix-backend`, tight CSP in `tauri.conf.json` allowing `self`, `http://127.0.0.1:*`, `ws://127.0.0.1:*`, `data:`, `blob:`).

### Sidecar Entry & Auth (`backend/desktop_entry.py` + `core/paths.py`)
- Create `backend/core/paths.py` as single source of truth returning subdirectories under `AGENTIX_DATA_DIR`: `db/agentix.db`, `uploads/`, `datasets/`, `documents/`, `attachments/`, `models/paddleocr/`, `models/automl/`, `reports/`, `backups/`, `logs/`, `config/`.
- Set `PADDLEX_HOME`, `HF_HOME` defaults into `models/paddleocr` unless explicitly overridden, guaranteeing downloaded OCR weights persist in OS AppData without bloating or failing inside read-only `/Applications/Agentix.app` or `_MEIPASS`.
- Convert desktop token protection into pure ASGI middleware registered *inside* `CORSMiddleware` (so 403s still include CORS headers) AND enforce `X-Agentix-Token` / `?token=` on WebSocket upgrades (`/api/v1/platform/connector/ws`).

---

## 3. Authentication, Local-First Identity & OS Keychain Security

### Desktop Onboarding & Auth Model
- **Offline-Capable Local Identity + Optional Cloud Auth:**
  - On Desktop first launch (empty local `users` / incomplete onboarding state), present the **Agentix First-Launch Onboarding Wizard**:
    1. Welcome + Backend Health check (`agentix-backend` online, SQLite DB ready).
    2. Hardware & Local AI scan (macOS Metal / CPU / RAM / Ollama detection & model discovery, optional Ollama model download with disk-space check).
    3. Local vs Cloud explanation + optional API Provider / Keychain configuration (never mandatory).
    4. Optional PaddleOCR document-processing engine readiness check / model warm-up.
    5. Create or confirm Local Operator identity (stored in SQLite with real `bcrypt` password hash, OR one-click `"Continue as Local Workspace Operator"` creating an explicit local account persisted in SQLite `users` with real signed JWT session — **no unauthenticated dev-admin impersonation**!).
  - Full account flows preserved and functional offline in Desktop & Web: Login, Logout (revoking DB session), Registration, Session expiry & token refresh (`/api/v1/auth/refresh`), Account & Profile updates (`/api/v1/users/profile`), 2FA setup/challenge (RFC 6238 TOTP), Active Sessions list/revocation, and explicit role separation (`user` vs `admin`).
  - Fix `/api/v1/auth/google/verify`: require signed Google `id_token` / `credential` JWKS verification OR signed internal bridge HMAC (`X-Agentix-Internal-Auth`); reject unsigned client `claims` JSON.

### Native OS Credential Storage (`backend/core/security/credentials.py`)
- Use Python `keyring` (backed by **macOS Keychain** on Darwin and **Windows Credential Manager (`WinVaultKeyring`)** on Windows) under service namespace `com.agentix.desktop` (plus encrypted vault fallback strictly gated for headless Linux environments lacking SecretService/dbus, never writing plaintext keys anywhere).
- Never persist API keys in `ai_runtime_config.json`, `agentix.db`, `User.preferences.settings.apiKey`, or browser `localStorage`/`sessionStorage`.
- Support per-provider secret management (`openai`, `anthropic`, `gemini`, `custom_openai`) for add, update, masked read (`sk-proj...4f9a`), delete, and live validation returning accurate HTTP error classifications (`401 Invalid API Key`, `429 Rate Limited`, `Timeout/Unreachable`).
- Enforce **Local-Only Mode** flag in runtime policy (`inference_mode == "local"`): hard-blocks all cloud provider text AND image calls at the backend service boundary.

---

## 4. Branding Restoration (Monochrome Black-and-White Agentix)

- Restore crisp **Black-and-White Monochrome** A-infinity Möbius emblem everywhere:
  - `frontend/src/components/AgentixLogo.tsx`: default `variant="monochrome"` (`currentColor` rendering `#09090B` crisp ink in light themes like Warm Alabaster and `#FFFFFF` crisp alabaster in dark themes like Carbon Onyx), removing broken `#agentix-solar-gold-glow` reference.
  - Replace all `variant="solar-gold"` usages in `page.tsx`, `(app)/layout.tsx`, `login/page.tsx`, `<Compass />` in `agent-console/page.tsx`, and `<BrainCircuit />` in `admin/layout.tsx` with `AgentixLogo variant="monochrome"`.
  - Regenerate monochrome B&W SVGs & raster icon set (`favicon.svg`, `favicon.ico`, `agentix-logo.svg`, `icon-192.png`, `icon-512.png`, `apple-touch-icon.png`, `og-image.png`, and complete Tauri `desktop/src-tauri/icons/*` `.icns` + `.ico` + Store/PNG sizes matching crisp pure monochrome A-infinity mark).
  - Deduplicate `"carbon"` theme entry in `frontend/src/lib/themes.ts`.

---

## 5. Local AI & Provider Registry (`backend/core/services/llm_service.py` & `models.py`)

- **Ollama First-Class Integration:**
  - Detect binary + running service (`GET /api/tags`) + offline disk manifests + loaded VRAM models (`GET /api/ps`) + per-model capabilities (`POST /api/show` -> detect `vision` projector/family/capabilities, context length, parameter count, quantization).
  - Streaming generation (`POST /api/chat` with `stream: True` NDJSON chunk forwarding to SSE `/api/v1/platform/chat/stream`), clean cancel propagation on client disconnect / Stop button.
  - Optional model pull (`POST /api/pull` with pre-flight `psutil.disk_usage` free-space validation, streaming progress events, cancel) and model deletion (`DELETE /api/delete`).
- **Cloud & Custom OpenAI-Compatible Providers:**
  - Unified `ProviderAdapter` supporting `ollama`, `lm_studio`, `openai_compatible` (custom base URL + optional Keychain API key), `openai`, `anthropic`, `gemini`, and `local_connector`.
  - Genuine live validation & discovery (`verify_provider_key`) distinguishing valid/invalid/rate-limited/offline without fake green checkmarks; remove bogus model IDs (`gemini-3.8-flash` etc.) in favor of verified current models when offline.
  - Support SSE streaming across all providers with normalized telemetry (`latency_ms`, prompt/completion tokens when reported, finish reason, typed errors).

---

## 6. Multimodal AI Chat & Vision / OCR Pipeline

- **Attachments Backend (`POST /api/v1/platform/attachments`, `GET/DELETE /api/v1/platform/attachments/{id}`):**
  - Validate magic-byte signatures (`PNG`, `JPEG`, `WebP` for images; plus supported docs routed cleanly), sanitize filenames, block path traversal, enforce configurable max image size (e.g. 20 MB per image, max 6 images per message), generate SHA-256 checksum & safe metadata, store under `<AGENTIX_DATA_DIR>/attachments/<user_id>/<attachment_id>.<ext>`, persist `ChatAttachment` rows linked to `ChatMessage`.
- **Vision Capability Routing (`chat/stream` & `chat`):**
  - Vision models (detected via Ollama `/api/show` / vision family metadata or verified OpenAI `gpt-4o`/`gpt-4.1`, Anthropic Claude 3.5+/Sonnet/Haiku/Opus 3+, Gemini 1.5/2.0/2.5 Flash/Pro): construct provider-native multimodal payloads (Ollama `images: [b64]`, OpenAI `image_url: data:...`, Anthropic `source: {type: base64}`, Gemini `inline_data`).
  - Text-only models: communicate capability status transparently in UI and invoke **PaddleOCR fallback extraction**, passing extracted structured text + coordinates cleanly into model context with `[OCR Extracted from <filename>]` attribution — **never sending image bytes to cloud if `inference_mode == "local"`**.
- **AI Console UX (`frontend/src/app/(app)/agent-console/page.tsx`):**
  - Native + browser file picker (`PNG`, `JPEG`, `WebP`, plus documents into ingestion/attachment), drag-and-drop overlay, clipboard `Ctrl+V` image paste, multi-attachment preview tray with removal & upload progress, streaming tokens + Stop button (`AbortController`), Regenerate-in-place, Copy code/message with syntax highlighting, persisted multi-turn conversation history, full-text search across messages & titles, keyboard shortcuts (`Cmd+N`, `Cmd+K`), honest error banners with retry, and real token/latency/guardrail/source-citation chips.

---

## 7. PaddleOCR Operational Document Intelligence Pipeline (Stages 1–8)

- **Tested Stack Decision:**
  - Verify & test `paddlepaddle` (`3.3.1` available cleanly on macOS ARM64 `cp312` and Windows x64 `cp312`) + `paddleocr` (`3.x` PP-OCR + PP-StructureV3 where compatible; fallback graceful isolation & clear recovery messaging if OCR weights haven't downloaded yet) + `pymupdf` (`fitz`) + `python-docx` + `python-pptx` + `openpyxl`/`pandas`/`pyarrow`.
  - Wrap OCR behind `core/documents/ocr_engine.py` with **lazy singleton initialization** (never loaded until OCR/document job runs, configurable unload/cache control, Apple Silicon / Windows CPU safe execution without assuming CUDA, clear readiness & downloadable model status endpoint).
- **8-Stage Persistent Pipeline (`core/documents/pipeline.py` & SQLite models `DocumentRecord`, `DocumentChunk`, `DocumentJob`):**
  1. **Upload:** Magic-byte + MIME + extension + size + zip-bomb validation (`PDF`, `PNG`, `JPEG/JPG`, `WebP`, `TXT`, `CSV`, `XLSX`, `DOCX`, `PPTX`), SHA-256 checksum, store safely in `<AGENTIX_DATA_DIR>/documents/`.
  2. **Classification:** Digital PDF text check (`pymupdf` character density per page) vs scanned/hybrid PDF vs raster image vs office/tabular document; select native, OCR, or hybrid PP-StructureV3 path.
  3. **Extraction:** Page-by-page extraction with native text/tables (`pymupdf`, `python-docx`, `python-pptx`, `openpyxl`/`pandas`) + PaddleOCR text detection/recognition + PP-StructureV3 layout/table extraction preserving page boundaries & bounding boxes.
  4. **Normalization:** Canonical `NormalizedDocument` JSON (`metadata`, `pages[]` with `page_number`, `blocks[]` (`heading`, `paragraph`, `table`, `ocr_text`), `coordinates`, `confidence`, `warnings[]`, structured `tables[]`).
  5. **Quality Validation:** Empty-page / low-confidence OCR / malformed-output / duplicate-block detection; record explicit warnings and enable one-click Reprocess.
  6. **Chunking & Indexing:** Structure-aware chunking preserving `document_id`, `filename`, `page_number`, `section_heading`, `table_context`, `chunk_index`; persist in SQLite `document_chunks` + SQLite **FTS5** full-text index (plus real Ollama vector embeddings when an embedding model is configured — clearly labeled as SQLite FTS5 lexical or real neural vector retrieval, **replacing** fake SHA-256 pseudo-vectors!).
  7. **AI Integration:** Document selector in AI Console + `@document`/explicit document attachment & scoped retrieval (`POST /api/v1/platform/chat/stream`), injecting top-k ranked chunks within token budget with mandatory page/document citations and clean index deletion on document delete.
  8. **Reports:** Generate reproducible `Document Extraction Summary`, `Page Results`, `Table CSV/Markdown/JSON Exports`, and `Data Quality / Diagnostic Report` downloadable via `/api/v1/documents/{id}/export?format=json|md|csv|pdf`.
- **Job Management:** Persistent `DocumentJob` table surviving restarts cleanly, real stage progress updates (no synthetic percentages), cancellation token support, retry/reprocess, failure diagnostics, and full deletion cleanup.

---

## 8. Data Dock, AutoML, Explainability, Reports, Knowledge Graph & Application Console

- **Data Dock:** Fix Dropzone types (`.csv,.tsv,.xlsx,.json,.jsonl,.ndjson,.parquet`), allow UTF-8 + Latin-1 CSVs, add live dataset list/switch/preview (first 100 rows & column stats), column typing, real IQR outlier computation, target column selector, dataset versioning snapshots & rollback, and safe delete.
- **AutoML & XAI (`core/automl/*`):** Fix `automl/run` crash (`selected_algorithm_ids`, `filepath`, persist to `PipelineStage`), eliminate preprocessing leakage (fit encoders/imputers inside fold/split), run real `StratifiedKFold`/`KFold`/`TimeSeriesSplit` cross-validation reporting real `cv_mean`/`cv_std`, persist best trained pipeline artifact (`<AGENTIX_DATA_DIR>/models/automl/`), implement genuine `POST /api/v1/platform/predict` scoring on loaded model artifacts, integrate real `shap` explanations (`TreeExplainer` / `LinearExplainer` / bounded background permutation/kernel) or transparently label exact native/permutation importance fallback — zero fabricated metrics anywhere.
- **Executive Reports:** Real `reportlab` PDF + JSON/Markdown/CSV export endpoint (`GET /api/v1/platform/reports/export`), removing fake `alert(...)` and `'0.9420'` fallback.
- **Knowledge Graph & Activity History:** Fix `fetchHistory()` array mismatch & timestamps; add `/api/v1/platform/knowledge-graph` linking real datasets, ingested documents, workflows, AutoML models, and reports persisted in SQLite.
- **Application Console & Operational Diagnostics:** Upgrade Overview, Settings Storage/DB tab, and Admin Console views into a genuine live Application Console backed by `/api/v1/system/diagnostics` (backend PID/uptime, active provider & model, Ollama status, PaddleOCR readiness, active queue/jobs, real SQLite file/disk usage, OS Keychain status, redacted diagnostic log stream + safe log bundle export).

---

## 9. Persistence, Backup/Restore, Security & Cross-Platform Release Engineering

- **SQLite Persistence & Recovery (`core/repositories/database.py`, `core/system/backup.py`):**
  - Clean additive schema migrations + startup integrity check (`PRAGMA integrity_check`).
  - Export/create timestamped database + metadata backup archive (explicitly excluding OS Keychain secrets) and safe restore + database verification endpoint.
  - Safe upgrade behavior preserving `<AppData>/Agentix/` across macOS & Windows app updates and uninstallation.
- **Cross-Platform Packaging & Verification:**
  - **macOS (`release/macos/Agentix.dmg`):** Built locally via PyInstaller sidecar + Next.js static export + Tauri 2 on Apple Silicon ARM64, signed (`codesign --deep` / ad-hoc when Developer ID secrets unavailable, clearly labeled), verified via real `.app` launch, process inspection (zero orphan Python PIDs on quit), persistence check, and `.dmg` mount verification.
  - **Windows (`release/windows/Agentix.msi`):** Reproducible `scripts/build-windows.ps1` + native `windows-latest` CI workflow in `.github/workflows/build-desktop.yml`; trigger and collect/verify GitHub Actions Windows build when pushed/triggered, or explicitly label any step unexecuted on a live Windows host per Section 15 rules.
