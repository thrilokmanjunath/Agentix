# Agentix Windows Desktop Release Report (`Agentix.msi`)

**Release Audit Date:** 2026-12-01  
**Branch:** `release/agentix-production-stabilization`  
**Target Artifact:** `release/windows/Agentix.msi` (x86_64 Windows 10/11)  
**Overall Status:** **UNVERIFIED (Build Scripts & CI Pipeline Ready; Physical Windows Build & Execution Not Run on macOS Host)**

> [!WARNING]
> **HONEST PLATFORM DISCLOSURE:** This release stabilization pass was executed on macOS (`arm64`). Native PyInstaller `.exe` compilation, WiX MSI packaging, Windows Defender / SmartScreen checks, and Windows 10/11 clean-VM launch verification cannot run on Darwin without a Windows host or GitHub Actions `windows-latest` runner. Every Windows runtime assertion below is marked **UNVERIFIED** accordingly.

## 1. Windows Release Engineering Assets Audited & Updated

| Component | Path | Purpose | Local Audit Status |
|---|---|---|---|
| Reproducible Windows build script | `scripts/build-windows.ps1` | Builds `packaging/pyinstaller/build_backend.bat`, stages `agentix-backend-x86_64-pc-windows-msvc.exe`, exports static frontend via `npm run build:desktop`, compiles Tauri MSI, outputs `release/windows/Agentix.msi` + `SHA256SUMS.txt` | **PASS (Static Audit)** |
| Windows PyInstaller driver | `packaging/pyinstaller/build_backend.bat` | Shares unified `packaging/pyinstaller/backend.spec` (`copy_metadata` + hidden imports + lazy ML startup) and runs `--smoke-check` | **PASS (Static Audit)** |
| WiX v4 MSI installer definition | `packaging/windows/wix.xml` | Configures ARP icon (`desktop/src-tauri/icons/icon.ico`), Start Menu & Desktop shortcuts (`Agentix`), AppData data root | **PASS (Static Audit)** |
| Sidecar lifecycle & Credential Locker | `desktop/src-tauri/src/lib.rs`, `backend/core/security/credentials.py` | Spawns sidecar `.exe`, terminates child tree on exit, stores provider API keys in Windows Credential Locker via `keyring` (`WinVaultKeyring`) with AES-256-GCM fallback | **PASS (Code Audit)** |
| GitHub Actions `windows-latest` job | `.github/workflows/build-desktop.yml` | Runs full pytest desktop suite, builds static frontend (`npm run build:desktop`), compiles Tauri `.msi` bundle, uploads `Agentix.msi` artifact | **UNVERIFIED (Pending CI Run)** |

## 2. Windows Execution Verification Matrix

| Check | Status | Notes |
|---|---|---|
| Native Windows `agentix-backend-x86_64-pc-windows-msvc.exe --smoke-check` | **UNVERIFIED** | Requires Windows x64 runner (`windows-latest`) |
| `release/windows/Agentix.msi` compilation & SHA256 generation | **UNVERIFIED** | Executed via `scripts/build-windows.ps1` on Windows / CI |
| Clean Windows 10/11 install, WebView2 startup, & Task Manager exit check | **UNVERIFIED** | Cannot be simulated on macOS host |
| Windows Credential Locker live secret read/write | **UNVERIFIED** | Fallback AES-256-GCM encrypted vault verified cross-platform in `test_phase2_desktop_auth_keychain.py` |
