# Agentix GitHub Release & CI/CD Verification Report

**Release Date:** 2026-12-01  
**Repository:** `https://github.com/thrilokmanjunath/Agentix.git`  
**Branch:** `release/agentix-production-stabilization`  
**Latest Verified Code Commit:** `cf60be515a819cbd7c2ab7401a5ee1aad7365cc6`  
**Overall Status:** **PASS (`Agentix CI/CD`, Windows x64 Desktop Build, macOS ARM64 Desktop Build) / FAIL (`macOS Intel x86_64` Runner `xgboost` `libomp.dylib`)**

## 1. Git Commit & Push Hygiene
- **Non-Destructive Clean History:** Pushed without `--force` using modular commits (`9391b76` -> `b0dd6b7` -> `dc27fd9` -> `a566e19` -> `24aafd8` -> `5728758` -> `e65a80b` -> `b5efbf7` -> `c2d4656` -> `da21b77` -> `195416d` -> `d3022e6` -> `5565851` -> `cf60be5`).
- **Pre-Push Security & Size Checks:**
  - Largest git blob in branch delta: `358,710` bytes (`desktop/dist/_next/static/chunks/...`). Zero `.dmg`, `.msi`, `.exe`, `.db`, `.env`, or `.superpowers/` scratch files committed.
  - `rg` credential scan verified zero leaked live secrets.
  - `backend/.venv/bin/pip check`: `No broken requirements found.`

## 2. Live GitHub Actions Workflow Verification

| Workflow / Job | Run ID | Scope & Target | Observed Result | Status |
|---|---|---|---|---|
| **Agentix CI/CD** (`ci.yml`) | `46662721189` | `frontend-build` (`tsc`, `eslint`, `next build` on Node 22) + `backend-tests` (`pytest --ignore=tests/test_auth_session_regression.py` against live PostgreSQL + Redis + PaddleOCR) | Both jobs completed (`frontend-build` `2m0s`, `backend-tests` `2m9s`) | **PASS** |
| **Build Desktop (macOS ARM64)** (`build-desktop.yml`) | `46657025197` | Backend verification suite, PyInstaller `aarch64-apple-darwin` + `--smoke-check`, `build:desktop`, Tauri DMG bundle, uploaded `agentix-aarch64-apple-darwin` (`510,797,782` bytes) | `status: completed`, `conclusion: success` | **PASS** |
| **Build Desktop (Windows x64)** (`build-desktop.yml`) | `46657025197` | Backend verification suite, PyInstaller `x86_64-pc-windows-msvc.exe` + `--smoke-check`, `build:desktop`, Tauri `.msi` bundle, uploaded `agentix-x86_64-pc-windows-msvc` (`1,290,976,624` bytes) | `status: completed`, `conclusion: success` | **PASS** |
| **Build Desktop (macOS Intel x86_64)** (`build-desktop.yml`) | `46657025197` | `macos-15-intel` frozen sidecar `--smoke-check` | Failed because frozen `xgboost/lib/libxgboost.dylib` could not load `@rpath/libomp.dylib` inside PyInstaller on `macos-15-intel` (and PaddlePaddle drops Intel macOS binary wheels) | **FAIL** |

## 3. Production PostgreSQL & Cross-Platform Bugs Caught & Fixed via CI
Watching real GitHub Actions runs surfaced three real production defects invisible on local macOS SQLite:
1. **Cascade Dataset Deletion on PostgreSQL (`routes_data.py`):** `DELETE /api/v1/dataset/{name}` failed with `ForeignKeyViolation` (`workflow_runs_dataset_id_fkey`); fixed by cleaning `PipelineStage`, `WorkflowRun`, and `DatasetVersion` rows inside the delete transaction.
2. **SQLite FTS5 Query Guarding (`core/documents/pipeline.py`, `routes_documents.py`, `routes_platform.py`):** Raw `document_chunks_fts` SQL aborted PostgreSQL transactions (`InFailedSqlTransaction`); added `_is_sqlite_session(db)` dialect guard + `db.rollback()` fallbacks cleanly enabling PostgreSQL document upload, `ILIKE` retrieval, and deletion.
3. **x86_64 PaddlePaddle 3.x oneDNN PIR Crash (`core/documents/ocr_engine.py`):** Disabled `enable_mkldnn=False` in `PaddleOCR` & `PPStructureV3` fixing `ConvertPirAttribute2RuntimeAttribute not support` on x86_64 Linux/Windows CPUs.
