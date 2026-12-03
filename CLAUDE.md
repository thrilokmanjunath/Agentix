# Agentix — working conventions

Desktop AI & data-science platform: **Tauri v2 shell** (`desktop/src-tauri`, Rust) supervising a **PyInstaller FastAPI sidecar** (`backend/`, entry `desktop_entry.py`, app `core/api/main.py`) and a **static Next.js export** (`frontend/` → `desktop/dist`). Single process, SQLite metadata + Parquet files. Detailed docs: `docs/engineering/`.

## Commands
- Backend tests: `python -m pytest -q --ignore=backend/tests/test_auth_session_regression.py` (repo root; conftest isolates DB/data in a temp dir). Needs Python 3.12 venv from `backend/requirements.txt`.
- Run sidecar like the app does: `cd backend && AGENTIX_SESSION_TOKEN=dev python desktop_entry.py --port 8001 --data-dir /tmp/agx`
- Frozen-build check: `<binary> --smoke-check` (imports `core.api.main` in a throwaway data dir).
- Frontend: `cd frontend && npx tsc --noEmit && npm run lint`; desktop bundle: `npm run build:desktop` (strips `.env*`, fails if `127.0.0.1:8001` is baked in).
- Benchmarks: `backend/benchmarks/bench_startup.py`, `backend/benchmarks/bench_ingestion.py --protocol 2`; on the Mac: `scripts/bench/macos_startup_probe.sh`.
- Installers: `scripts/build-macos.sh`, `scripts/build-windows.ps1` (spec `packaging/pyinstaller/backend.spec` is shared by both — keep it cross-platform).

## Invariants (do not break)
- Branding: black-and-white logo only (`agentix-logo.svg` / `-white.svg`), default theme Warm Alabaster (`[data-theme="alabaster"]`). Never replace existing modules/navigation with a new dashboard.
- Desktop frontend talks **only** to its sidecar port; never to a configured/dev URL.
- Every desktop request carries `X-Agentix-Token`; the token is passed via env (`AGENTIX_SESSION_TOKEN`), never argv.
- Identity: roles `owner > admin > user`. Onboarding is first-run only; no password-less login; tokens carry `sid` and are revocable. Never seed or ship default admin credentials. Never reset the DB to fix auth — use `core/auth/identity_migration.py` (backs up first).
- No `async def` route may do blocking work (enforced by `tests/test_event_loop_responsiveness.py`): use `def` or `asyncio.to_thread`.
- Large data: never load whole datasets into RAM or JSON; stream via `core/engines/columnar.py`; preview is paged; ML stages use the capped working set (`AGENTIX_ML_MAX_ROWS`).
- Local-only inference mode must never contact cloud providers. Failed generations surface as errors, never placeholder answers.
- Resolve paths only through `core.paths`; return 501/errors rather than fabricated success.
- Before claiming a perf improvement, record before/after numbers in `docs/engineering/`.
