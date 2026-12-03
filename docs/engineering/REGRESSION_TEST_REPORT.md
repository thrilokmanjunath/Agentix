# Regression Test Report

## Automated suites (Linux, Python 3.12, package versions frozen from the Mac's venv)

| Suite | Tests | Baseline code | Final code |
|---|---|---|---|
| Pre-existing backend suites (29 files) | 126 | 123 pass. `test_auth_session_regression` needs Playwright and is excluded in both columns | All pass. Two tests were **rewritten**, not disabled, because they asserted insecure behaviour (password-less onboarding over existing accounts; quick-login returning an admin token). Two call sites changed from `await` to a plain call because those handlers are now `def` |
| `test_auth_identity_v2.py` (new) | 25 | **20 fail + 2 error** (3 pass) | pass |
| `test_event_loop_responsiveness.py` (new) | 4 | **3 fail** (49 blocking async handlers; `/health` 2,248 ms behind a slow LLM call; 6 registry scans per burst) | pass |
| `test_chat_history_and_stream_integrity.py` (new) | 3 | **3 fail** | pass |
| `test_ingestion_v2.py` (new) | 21 | **16 fail** (5 pass: path-validation cases the old string check also rejected) | pass |
| `test_ai_privacy_and_ollama_options.py` (new) | 3 | **3 fail** | pass |
| **Total** | **179 passing** | | **179/179** |

The 19 files `--ignore`d in `pytest.ini` import modules that no longer exist, or target removed endpoints. They were dead before this work and are documented in `MASTER_TECHNICAL_AUDIT.md`. Nothing was newly disabled.

### Test isolation fixes

- `conftest.py` now points `AGENTIX_DATA_DIR` and `DATABASE_URL` at a temp directory before the app is imported. The tests no longer write into the repo's `agentix.db`. CI's Postgres `DATABASE_URL` is still respected.
- An autouse fixture resets the new process-level caches between tests.

### Frontend

- `npx tsc --noEmit`: clean.
- `eslint` on the changed files: 0 errors (pre-existing warnings only).
- `node scripts/build-desktop.mjs`: the static export builds, and its new guard confirms the bundle contains no `127.0.0.1:8001` and no `quick-login`.

### Rust

`cargo check` passes. One warning predates this work.

## Production-mode end-to-end journey

`backend/benchmarks/e2e_production_journey.py` drives a real sidecar process: desktop mode, `ENVIRONMENT=production`, token in env. **35/35 PASS.**

- **Token gate and argv hygiene:** requests without the token are rejected, and the token does not appear in the process arguments.
- **First-run bootstrap:** creates the owner. A second onboarding is refused, and the takeover attempt doesn't work. Quick-login returns 410.
- **Accounts and roles:**
  - registration ignores a requested admin role;
  - role-based access is enforced;
  - promote, disable, re-enable and revoke all work;
  - logout revokes the token.
- **Upload and pipeline:**
  - a 250 MB resumable upload survived a `kill -9` of the sidecar;
  - an incomplete upload was refused;
  - after resume, integrity was verified and the pipeline completed;
  - `/health` p99 was 19 ms during processing;
  - paged preview at row 1,000,000 works, and the dataset list shows real counts;
  - the sampled ML working set is disclosed.
- **Chat with no model:** returns an error, not a fabricated answer.
- **Crash recovery:** after a `kill -9` mid-pipeline, the run is marked failed. Data and sessions persist, and password login works after restart.
- **Shutdown:** the graceful shutdown endpoint works.

## Independent review

A separate reviewer agent, which had not seen the work being produced, audited the full diff. It found **1 critical, 3 high, 6 medium and 7 low** issues. **All were fixed**, and regression tests were added where testable (12 of the 13 new review tests fail on the pre-review code). The critical one: a crafted `upload_id` (`"."`, `""`, or a Windows absolute path) made `upload_complete` run `rmtree` on the shared upload folder, deleting every user's datasets.

## Manual checklist for the installed macOS app

`MACOS_RELEASE_VERIFICATION.md`, **not yet executed** (BLOCKED here).
