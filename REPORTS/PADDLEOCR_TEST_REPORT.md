# Agentix PaddleOCR & Document Intelligence Test Report

**Audit Date:** 2026-12-01  
**Branch:** `release/agentix-production-stabilization`  
**Overall Status:** **PASS**

## 1. Root Cause Fixed in Frozen Binary Packaging
- **Defect:** Inside PyInstaller `--onefile` macOS binaries, `paddlex.utils.deps` checks installed dependency metadata dynamically via `importlib.metadata.version(...)`, raising `DependencyError: A dependency error occurred during pipeline creation` when `.dist-info` metadata was omitted.
- **Fix Applied:**
  1. `packaging/pyinstaller/backend.spec`: Added `copy_metadata(...)` across runtime/OCR distributions plus submodules and shared libraries for `cv2`, `pypdfium2`, `paddleocr`, and `paddlex`, filtering `.tests` bloat.
  2. `backend/desktop_entry.py`: Added PyInstaller `--smoke-check` validation exercising `paddlex` / `paddleocr` metadata lookup before bundling.

## 2. Automated & Frozen DMG Runtime Verification

| Verification | Environment | Observed Result | Status |
|---|---|---|---|
| `test_multiformat_ingestion_search_qa_exports_and_cancel` (`test_phase6_document_pipeline.py`) | Local `.venv` (`task-11195`) | Multi-format ingestion, FTS5 search, QA, exports, and cancellation passed inside `36 passed in 42.02s` | **PASS** |
| `test_ingestion_and_document_negative_paths` (`test_brutal_qa_negative_paths.py`) | Local `.venv` (`task-11195`) | Corrupt PDF & malformed archive rejected cleanly without crash | **PASS** |
| `test_vision_and_text_only_ocr_fallback_routing` (`test_phase5_multimodal_chat.py`) | Local `.venv` | Text-only model automatically triggers PaddleOCR extraction into chat context | **PASS** |
| PyInstaller `--smoke-check` | `./scripts/build-macos.sh` `[2/5]` | Frozen binary passed metadata & runtime smoke check cleanly | **PASS** |
| Frozen DMG live OCR & FTS5 search (`verify_dmg.py`) | Mounted `Agentix.dmg` sidecar (`127.0.0.1`) | Real `PaddleOCR` extracted text (`words=4`) + SQLite FTS5 query (`count >= 1`) | **PASS** *(re-verified on final rebuilt DMG)* |
