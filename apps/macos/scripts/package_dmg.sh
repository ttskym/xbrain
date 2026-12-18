#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PKG_DIR="$(cd "$SCRIPT_DIR/.." && pwd)"
DIST_DIR="$PKG_DIR/dist"
APP_DIR="$DIST_DIR/xBrain.app"

if [[ "${1:-}" != "--skip-build" ]]; then
  bash "$SCRIPT_DIR/build_app.sh"
fi

if [[ ! -d "$APP_DIR" ]]; then
  echo "Error: $APP_DIR not found. Run build_app.sh first." >&2
  exit 1
fi

VERSION="$(/usr/libexec/PlistBuddy -c 'Print :CFBundleShortVersionString' "$APP_DIR/Contents/Info.plist" 2>/dev/null || echo '0.1.0-alpha.11')"
ARCH="$(uname -m)"
DMG_NAME="xBrain-${VERSION}-macos-${ARCH}.dmg"
DMG_PATH="$DIST_DIR/$DMG_NAME"
SHA_PATH="${DMG_PATH}.sha256"

STAGE_DIR="$(mktemp -d)"
trap 'rm -rf "$STAGE_DIR"' EXIT

cp -R "$APP_DIR" "$STAGE_DIR/xBrain.app"
ln -s /Applications "$STAGE_DIR/Applications"

rm -f "$DMG_PATH" "$SHA_PATH"
echo "Creating $DMG_PATH..."
hdiutil create \
  -volname "xBrain" \
  -srcfolder "$STAGE_DIR" \
  -ov \
  -format UDZO \
  "$DMG_PATH" >/dev/null

CODESIGN_IDENTITY="${CODESIGN_IDENTITY:--}"
NOTARY_KEYCHAIN_PROFILE="${NOTARY_KEYCHAIN_PROFILE:-}"

if [[ "$CODESIGN_IDENTITY" != "-" ]]; then
  echo "Signing DMG with Developer ID: $CODESIGN_IDENTITY"
  codesign --force --timestamp --sign "$CODESIGN_IDENTITY" "$DMG_PATH"
  if [[ -n "$NOTARY_KEYCHAIN_PROFILE" ]]; then
    echo "Submitting DMG for Apple notarization (profile: $NOTARY_KEYCHAIN_PROFILE)..."
    xcrun notarytool submit "$DMG_PATH" --keychain-profile "$NOTARY_KEYCHAIN_PROFILE" --wait
    xcrun stapler staple "$DMG_PATH"
  else
    echo "Note: NOTARY_KEYCHAIN_PROFILE not set; skipping notarytool submission."
  fi
else
  echo "Built ad-hoc signed DMG (no Apple Developer certificate configured)."
  echo "First-run Gatekeeper note for external Macs: xattr -cr /Applications/xBrain.app"
fi

(
  cd "$DIST_DIR"
  shasum -a 256 "$DMG_NAME" > "$SHA_PATH"
)

echo "Packaged: $DMG_PATH"
echo "Checksum: $(cat "$SHA_PATH")"
