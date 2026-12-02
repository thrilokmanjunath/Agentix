#!/usr/bin/env bash
set -euo pipefail

# Sign, package (.dmg), notarize, and staple the macOS Agentix desktop app.
# Usage:
#   ./packaging/macos/sign_and_notarize.sh <path-to-Agentix.app> <output-dmg-path>
#
# Environment variables (optional for local ad-hoc builds; required for Gatekeeper distribution):
#   APPLE_SIGNING_IDENTITY  e.g. "Developer ID Application: Your Org (TEAMID)"
#   APPLE_ID                Apple Account email for notarytool
#   APPLE_PASSWORD          App-specific password for notarytool
#   APPLE_TEAM_ID           10-character Apple Developer Team ID
#   ENTITLEMENTS_PATH       Defaults to packaging/macos/entitlements.plist

APP_PATH="${1:?Path to Agentix.app is required}"
OUT_DMG="${2:?Output DMG path is required}"
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/../.." && pwd)"
ENTITLEMENTS="${ENTITLEMENTS_PATH:-$REPO_ROOT/packaging/macos/entitlements.plist}"
SIGN_ID="${APPLE_SIGNING_IDENTITY:--}"

if [ ! -d "$APP_PATH" ]; then
  echo "Error: App bundle not found at $APP_PATH" >&2
  exit 1
fi

TS_FLAG="--timestamp=none"
if [ "$SIGN_ID" != "-" ]; then
  TS_FLAG="--timestamp"
  echo "Signing nested dynamic libraries and executables inside $APP_PATH with $SIGN_ID..."
  find "$APP_PATH/Contents" \( -name "*.dylib" -o -name "*.so" \) -type f -exec \
    codesign --force --options runtime "$TS_FLAG" -s "$SIGN_ID" {} \;
fi

echo "Signing executables in $APP_PATH/Contents/MacOS (identity=$SIGN_ID)..."
find "$APP_PATH/Contents/MacOS" -type f -perm -111 -exec \
  codesign --force --options runtime "$TS_FLAG" --entitlements "$ENTITLEMENTS" -s "$SIGN_ID" {} \;

echo "Signing outer application bundle $APP_PATH..."
codesign --force --deep --options runtime "$TS_FLAG" --entitlements "$ENTITLEMENTS" -s "$SIGN_ID" "$APP_PATH"
codesign --verify --deep --strict --verbose=4 "$APP_PATH"

mkdir -p "$(dirname "$OUT_DMG")"
STAGING_DIR="$(mktemp -d /tmp/agentix-dmg-staging.XXXXXX)"
trap 'rm -rf "$STAGING_DIR"' EXIT

cp -R "$APP_PATH" "$STAGING_DIR/"
ln -s /Applications "$STAGING_DIR/Applications"

rm -f "$OUT_DMG"
hdiutil create -volname "Agentix" -srcfolder "$STAGING_DIR" -ov -format UDZO "$OUT_DMG"
codesign --force "$TS_FLAG" -s "$SIGN_ID" "$OUT_DMG"

if [ "$SIGN_ID" != "-" ] && [ -n "${APPLE_ID:-}" ] && [ -n "${APPLE_PASSWORD:-}" ] && [ -n "${APPLE_TEAM_ID:-}" ]; then
  echo "Submitting $OUT_DMG to Apple Notary Service..."
  xcrun notarytool submit "$OUT_DMG" \
    --apple-id "$APPLE_ID" \
    --password "$APPLE_PASSWORD" \
    --team-id "$APPLE_TEAM_ID" \
    --wait
  echo "Stapling notarization ticket to $OUT_DMG..."
  xcrun stapler staple "$OUT_DMG"
  xcrun stapler validate "$OUT_DMG"
  echo "Notarized and stapled DMG verified cleanly: $OUT_DMG"
else
  echo "::warning::Skipping Apple notarization (Developer ID credentials not configured). Downloaded DMGs require System Settings -> Privacy & Security -> Open Anyway or developer-id secrets in CI."
fi
