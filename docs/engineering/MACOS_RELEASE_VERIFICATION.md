# macOS Release Verification

**Status: BLOCKED in this environment.** Building and testing the signed, notarised DMG needs macOS (Xcode toolchain, `codesign`, `notarytool`, a Developer ID identity) and the installed app's GUI. The shell available to me is a Linux VM on the Mac, which cannot run Mach-O binaries or `tauri build` for macOS. The existing `release/macos/Agentix.dmg` (v1.0.4) was **not modified**.

## What is verified without macOS

| Check | Result |
|---|---|
| Backend test suite (Linux, Python 3.12, the Mac's package versions) | PASS: 179 tests |
| End-to-end production journey against the real sidecar entry point | PASS: 35/35 |
| Frozen sidecar (PyInstaller, shared spec) builds and passes `--smoke-check`, including `core.api.main` | PASS: onefile and onedir (Linux) |
| Rust shell compiles (`cargo check`, cfg(unix) paths shared with macOS) | PASS |
| Desktop frontend bundle builds; type-check and lint are clean; the bundle contains no `127.0.0.1:8001` (enforced by the build) | PASS |

## Release procedure on the Mac

Run this only after you approve the branch.

```bash
# 1. Back up your data first
cp -R "$HOME/Library/Application Support/com.agentix.desktop" ~/agentix-data-backup-$(date +%F)

# 2. Build
cd agentix-recovery-backup-2026
backend/.venv/bin/pip install -r backend/requirements.txt
./scripts/build-macos.sh                      # sidecar + frontend + tauri bundle + DMG
desktop/src-tauri/bin/agentix-backend-aarch64-apple-darwin --smoke-check
file desktop/src-tauri/bin/agentix-backend-aarch64-apple-darwin   # expect arm64

# 3. Measure startup: old binary (keep a copy) vs new
scripts/bench/macos_startup_probe.sh <old-binary> 5
scripts/bench/macos_startup_probe.sh desktop/src-tauri/bin/agentix-backend-aarch64-apple-darwin 5
#    optional onedir experiment:
AGENTIX_PYI_MODE=onedir packaging/pyinstaller/build_backend.sh   # inspect only; Tauri wiring not switched
du -sh $TMPDIR/_MEI* 2>/dev/null    # leftovers leaked by older versions (safe to delete when the app is closed)
```

## Installed-app checklist

Mark each item PASS or FAIL on the installed app.

- Install, then launch. Gatekeeper opens the app; the engine reaches "ready".
- **Upgrade path:** you have to sign in again (old tokens have no session id). Your account still exists and is now **owner**. If you never set a password (the old one-click operator login), use *Forgot the owner password? Recover on this Mac*: it writes a code to `~/Library/Application Support/com.agentix.desktop/config/owner-recovery.txt`.
- Admin and owner see Security & Governance; a second registered user does not.
- AI Chat with Ollama: streaming works, and Stop works.
- Switching between a cloud and a local model does not change the privacy mode.
- Image upload with a vision model and with a text-only model (OCR fallback).
- Data Dock: upload a ≥1 GB CSV, quit the app mid-upload, relaunch, re-select the same file → it resumes. The preview pages. The dataset list shows the real number of rows.
- Document Intelligence: OCR a scanned PDF.
- AutoML and Reports run on an ingested dataset.
- Quit; check that no new `_MEI*` folder is left in `$TMPDIR`. Relaunch; data persists.
- Keychain prompts behave the same as v1.0.4.
- Uninstall: drag to the Trash; data remains in Application Support (unchanged behaviour).
