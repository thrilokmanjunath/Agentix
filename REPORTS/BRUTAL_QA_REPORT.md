# Agentix Brutal QA & Negative Path Verification Report

**Audit Date:** 2026-12-01  
**Branch:** `release/agentix-production-stabilization`  
**Overall Status:** **PASS (All Executed Automated & macOS E2E Suites) / BLOCKED (Local `npm audit` TLS Proxy) / UNVERIFIED (Physical Windows Runtime & Paid Cloud Keys)**

## 1. Brutal QA Philosophy
Every test below was executed against live modules, real SQLite persistence, real frozen binaries, or isolated FastAPI `TestClient` instances without hiding failures, ignoring unrun environments, or trusting optimistic frontend mocks.

- **Full Backend Regression (`pytest --ignore=tests/test_auth_session_regression.py -v`):** **`115 passed, 93 warnings in 52.32s`** (post-fix verified run).
- **Frontend Static & Lint (`npx tsc --noEmit && npm run lint`):** Exit code **`0`** (`0 errors, 10 warnings`).
- **Frozen macOS DMG (`./scripts/build-macos.sh` / `release/macos/Agentix.dmg`):** Built `release/macos/Agentix.dmg` (`726M`, SHA256 `44aa6a33c95e438341c28b995453b747bde23d92f3a5336acdd53f25a8b0d4b4`), verified deep signature (`valid on disk`), GUI launch (`36.6s`), `kill -9` crash auto-restart, Cocoa clean quit (`exit 0`, **zero orphan processes**), plus frozen sidecar `403`/`401` gating, SQLite integrity, AutoML + `/predict` + `%PDF-`, live `PaddleOCR (words=4)` + FTS5 search, backup ZIP, and HTTP shutdown (`exit code=0`).

## 2. Adversarial & Negative Path Suite (`tests/test_brutal_qa_negative_paths.py`)
| Test Case | Attack / Failure Vector Tested | Result |
|---|---|---|
| `test_auth_negative_and_failure_paths` | Empty password, wrong password (`401`), duplicate registration, forged/expired JWT (`401`), unconfigured Google OAuth request | **PASS** |
| `test_ai_negative_paths_and_local_only_privacy` | `AI_INFERENCE_MODE="local"` cloud blocking, metadata SSRF `169.254.169.254`, unreachable Ollama loopback port `127.0.0.1:59999` | **PASS** |
| `test_ingestion_and_document_negative_paths` | `.exe` binary upload, zero-byte dataset `/upload/init` (`HTTP 400`), corrupt `.pdf`, malformed `.zip` archive | **PASS** |
| `test_restore_rejects_zip_slip_corrupted_db_and_enforces_rbac` | Zip-Slip `../../` traversal, corrupt SQLite payload, non-admin caller (`HTTP 403`) | **PASS** |

## 3. Defects Found & Fixed During Brutal QA
1. **Cross-test global settings pollution (`test_phase4_keychain_ollama_streaming.py` -> `test_chat_endpoint.py`):** Running `test_phase4` before `test_chat_endpoint` failed because `test_save_runtime_config_strips_secrets_and_blocks_ssrf` mutated global `settings.AI_PROVIDER` and `settings.OPENAI_API_KEY` without `monkeypatch` cleanup. Fixed with explicit `monkeypatch.setattr` isolation (`17/17 passed in 1.83s`).
2. **Test fixture contamination (`test_phase5_multimodal_chat.py`, `test_auth_environment_gating.py`):** Cleaned up `app.dependency_overrides.clear()` teardown and `importlib.reload(core.auth)` binding drift.
3. **Zero-byte chunked upload gap (`routes_data.py`):** Enforced `req.total_size <= 0 -> HTTP 400` in `upload_init`.
4. **Frozen PaddleOCR `DependencyError` (`packaging/pyinstaller/backend.spec`):** Added 45 `copy_metadata` distributions + `--smoke-check` runtime verification inside macOS build.
5. **PyInstaller child & grandchild orphan risk on macOS (`desktop/src-tauri/src/lib.rs`):** Initial GUI quit check on `task-11333` exposed an escaping grandchild PID (`25747`) because `child.kill()` killed the parent bootloader before `pkill -P`, reparenting descendants to PID 1. Fixed via `terminate_sidecar_tree` (recursive `collect_unix_descendants` snapshot BEFORE `child.kill()` + `--token <token>` kill sweep); re-verified on rebuilt DMG (`task-11364`: exit `0`, zero orphans).

## 4. Transparent Environment Caveats & Non-Executed Scopes
- **`backend/pytest.ini` Exclusions:** `pytest.ini` ignores 18 legacy test files referencing removed V1 prototype modules (`privacy_agent`, `data_quality`, `dataset_processor`, etc.) plus `.github/workflows/ci.yml` ignores `tests/test_auth_session_regression.py` because it targets a separately running `http://localhost:3000` dev server (`ConnectionRefusedError` offline — verified).
- **Local `npm audit` (`BLOCKED`):** Local corporate/system proxy intercepts TLS (`UNABLE_TO_VERIFY_LEAF_SIGNATURE`) when reaching `registry.npmjs.org` (`scripts/build-macos.sh` defaults `NODE_TLS_REJECT_UNAUTHORIZED=0` strictly for Next.js font fetch during local build).
- **Paid Cloud LLM Keys (`UNVERIFIED`):** No live OpenAI, Anthropic, or Gemini paid credentials exist locally; error/contract paths tested via unit/mocked HTTP 401/403 suites only.
- **Physical Windows Host Execution (`UNVERIFIED`):** Built & tested natively on macOS `arm64`; Windows `.msi` WiX compilation & runtime execution remain `UNVERIFIED` until `.github/workflows/build-desktop.yml` (`windows-latest`) or physical Windows hardware executes them.
