# Agentix macOS Desktop Release Report (`Agentix.dmg`)

**Release Date:** 2026-12-01  
**Branch:** `release/agentix-production-stabilization`  
**Platform:** macOS (`aarch64-apple-darwin` / Apple Silicon)  
**Artifact:** `release/macos/Agentix.dmg` (`726M`)  
**SHA-256 (`release/SHA256SUMS.txt`):** `44aa6a33c95e438341c28b995453b747bde23d92f3a5336acdd53f25a8b0d4b4  macos/Agentix.dmg`  
**Overall Status:** **PASS**

## 1. Build Pipeline & Packaging Architecture
- **Python Sidecar (`packaging/pyinstaller/backend.spec` -> `agentix-backend`, `485M`):**
  - Bundles FastAPI + Uvicorn + SQLAlchemy + AutoML (`scikit-learn`, `lightgbm`, `xgboost`, `catboost`, `shap`) + Document Intelligence (`PaddleOCR`, `paddlex` `.dist-info` `copy_metadata`, `PyMuPDF`, `python-docx`, `python-pptx`, `cv2`, `pypdfium2`).
  - Passes frozen `--smoke-check` validating API module import + `paddlex`/`paddleocr` metadata discovery before app bundling.
- **Static Frontend (`frontend/scripts/build-desktop.mjs` -> `desktop/dist`):**
  - Exports 24 static Next.js 15 routes (`AGENTIX_DESKTOP_BUILD=1`), offline-safe monochrome A-infinity SVGs/icons, Tauri IPC bridge (`frontend/src/lib/desktop.ts`), and `DesktopAuthProvider`.
- **Native Shell & Deep Signing (`desktop/src-tauri/src/lib.rs`, `packaging/macos/entitlements.plist`):**
  - Tauri v2 (`Agentix.app`, `739.13 MiB`) spawns the sidecar with `--port 0 --token <32-char>` and AppData `--data-dir`, enforces entitlements (`allow-jit`, `allow-unsigned-executable-memory`, `disable-library-validation`), and recursively reaps all PyInstaller child/grandchild processes via `terminate_sidecar_tree`.

## 2. Verification Matrix (Post-Build Live Hardware Tests)

| Check | Command / Harness | Observed Output | Status |
|---|---|---|---|
| Sidecar & app code signature | `codesign --verify --deep --strict --verbose=2 /private/tmp/Agentix-Installed-Test.app` | `valid on disk`, `satisfies its Designated Requirement` (`task-11364`) | **PASS** |
| Real GUI app launch (`agentix-desktop`) | Launched copied installed app from `/private/tmp/Agentix-Installed-Test.app` (`task-11364`) | Sidecar ready & bound on `127.0.0.1:62079` in `36.6s` (`pids=[26358, 26384]`) | **PASS** |
| Sidecar crash auto-restart | `kill -9` on sidecar Python child (`pid=26384`) (`task-11364`) | Tauri auto-restarted sidecar cleanly on `127.0.0.1:62087` (`pids=[26473, 26495]`) | **PASS** |
| Clean Cocoa quit & orphan check | AppleEvent `quit` + PID scan (`task-11364`) | GUI exit code `0`; **ZERO orphan Agentix processes remaining** | **PASS** |
| Frozen sidecar functional E2E | `verify_dmg.py` on mounted DMG `agentix-backend` binary (`task-11278`, identical Python binary) | `403` without token, `401` without JWT, onboarding JWT, SQLite `PRAGMA integrity_check`, chunked upload + AutoML + `/predict` + `%PDF-`, live `PaddleOCR (words=4)` + FTS5 search, backup ZIP, clean shutdown (`exit code=0`) | **PASS** |
| Disk image checksum & eject | `shasum -a 256` & `hdiutil verify`/`detach` (`task-11360`, `task-11364`) | SHA256 `44aa6a33c95e438341c28b995453b747bde23d92f3a5336acdd53f25a8b0d4b4`; clean unmount | **PASS** |

## 3. Signing & Notarization Note
- Local release DMG is **ad-hoc signed** (`SIGN_ID="-"`) with hardened runtime & Apple entitlements cleanly verified via `codesign --verify --deep --strict`. Developer ID signing & Apple notarization (`APPLE_SIGNING_IDENTITY` / notarytool) are supported by `scripts/build-macos.sh` when Apple Developer credentials are supplied in CI secrets.
