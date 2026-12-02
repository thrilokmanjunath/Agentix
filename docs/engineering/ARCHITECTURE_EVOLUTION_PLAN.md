# Agentix — Architecture Evolution Plan

Principle: **modular monolith, evidence-first, no rewrite.** Agentix stays one sidecar process with one SQLite metadata DB and file-backed analytical storage. Nothing in the audit justifies microservices or extra processes. Every change keeps existing API response shapes (new fields are additive) and the Warm Alabaster / black-and-white identity.

Work is done on branch `engineering/production-hardening`, one commit per phase, each gated by tests + measurements. Order is by user impact × risk.

## Phase C — Identity & security repair (P0)

| Step | Change | Acceptance test |
|---|---|---|
| C1 | Desktop build never ships a dev backend URL: `build-desktop.mjs` stages without `.env*`; `getClientBackendBase()` ignores `NEXT_PUBLIC_API_URL` inside Tauri and fails visibly if the sidecar port is unknown | unit check: built desktop chunks contain no `127.0.0.1:8001`; frontend `tsc` passes |
| C2 | Role model `owner > admin > user` (+ internal `guest`), single `require_role()` dependency | admin routes 403 for user, 200 for admin/owner |
| C3 | Secure first-run bootstrap: onboarding allowed only while no real user exists (transactional check), creates the **owner**, requires a password ≥ 8 chars, never overwrites an existing account → 409 after first run | tests 1–2 in §Tests |
| C4 | Quick-login: only re-opens the session of the user whose valid refresh JWT is presented (no passwordless admin) — removed as a credential-free path | quick-login without a credential → 401 |
| C5 | JWTs carry `sid`; `get_current_user` rejects revoked/expired sessions; logout/revoke/password-change take effect immediately; no user creation from token claims | revoked token → 401; unknown `sub` → 401, no row created |
| C6 | Account management: list users, change role (owner protected), disable/enable, admin password reset, self password change (requires current), session list/revoke | dedicated pytest module |
| C7 | Admin guard on AI policy/keys and diagnostics | user → 403 |
| C8 | Data-preserving migration: DB backup before migrating; promote oldest active admin (else oldest real user) to owner; deactivate `default-user`; idempotent | migration test on a copy of the real schema |
| C9 | Desktop/frozen mode never falls back to the hard-coded JWT secret | forged-token test |
| C10 | Web-only NextAuth hardening: remove hard-coded demo admin passwords; verify `verifiedToken` | code review + tsc (web build not runnable here) |

Not done by me (owner action): rotate the secrets present in `frontend/.env.production.local` and the Neon DB password.

## Phase D — Runtime responsiveness (P1)

| Step | Change | Acceptance |
|---|---|---|
| D1 | Every `async def` handler that does sync I/O/CPU → plain `def` (threadpool) or `await asyncio.to_thread` | regression test: `/health` p99 < 200 ms while a mocked 3 s LLM call / AutoML run is in flight (baseline: blocked for the full call) |
| D2 | `/ai/status`: server-side single-flight + short TTL cache; frontend shared poll (30 s, focus throttled) | N concurrent calls → 1 registry scan; idle request count per 10 min reduced |
| D3 | Chat streaming: batch tokens per animation frame; memoized message rows; `behavior:'auto'` scroll while streaming | commits per answer reduced (React profiler, manual) |
| D4 | Skip OTel instrumentation when telemetry disabled; CORS `max_age=600`; drop `/health` info log | per-request latency microbench |
| D5 | Sidecar launch: (a) safe now — stale `_MEI*` sweep at startup, graceful SIGTERM window; (b) **onedir build mode** behind `AGENTIX_PYI_MODE=onedir`, default unchanged until measured on the Mac | `scripts/bench/macos_startup_probe.sh` cold/warm, onefile vs onedir — **UNVERIFIED** until run on macOS |
| D6 | Model discovery cached (tags-only, 10 s) on chat path; never auto-spawn `ollama serve` from a request | chat path makes 0 discovery calls on warm cache |

## Phase E/F — Data scalability & algorithms (P2)

