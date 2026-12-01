# Agentix Local LLM Integration Test Report

**Audit Date:** 2026-12-01  
**Branch:** `release/agentix-production-stabilization`  
**Local Runtime Tested:** Ollama (`http://127.0.0.1:11434`) on Apple Silicon  
**Overall Status:** **PASS**

## 1. Live Hardware & Ollama Runtime Evidence
Verified directly against local Ollama daemon (`127.0.0.1:11434`):
- `test_provider_connection('ollama')`: `{'status': 'connected', 'latency_ms': 9, 'models': ['researcher-m4:latest', 'qwen2.5:3b']}` (**PASS**)
- `ModelRegistry.inspect_ollama_model('qwen2.5:3b')`: `supports_vision: False`, `parameter_size: '3.1B'`, `quantization: 'Q4_K_M'`, `context_length: 32768` (**PASS**)
- `llm_service.generate(...)` live inference: returned `'AGENTIX_OLLAMA_LIVE_OK'` (**PASS**)
- `llm_service.stream_generate(...)` live streaming: streamed `'STREAM_OK'` (`latency_ms: 114.0`) (**PASS**)
- `ModelRegistry.get_running_ollama_models()`: reported `size_vram_mb: 1995.9` (**PASS**)

## 2. Automated Test Suite Evidence
Executed inside `backend/` alongside AI & Chat suite:
```bash
cd backend && PYTHONPATH=. .venv/bin/pytest \
  tests/test_phase4_keychain_ollama_streaming.py \
  tests/test_ai_integration.py \
  tests/test_phase5_multimodal_chat.py \
  tests/test_chat_endpoint.py \
  tests/test_conversation_management.py -v
```
**Observed Result:** **`17 passed, 33 warnings in 1.83s`**

Negative & SSRF test suite (`tests/test_brutal_qa_negative_paths.py::test_ai_negative_paths_and_local_only_privacy`): **PASS**.

## 3. Verification Matrix

| Scenario | Evidence | Status |
|---|---|---|
| Live Ollama model discovery (`/api/tags`) | Discovered `researcher-m4:latest`, `qwen2.5:3b` (`9ms`) | **PASS** |
| Live Ollama `/api/show` capability inspection | Detected `supports_vision=False`, `Q4_K_M`, `32768` context | **PASS** |
| Live Ollama synchronous & streaming completions | Real inference + token stream verified (`114.0ms`) | **PASS** |
| Offline Ollama manifest fallback discovery | `test_installed_local_manifests_appear_in_registry_when_daemon_offline` | **PASS** |
| Apple Silicon Metal RAM sizing guidance | `test_hardware_memory_recommendations` | **PASS** |
| SSRF endpoint guard (`169.254.169.254`, external host) | `test_validate_local_endpoint_blocks_ssrf`, `test_save_runtime_config_strips_secrets_and_blocks_ssrf` | **PASS** |
| Unreachable local port failure (`http://127.0.0.1:59999`) | Clean `LLMUnavailableError` via `test_ai_negative_paths_and_local_only_privacy` | **PASS** |
| Institutional `AI_INFERENCE_MODE="local"` cloud block | `test_local_only_mode_blocks_cloud_providers`, `test_sse_chat_stream_and_local_lock` | **PASS** |
| LM Studio daemon runtime | No local LM Studio daemon running on host | **UNVERIFIED** |

## 4. Isolation Defect Identified & Fixed During QA
- `test_phase4_keychain_ollama_streaming.py::test_save_runtime_config_strips_secrets_and_blocks_ssrf` mutated global `settings.AI_PROVIDER`, `settings.AI_INFERENCE_MODE`, `settings.OPENAI_API_KEY`, and `settings.OPENAI_MODEL` without `monkeypatch` restoration, causing subsequent `test_chat_endpoint.py` tests to route to `openai: gpt-4o-mini`. Fixed with explicit `monkeypatch.setattr` bindings; verified order-independent 17/17 pass.
