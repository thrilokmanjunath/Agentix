# Agentix AutoML, XAI, Reporting, Knowledge Graph & Backup Test Report

**Audit Date:** 2026-12-01  
**Branch:** `release/agentix-production-stabilization`  
**Overall Status:** **PASS**

## 1. Automated Verification Evidence
Executed inside `backend/` inside `task-11195`:
- `tests/test_phase7_automl_reports_kg.py` (3/3 **PASS**)
- `tests/test_automl_engine.py` (15/15 **PASS**)
- `tests/test_report_agent.py` (1/1 **PASS**)
- `tests/test_phase8_backup_restore.py` (2/2 **PASS**)

**Subtotal across these 4 suites inside the 36-test group run:** **21 / 21 PASSED**.

## 2. Verified Capabilities & Repairs

| Feature / Fix | Evidence | Observed Result | Status |
|---|---|---|---|
| 32-algorithm registry & instantiation | `test_registry_has_32_algorithms`, `task_distribution`, `algorithm_instantiation` | All 32 algorithms instantiate across classification, regression, clustering | **PASS** |
| Leak-free CV preprocessing & encoding | `test_leak_free_preprocessor_prevents_leakage`, `test_leak_free_categorical_encoding_and_cv_shap` | Encoders fit strictly inside CV folds; real cross-validated SHAP values | **PASS** |
| Real IQR outlier computation | `test_profiling_real_outliers_count` | Non-fabricated real outlier counts persisted | **PASS** |
| End-to-end AutoML, `/predict`, PDF export, KG & dataset CRUD | `test_automl_run_predict_reports_export_kg_and_dataset_crud` + `verify_dmg.py` | Parquet presence validated; `.joblib` inference scores real rows; ReportLab exports `%PDF-` binary; KG graph schema accurate | **PASS** |
| ReportAgent honesty | `test_report_agent_does_not_fabricate_a_pdf` | No fabricated PDF bytes when generation cannot proceed | **PASS** |
| Atomic SQLite backup & Zip-Slip restore | `test_backup_excludes_keychain_secrets_and_restores_roundtrip`, `test_restore_rejects_zip_slip_corrupted_db_and_enforces_rbac` | Uses SQLite `.backup()` + WAL checkpoint, strips Keychain keys, rejects Zip-Slip/symlinks/corrupt DB, enforces admin RBAC | **PASS** |
| Frontend TypeScript verification | `cd frontend && npx tsc --noEmit` | Exit code `0`; `insights/page.tsx` wired to `/api/v1/platform/predict` and `settings/page.tsx` wired to `/integrity`, `/backup`, `/restore` | **PASS** |