Target data path (see DATA_SCALABILITY_PLAN.md):

```
chunks ──► single preallocated .part (offset writes, per-chunk sha256)
        ──► /complete verifies chunk set + size (+ optional whole-file sha256) ──► atomic rename to datasets/<id>/raw.<ext>
        ──► bounded job executor (1 heavy job at a time)
        ──► streaming convert to canonical Parquet (pyarrow streaming CSV reader; bounded RAM)
        ──► single-pass profile from Parquet (Arrow compute / DuckDB if bundled)
        ──► ML stages read Parquet columns; training on a capped stratified sample
preview ──► Parquet row-group slicing: LIMIT/OFFSET without reading the file
```

| Step | Change | Acceptance |
|---|---|---|
| E1 | Limits move to `Settings` (`AGENTIX_MAX_UPLOAD_GB`, default 10 GB) and are gated by **free disk** (need ≥ 2.5× file size) — the ceiling is lifted *only together with* E2–E5 | init rejects when disk insufficient |
| E2 | Upload v2 (additive): offset writes into one `.part`, chunk set/size verification at `/complete`, optional per-chunk sha256, `GET /upload/{id}/status` for resume, TTL sweeper | fault-injection tests: missing chunk rejected, corrupted chunk rejected, resume after interruption |
| E3 | Parser streams CSV/TSV → Parquet in bounded batches; vectorized (Arrow) sanitize; JSONL streamed | peak RSS bounded vs file size (benchmark 100 MB → 5 GB) |
| E4 | Profiling reads Parquet (not the raw CSV) in one pass; duplicate detection via row hashing | profile results equal on small fixtures; time/RSS benchmark |
| E5 | Preview: Parquet metadata for counts, row-group slicing for rows, `offset` param, reads raw-canonical Parquet | preview < 200 ms on multi-GB dataset |
| E6 | Bounded job executor + persistent state (existing tables), cancellation flag, startup reaper unchanged | two concurrent uploads queue instead of doubling RAM |
| E7 | Indexes + `PRAGMA foreign_keys=ON` (+ verification that existing rows satisfy FKs before enabling) | `EXPLAIN QUERY PLAN` uses indexes |
| E8 | Persist `rows/columns/size_bytes` | list endpoint shows real counts |
| E9 | AutoML row cap (configurable, default 200k, stratified) and `n_jobs = max(1, cpu-2)` | training time bounded on 1 GB tier |

## Phase G/H — AI & document intelligence (P3)

I1 history ordering · I2 regenerate duplication · I3 error event instead of placeholder · I4 local-only policy enforcement (picker can't flip global policy; no cloud discovery in local mode; cloud fallback admin-only) · I5 `keep_alive` + `num_ctx` · I6 OCR predict lock, bounded doc ingestion queue, streamed doc upload with cap · I7 FTS filtered by selected docs + `ORDER BY rank`; stop unbounded per-chat RAG growth · I8 per-run DB session.

## Phase I–K — Verification & release

* Fix test isolation (temp DB per session; admin override only where requested); add new suites; full suite green on Linux.
* Re-run benchmarks, write before/after reports.
* Extend `--smoke-check` to import `core.api.main`.
* Independent code review by a separate reviewer agent that has not seen the implementation.
* **macOS DMG rebuild: BLOCKED in this environment** (requires macOS toolchain, signing identity, notarization). Provide exact commands + verification checklist for the owner.
* **Windows: UNVERIFIED** (no Windows host). Spec changes keep the onefile default so `build_backend.bat` is unaffected.

## Risks & mitigations

| Risk | Mitigation |
|---|---|
| Auth changes lock out the existing user | migration promotes an owner from existing rows; backup first; password-reset path documented |
| `def` handlers exhaust the 40-token threadpool under long LLM calls | dedicated bounded executor for LLM/AutoML |
| Streaming parser changes dtypes vs pandas | equivalence tests on fixtures; keep pandas path for non-CSV formats |
| Onedir changes signing/notarization layout | opt-in flag, default unchanged until measured on Mac |
