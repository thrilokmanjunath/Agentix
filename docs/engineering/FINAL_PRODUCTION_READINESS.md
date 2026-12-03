# Final Production Readiness

**Verdict: release candidate. Not production-verified yet.**

## Ready

- **Backend:** identity, runtime responsiveness, ingestion and AI-path fixes are implemented. 179/179 tests pass, the production end-to-end run passes 35/35, and an independent review's findings are all fixed.
- **Frontend and Rust:** both compile and lint clean.
- **Frozen sidecar:** builds and passes the stronger smoke check (now imports the real app).

## Gates before shipping v1.1.0 on macOS

Each gate is an action for the owner.

1. **Rotate secrets** in `frontend/.env.production.local` (web deployment).
2. **Build the DMG** on the Mac and run the checklist in `MACOS_RELEASE_VERIFICATION.md`, including the upgrade path on a copy of your real data folder.
3. **Measure** with `scripts/bench/macos_startup_probe.sh`: old vs new sidecar, plus the onedir experiment. Then decide whether to switch the bundle to onedir.
4. **Live AI checks:** Ollama time-to-first-token from the `ollama_stream_metrics` log lines, and OCR on a scanned PDF.
5. **Windows:** MSI build and smoke check, or ship with Windows marked UNVERIFIED.

## Rollback

All changes stay on a separate branch, to be created once you approve. `main` and `release/macos/Agentix.dmg` (v1.0.4) are untouched.

Before migrating, the identity migration writes `backups/pre-identity-migration-*.db`. Restoring that file, plus installing v1.0.4, fully reverts.
