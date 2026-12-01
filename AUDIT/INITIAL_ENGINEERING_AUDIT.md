# Agentix Initial Engineering Audit

**Audit Baseline Commit:** `91f93bd2f9d9f137b290d2fe9fe23fd536237df4` (`v1.0.1`)  
**Target Stabilization Branch:** `release/agentix-production-stabilization`  
**Remote Repository:** `https://github.com/thrilokmanjunath/Agentix.git`  
**Audit Date:** 2026-12-01  

---

## 1. Architecture Summary
Agentix combines three tiers across a unified repository:
1. **Desktop Native Shell (`desktop/`):** Rust + Tauri v2 (`tauri.conf.json` v1.0.0, identifier `com.agentix.desktop`) spawning the packaged Python backend sidecar (`externalBin: ["bin/agentix-backend"]`).
2. **Backend API & ML/OCR Engine (`backend/`):** Python 3.12 FastAPI + SQLAlchemy (`agentix.db` SQLite WAL on desktop; Postgres on server deployments), Auth/JWT + TOTP 2FA, AutoML (`scikit-learn`, `lightgbm`, `xgboost`, `catboost`, `shap`), Document Intelligence (`PaddleOCR 3.7.0`, `PyMuPDF`, `python-docx`, `python-pptx`, SQLite FTS5), and ReportLab PDF export.
3. **Web / Static Export Frontend (`frontend/`):** Next.js 15 (`15.5.19`) React 19 application supporting both Vercel SSR/NextAuth (`npm run build`) and Node-free Tauri static export (`npm run build:desktop` -> `desktop/dist`).

---

## 2. Baseline State & Observed Defects Before Stabilization

| Area | Observed Defect / Debt |
|---|---|
| **Desktop Shell (`desktop/dist`)** | `tauri.conf.json` bundled a static 1,018-line HTML placeholder (`desktop/dist/index.html`) instead of the actual Next.js Agentix application. `withGlobalTauri` was unset, `lib.rs` discarded `CommandChild`, lacked crash auto-restart, and relied on blocking `curl` shutdown. |
| **Frozen Sidecar Storage & Boot** | `desktop_entry.py` failed to isolate storage away from PyInstaller `_MEI` temp directories (`routes_data.py`, `routes_platform.py`, `llm_service.py` used `__file__`), `VerifyDesktopToken` lacked CORS headers on `403`, and eager top-level `pandas`/`numpy`/`sklearn` imports stalled macOS Gatekeeper cold boot beyond 120s. `paddlex` failed inside PyInstaller due to missing `.dist-info` metadata (`copy_metadata`). |
| **Security & Credentials** | `ai_runtime_config.json` stored an exposed plaintext 164-char `openai_api_key` on disk. No OS Keychain / Credential Manager abstraction existed. `/auth/google/verify` accepted unsigned `req.claims`, `rbac.require_permission` was a no-op stub returning `None`, and `/platform/mcp/execute` trusted caller-supplied `user_permissions`. |
| **Auth & Registration** | `UserCreate` schema mismatch blocked web registration (`name` vs `full_name`), unauthenticated desktop mode impersonated `admin@agentix.com`, and Google OAuth errors lacked non-OAuth guidance when unconfigured. |
| **Local & Cloud AI** | `llm_service.py` disabled streaming (`stream: False`), hardware detector missed Apple Silicon Metal/Unified Memory, curated catalogs listed nonexistent Gemini 3.x models, `401/403` invalid API keys returned green `configured: True`, and SSRF checks skipped persisted Ollama/custom URLs. |
| **Multimodal Chat & OCR** | `/agent-console` blocked image uploads (`.csv`..`.txt` filter only), dropped `attachedFile` locally, lacked SSE streaming/Stop/in-place Regenerate, had zero vision capability gating or OCR fallback, and had no `PaddleOCR` dependency or Document Intelligence pipeline. |
| **Data Dock, AutoML & Reports** | Data Dock dropzone blocked `.parquet`/`.tsv`/`.jsonl`, zero-byte datasets bypassed `/upload/init`, `ProfilingAgent` hardcoded `outliers: 0`, AutoML crashed on `dataset.file_path`/`user_selected_ids`, leaked features pre-split, skipped CV folds, had no `.joblib` artifact persistence or `/predict` inference, and Report Export fired `alert(...)` with hardcoded `'0.9420'`. |
| **CI/CD & Test Suite** | 6 baseline backend tests failed (`429` rate-limiter leakage across `TestClient`, direct async call bug), `.github/workflows/build-desktop.yml` discarded Next.js build instead of running `build:desktop`, and `release/agentix-production-stabilization` was absent from workflow triggers. |

---

## 3. Forensic Details Archive
For complete line-level baseline references (`AGX-AUD-001` through `AGX-AUD-031`), see [INITIAL_CODEBASE_AUDIT.md](INITIAL_CODEBASE_AUDIT.md) and [DEFECT_REGISTER.md](DEFECT_REGISTER.md).
