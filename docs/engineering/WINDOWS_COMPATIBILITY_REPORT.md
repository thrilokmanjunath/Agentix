# Windows Compatibility Report

**Status: UNVERIFIED.** No Windows host was available, so no MSI was built or installed. This report is a static review of every change against the Windows paths.

| Area | Change | Windows impact | Evidence |
|---|---|---|---|
| PyInstaller spec | `AGENTIX_PYI_MODE` (default `onefile`), polars removed from the collected packages | Default build is unchanged, so `build_backend.bat` (which expects `agentix-backend.exe`) and the single-file Tauri `externalBin` still work | Spec built on Linux in both modes; the onefile `--smoke-check` passes |
| `lib.rs` session token | Passed via the `AGENTIX_SESSION_TOKEN` env var instead of argv; adds a `--instance` tag argument | Rust `Command::env` works the same on Windows. The sidecar still accepts `--token` for older shells | `cargo check` passes (Linux target, the same code paths apart from the `cfg` branches) |
| `lib.rs` shutdown | `wait_for_exit` and the `pkill` fallback are `#[cfg(unix)]` | Windows still uses `taskkill /T /F`, which is unchanged. **Known pre-existing risk:** a forced kill leaves the onefile `_MEI*` folder in `%TEMP%`, as on macOS before the fix. Recommended: on Windows, send a graceful `POST /api/v1/system/shutdown` before `taskkill` | code review |
| `desktop_entry.py` socket pre-bind | `SO_REUSEADDR` is set only when `os.name != "nt"` (on Windows that option allows port hijacking) | Safe | code review |
| Upload session paths | Session ids must be canonical UUIDs and strict children of the upload root | Closes a Windows-specific hole: `C:\...` paths passed the old `".."`/`"/"` check and were deleted by `rmtree` | `test_upload_complete_rejects_non_session_ids…` (includes a `C:\Users\x` case) |
| Recovery code file | Created with `os.open(..., 0o600)`; mode bits are mostly ignored on Windows, and the file lives in the per-user AppData folder | Equivalent protection (user profile ACLs) | code review |
| Arrow CSV conversion | Uses `pyarrow` only, already bundled for Windows | None | — |

## To verify on Windows

1. `packaging/pyinstaller/build_backend.bat`, then `agentix-backend.exe --smoke-check`. It now imports `core.api.main`, so a missing hidden import fails here instead of at runtime.
2. `scripts/build-windows.ps1` to produce the MSI. Install it and walk through the regression checklist in `REGRESSION_TEST_REPORT.md`.
3. Run `backend/benchmarks/e2e_production_journey.py` with the Windows Python (it uses `signal.SIGKILL`; on Windows replace that with `proc.kill()`).
