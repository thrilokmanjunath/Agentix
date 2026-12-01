# Agentix External AI API Provider Test Report

**Audit Date:** 2026-12-01  
**Branch:** `release/agentix-production-stabilization`  
**Overall Status:** **PASS (Contract, Keychain & Failure Modes) / UNVERIFIED (Live Paid Cloud Completions)**

## 1. Automated & Isolated Verification
Verified inside `test_ai_integration.py`, `test_phase4_keychain_ollama_streaming.py` (`17 passed in 1.83s` group run), `test_phase2_desktop_auth_keychain.py` (`21 passed in 3.18s` group run), and `test_brutal_qa_negative_paths.py` (`36 passed in 42.02s` group run):

| Capability / Edge Case | Method | Observed Result | Status |
|---|---|---|---|
| Keychain / encrypted vault credential storage & masking | `test_credential_store_vault_and_plaintext_migration`, `test_runtime_ai_config_persistence_masks_keys` | Plaintext keys migrated into vault, masked (`sk-t...1234`), stripped from JSON & backups | **PASS** |
| Masked sentinel protection (`"..."`) | `test_runtime_ai_config_persistence_masks_keys` | Saving `"AIzaSy...5678"` does not overwrite real secret | **PASS** |
| Cloud HTTP `401` / invalid API key propagation | `test_cloud_discovery_propagates_401_error` | Propagates `auth_error=True`, `valid=False`, `status="invalid_key"` instead of `connected` | **PASS** |
| Cloud provider routing under `auto` mode | `test_model_selection_for_available_api_key` | Selects configured cloud model when permitted; blocked under `local` mode | **PASS** |
| Removal of unverified/fake model IDs | `frontend/src/app/(app)/settings/page.tsx` inspect | Fake `gemini-3.5` / `gemini-3.8` static dropdown entries removed | **PASS** |
| Live external OpenAI / Anthropic / Gemini API inference | Real API calls using funded external keys | No live paid OpenAI/Anthropic/Gemini keys provisioned in local environment | **UNVERIFIED / BLOCKED (Missing Keys)** |
