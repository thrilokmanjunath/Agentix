$ErrorActionPreference = "Stop"

# Reproducible Windows x64 Desktop Installer Build Script (Agentix.msi)
$RepoRoot = Resolve-Path (Join-Path $PSScriptRoot "..")
Set-Location $RepoRoot

Write-Host "=== [1/5] Building PyInstaller sidecar (x86_64-pc-windows-msvc) ==="
& .\packaging\pyinstaller\build_backend.bat
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

$Sidecar = Join-Path $RepoRoot "desktop\src-tauri\bin\agentix-backend-x86_64-pc-windows-msvc.exe"
Write-Host "=== [2/5] Smoke-checking frozen sidecar ==="
& $Sidecar --smoke-check
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

Write-Host "=== [3/5] Building Next.js desktop static export (AGENTIX_DESKTOP_BUILD=1) ==="
Set-Location (Join-Path $RepoRoot "frontend")
npm run build:desktop
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

Write-Host "=== [4/5] Building Tauri Windows MSI & NSIS bundle ==="
Set-Location (Join-Path $RepoRoot "desktop")
npx tauri build --target x86_64-pc-windows-msvc --bundles msi
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

Set-Location $RepoRoot
$Msi = Get-ChildItem -Path "desktop\src-tauri\target" -Filter "*.msi" -Recurse | Select-Object -First 1
if (-not $Msi) {
    Write-Error "Built .msi installer was not found under desktop\src-tauri\target"
    exit 1
}

Write-Host "=== [5/5] Copying release\windows\Agentix.msi & SHA256 checksum ==="
New-Item -ItemType Directory -Force -Path "release\windows" | Out-Null
Copy-Item -Force $Msi.FullName "release\windows\Agentix.msi"
$Hash = (Get-FileHash "release\windows\Agentix.msi" -Algorithm SHA256).Hash.ToLower()
"$Hash  windows/Agentix.msi" | Out-File -Encoding ascii "release\SHA256SUMS-windows.txt"
Write-Host "Built: release\windows\Agentix.msi ($Hash)"
