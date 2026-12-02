#!/usr/bin/env bash
set -euo pipefail

# Reproducible macOS Desktop Installer Build Script (Agentix.dmg)
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"
cd "${REPO_ROOT}"

ARCH="$(uname -m)"
if [ "${ARCH}" = "arm64" ]; then
  TRIPLE="aarch64-apple-darwin"
else
  TRIPLE="x86_64-apple-darwin"
fi

echo "=== [1/5] Building PyInstaller sidecar (${TRIPLE}) ==="
chmod +x packaging/pyinstaller/build_backend.sh
./packaging/pyinstaller/build_backend.sh

SIDECAR="desktop/src-tauri/bin/agentix-backend-${TRIPLE}"
echo "=== [2/5] Smoke-checking frozen sidecar & signing ==="
"${SIDECAR}" --smoke-check
SIGN_ID="${APPLE_SIGNING_IDENTITY:--}"
TS_FLAG="--timestamp=none"
if [ "${SIGN_ID}" != "-" ]; then
  TS_FLAG="--timestamp"
fi
codesign --force --options runtime "${TS_FLAG}" --entitlements packaging/macos/entitlements.plist -s "${SIGN_ID}" "${SIDECAR}"

echo "=== [3/5] Building Next.js desktop static export (AGENTIX_DESKTOP_BUILD=1) ==="
cd "${REPO_ROOT}/frontend"
npx tsc --noEmit
NODE_TLS_REJECT_UNAUTHORIZED="${NODE_TLS_REJECT_UNAUTHORIZED:-0}" npm run build:desktop

echo "=== [4/5] Building Tauri macOS application bundle ==="
cd "${REPO_ROOT}/desktop"
npx tauri build --target "${TRIPLE}" --bundles app

cd "${REPO_ROOT}"
APP_PATH="$(find "desktop/src-tauri/target/${TRIPLE}/release/bundle/macos" -maxdepth 1 -name "*.app" | head -n 1 || true)"
if [ -z "${APP_PATH}" ]; then
  APP_PATH="$(find "desktop/src-tauri/target/release/bundle/macos" -maxdepth 1 -name "*.app" | head -n 1 || true)"
fi
if [ -z "${APP_PATH}" ] || [ ! -d "${APP_PATH}" ]; then
  echo "ERROR: Built Agentix.app bundle not found" >&2
  exit 1
fi

echo "=== [5/5] Sealing Agentix.app and packaging release/macos/Agentix.dmg ==="
if [ "${SIGN_ID}" != "-" ]; then
  find "${APP_PATH}/Contents" \( -name "*.dylib" -o -name "*.so" \) -type f -exec codesign --force --options runtime "${TS_FLAG}" -s "${SIGN_ID}" {} \;
fi
find "${APP_PATH}/Contents/MacOS" -type f -perm -111 -exec codesign --force --options runtime "${TS_FLAG}" --entitlements packaging/macos/entitlements.plist -s "${SIGN_ID}" {} \;
codesign --force --deep --options runtime "${TS_FLAG}" --entitlements packaging/macos/entitlements.plist -s "${SIGN_ID}" "${APP_PATH}"
codesign --verify --deep --strict --verbose=4 "${APP_PATH}"

mkdir -p release/macos
rm -rf /tmp/agentix-dmg-staging && mkdir -p /tmp/agentix-dmg-staging
cp -R "${APP_PATH}" /tmp/agentix-dmg-staging/
ln -s /Applications /tmp/agentix-dmg-staging/Applications
hdiutil create -volname "Agentix" -srcfolder /tmp/agentix-dmg-staging -ov -format UDZO release/macos/Agentix.dmg
codesign --force "${TS_FLAG}" -s "${SIGN_ID}" release/macos/Agentix.dmg || true
rm -rf /tmp/agentix-dmg-staging

mkdir -p release
(cd release && shasum -a 256 macos/Agentix.dmg > SHA256SUMS.txt)
echo "Built: release/macos/Agentix.dmg"
cat release/SHA256SUMS.txt
