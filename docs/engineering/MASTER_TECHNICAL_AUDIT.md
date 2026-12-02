# Agentix — Master Technical Audit

Audit date: 2026-12-03 · Repo state: `main` @ `2cd4ab8` (v1.0.4) · Method: five independent read-only audits (desktop performance, identity/security, ingestion/DB, AI/OCR, architecture/QA) over a source snapshot, plus the real runtime log from the user's Mac (`logs/backend.log`, 5.6 MB, 70 min of WKWebView traffic) and the real DB schemas. Findings below were cross-checked against the code; file:line references are to the audited snapshot.

> **Measurement environment caveat.** All measurements in this programme are taken on a Linux VM (aarch64 on the user's Mac, and an x86_64 cloud workspace) running the backend from source. The native macOS bundle (Tauri + PyInstaller sidecar) cannot be executed from these environments. Anything that depends on the frozen macOS binary is marked **UNVERIFIED** until measured on the Mac with `scripts/bench/macos_startup_probe.sh`.

## 1. What the system actually is

| Layer | Reality (verified) | Prior docs claimed |
|---|---|---|
| Desktop shell | Tauri v2 (`desktop/src-tauri/src/lib.rs`), spawns sidecar, waits for `[AGENTIX_BACKEND_READY]` on stdout | "polls /health" (DESKTOP_ARCHITECTURE.md) |
| Sidecar | PyInstaller **onefile** 507 MB (`packaging/pyinstaller/backend.spec:249`, EXE with no COLLECT) | "onedir" |
| Backend | Single-process FastAPI/uvicorn, 7 routers, `routes_platform.py` = 2,649 lines / 57 endpoints | "thin routes, repositories, LangGraph brain" |
| Persistence | SQLite (WAL, `synchronous=NORMAL`), 18 tables, Parquet files under `temp/` | — |
| Jobs | Four ad-hoc mechanisms (BackgroundTasks, raw threads, `to_thread`, ad-hoc pools); no durable queue; `rq`/`redis` unused | "durable job system" |
| Frontend | Next.js 15 static export + Zustand; NextAuth/Prisma present for the web build | — |
| Unused deps | langgraph, duckdb, polars, rq, cloudinary, google-generativeai, passlib, fakeredis | listed as core |

## 2. Findings ranked by user impact

### P0 — correctness / security (blocks "authentication works")

| # | Finding | Evidence | Root cause |
|---|---|---|---|
| A1 | **Shipped desktop app talks to a developer backend on :8001, not its own sidecar** | `frontend/.env`/`.env.local` set `NEXT_PUBLIC_API_URL=http://127.0.0.1:8001/api/v1`; `backendClient.ts:14-17` returns it before any desktop logic; string present in 3+ chunks of `desktop/dist`; log shows WKWebView UA (955/961 req) hitting uvicorn :8001 signed with a 29-byte fallback secret | `build-desktop.mjs` doesn't strip `.env*`; the desktop guard `isDesktopApp() && !base` can never fire because `base` is always non-empty |
| A2 | Login "fails"/accounts "disappear" | 55× 401 bursts then `register 400` (email exists) then re-register; **0** `/auth/login` calls in log | Consequence of A1: JWT signed by sidecar secret rejected by dev backend with different secret and different DB |
| A3 | Passwordless account takeover via `/auth/desktop/onboarding` | `routes_desktop.py:136-170` — no auth; existing email → password overwritten, JWT returned, 2FA bypassed | no first-run guard |
| A4 | Passwordless admin via quick-login | `routes_desktop.py:~230-270`, login page button "Continue as Local Desktop Operator" | design shortcut |
| A5 | No owner/admin model; registered users can never become admin; no user-management endpoints | `routes_auth.py:171` hard-codes `role="user"` | missing bootstrap |
| A6 | Logout/revocation ineffective; 7-day JWTs not bound to sessions | `routes_auth.py:129` random session hash; `auth/__init__.py:25` | — |
| A7 | Backend auto-creates users from any validly signed JWT claim incl. role | `auth/__init__.py:98-120` | — |
| A8 | Any user can change global AI policy / API keys | `routes_platform.py:2032, 2071, 2095` | missing admin guard |
| A9 | Web build: hard-coded demo admin passwords, unchecked `verifiedToken`, public fallback secrets | `auth.config.ts:83-123`, `core/auth/__init__.py:23` | web-only; secrets in `frontend/.env.production.local` (gitignored, on disk) must be **rotated by the owner** |

### P1 — the lag the user feels

| # | Finding | Evidence |
|---|---|---|
| L1 | **Event loop blocked by sync work inside `async def`** — one slow LLM call froze *every* endpoint for 50 s | log 15:18:57.077 → 15:19:47.5: insights/eda/xai/recommendations all end within 20 ms of each other; no request completes in between; 3 status polls missing then 6 arrive together. Offenders: `routes_platform.py` insights:800, chat:1188, automl/run:265-311, predict:392-417, profile:126, ai/config:2041, chat/stream prep:1451 (incl. PaddleOCR), ollama/pull:2134; `routes_jobs.py:10` |
| L2 | **Onefile sidecar extracts ~507 MB archive on every launch** (+ Gatekeeper scan of fresh dylibs at a new path each time; `_MEI*` dirs leak when parent is SIGKILLed 250 ms after SIGTERM, `lib.rs:397-454`) | spec:249; size of `desktop/src-tauri/bin/agentix-backend-aarch64-apple-darwin` = 507,362,160 B. Cold-start cost **UNVERIFIED** on macOS |
| L3 | `/ai/status` polled every 15 s + on every window focus + 5 components on mount; no single-flight; 1.0–1.6 s slow path each minute (Ollama /api/show per model, cloud discovery) | `layout.tsx:233-237`; 158 GETs, 53/177 gaps <1 s, up to 6 identical requests in 100 ms; 39 SLA breaches avg 1,242 ms |
| L4 | Chat streaming re-renders the 1,948-line console + every un-memoized `ReactMarkdown` on every token; stacked smooth scrolls | `agent-console/page.tsx:806-818, 417-423, 1385` |
| L5 | Per-request overhead: OTel instrumentation active even with NoOp exporter (7.7 internal spans/request), 5 middlewares, 30% of requests are CORS preflights (no `max_age`) | `telemetry.py:52`, `main.py:84-100` |
| L6 | Model discovery on every chat request; may spawn `ollama serve` and wait 3.5 s | `engines/execution.py:44-77`, `llm_service.py:197-245` |

### P2 — data scalability

| # | Finding | Evidence |
|---|---|---|
| D1 | The 500 MB ceiling is one hard-coded constant | `routes_data.py:33-34` (+ middleware 100 MB/request cap `security.py:186-191`, which chunking already satisfies) |
| D2 | Every post-upload stage reloads the whole dataset into pandas (2–8× per run); Profiling re-parses the raw CSV | `profiling_agent.py:36-37`; `pipeline_agents.py:85,151,193,258,421`; `engines/base.py:391-394` (`pd.concat` of "chunks") |
| D3 | Pure-Python per-cell sanitize run ~5× per pipeline | `engines/base.py:59-61, 98, 192` |
| D4 | Upload integrity gaps: `total_chunks` never checked, missing chunk silently corrupts file, no checksum, no resume, no disk check, no TTL cleanup | `routes_data.py:126-200` |
| D5 | Preview loads the whole dataset to show ≤100 rows, and shows the *feature-engineered* file | `routes_data.py:284-292`; 1,254 ms for 20 MB in log |
| D6 | No job concurrency bound, no cancel, ETA is a stub, poll returns all stage outputs | `routes_jobs.py:60-75`, `orchestrator.py` |
| D7 | Missing indexes (`pipeline_stages.run_id`, `workflow_runs.dataset_id/owner_id`, `datasets.owner_id`), `foreign_keys` pragma off so `ON DELETE CASCADE` never fires; N+1 in experiment runs | `db_schemas.txt`, `database.py:52-58`, `routes_platform.py:2495` |
| D8 | `Dataset.rows/columns/size_bytes` never written → UI shows "0 rows • 0 cols"; `DatasetVersion` never written | `routes_data.py:251` |
| D9 | AutoML trains on all rows with `n_jobs=-1` (competes with Ollama); 309 s TrainingAgent in log | `automl/registry.py`, log |

### P3 — AI / OCR correctness and efficiency

| # | Finding | Evidence |
|---|---|---|
| I1 | Chat sends the **oldest** 12 messages as history, not the latest | `routes_platform.py:1468-1473` |
| I2 | Regenerate duplicates the user turn | `routes_platform.py:1463-1493` |
| I3 | Empty/errored Ollama stream shown as "Analysis complete." (fabricated placeholder) | `llm_service.py:930-939`, `agent-console/page.tsx:824` |
| I4 | Local-only privacy leak: picking any cloud model persists `allow_cloud_fallback:true` globally; cloud discovery runs regardless of mode | `agent-console/page.tsx:319`, `llm_service.py:873-886`, `hardware/models.py:572-583` |
| I5 | No `keep_alive` / `num_ctx` sent to Ollama; ~13.5k-char prompts can be silently truncated | grep: none |
| I6 | PaddleOCR `predict` not serialized across threads; tables path OCRs twice; doc upload reads whole file in RAM, no cap; unbounded doc ingestion concurrency | `ocr_engine.py:27-50`, `routes_documents.py:99,116` |
| I7 | FTS chat retrieval unranked and not filtered to selected docs; RAG store grows per chat and is never queried; embeddings computed and never read | `routes_platform.py:1338-1343, 1067`, `rag/store.py:82` |
| I8 | Module-level `PipelineOrchestrator()` shares one SQLAlchemy Session across threads | `routes_platform.py:49`, `orchestrator.py:69,215` |

## 3. QA baseline

* 29 active backend test files / 126 tests; **123 pass in 17 s** on Linux (`test_auth_session_regression.py` needs Playwright and was excluded).
* 19 files are `--ignore`d in `pytest.ini`: 17 import deleted modules, 1 targets removed endpoints, 1 is a script. They are **dead, not hidden failures**.
* `conftest.py` overrides `get_current_user` with an **admin** for most tests and shares the repo's `agentix.db` → authorization is largely untested, tests are not isolated.
* `--smoke-check` never imports `core.api.main`, so a frozen binary missing an app import still passes CI.
* No frontend unit tests.

## 4. Things verified as *not* broken (ruled out)

passlib/bcrypt incompatibility (passlib unused; bcrypt called directly) · JWT secret regenerated per launch (it is persisted, 0600) · schema drift on existing DBs (auto column migration runs at startup) · SQLite already in WAL · OCR is lazily initialised (not at startup) · SHAP is bounded to 100 rows.
