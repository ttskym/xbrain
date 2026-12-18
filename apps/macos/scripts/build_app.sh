#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PKG_DIR="$(cd "$SCRIPT_DIR/.." && pwd)"
DIST_DIR="$PKG_DIR/dist"
APP_DIR="$DIST_DIR/xBrain.app"

export CLANG_MODULE_CACHE_PATH="${CLANG_MODULE_CACHE_PATH:-/tmp/clang-module-cache}"
export SWIFTPM_MODULECACHE_OVERRIDE="${SWIFTPM_MODULECACHE_OVERRIDE:-/tmp/swiftpm-module-cache}"

WITH_RUNTIME="${XBRAIN_BUNDLE_RUNTIME:-0}"
INSTALL_APP=0
for arg in "$@"; do
  case "$arg" in
    --with-runtime) WITH_RUNTIME=1 ;;
    --install) INSTALL_APP=1 ;;
  esac
done

echo "Building xBrain (release)..."
swift build -c release --disable-sandbox --package-path "$PKG_DIR" --product xBrain

BIN_PATH="$PKG_DIR/.build/release/xBrain"
if [[ ! -x "$BIN_PATH" ]]; then
  echo "Error: built binary not found at $BIN_PATH" >&2
  exit 1
fi

rm -rf "$APP_DIR"
mkdir -p "$APP_DIR/Contents/MacOS" "$APP_DIR/Contents/Resources"

ICON_PATH="$PKG_DIR/Resources/AppIcon.icns"
if [[ ! -f "$ICON_PATH" ]]; then
  echo "Generating AppIcon.icns..."
  swift -module-cache-path "$CLANG_MODULE_CACHE_PATH" "$SCRIPT_DIR/generate_icon.swift" "$ICON_PATH"
fi
cp "$ICON_PATH" "$APP_DIR/Contents/Resources/AppIcon.icns"

cp "$BIN_PATH" "$APP_DIR/Contents/MacOS/xBrain"
chmod +x "$APP_DIR/Contents/MacOS/xBrain"

SCANNER_SRC="$PKG_DIR/../../scripts/scan_sessions.py"
if [[ -f "$SCANNER_SRC" ]]; then
  cp "$SCANNER_SRC" "$APP_DIR/Contents/Resources/scan_sessions.py"
  chmod 755 "$APP_DIR/Contents/Resources/scan_sessions.py"
fi

# The client never embeds the rules block in Swift; it bundles the canonical file and refreshes it from
# GET /api/v1/admin/rules-block at runtime. Fail the build if the bundled copy is not byte-identical.
RULES_SRC="$PKG_DIR/../../scripts/xbrain_rules_block.md"
cp "$RULES_SRC" "$APP_DIR/Contents/Resources/xbrain_rules_block.md"
if [[ "$(shasum -a 256 "$RULES_SRC" | cut -d' ' -f1)" != "$(shasum -a 256 "$APP_DIR/Contents/Resources/xbrain_rules_block.md" | cut -d' ' -f1)" ]]; then
  echo "rules block hash mismatch between repo and bundle" >&2
  exit 1
fi

APP_VERSION="${XBRAIN_VERSION:-0.1.0-alpha.10}"
APP_BUILD="${XBRAIN_BUILD_NUMBER:-1}"
APPCAST_URL="${XBRAIN_APPCAST_URL:-https://raw.githubusercontent.com/ttskym/xbrain/gh-pages/appcast.xml}"
SPARKLE_ED_KEY="${SPARKLE_PUBLIC_ED_KEY:-}"

cat > "$APP_DIR/Contents/Info.plist" <<PLIST
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>CFBundleDevelopmentRegion</key>
  <string>en</string>
  <key>CFBundleExecutable</key>
  <string>xBrain</string>
  <key>CFBundleIconFile</key>
  <string>AppIcon</string>
  <key>CFBundleIdentifier</key>
  <string>dev.xbrain.macos</string>
  <key>CFBundleInfoDictionaryVersion</key>
  <string>6.0</string>
  <key>CFBundleName</key>
  <string>xBrain</string>
  <key>CFBundleDisplayName</key>
  <string>xBrain</string>
  <key>CFBundlePackageType</key>
  <string>APPL</string>
  <key>CFBundleShortVersionString</key>
  <string>${APP_VERSION}</string>
  <key>CFBundleVersion</key>
  <string>${APP_BUILD}</string>
  <key>LSMinimumSystemVersion</key>
  <string>14.0</string>
  <key>LSUIElement</key>
  <true/>
  <key>NSHighResolutionCapable</key>
  <true/>
  <key>SUFeedURL</key>
  <string>${APPCAST_URL}</string>
  <key>SUEnableAutomaticChecks</key>
  <true/>
  <key>SUScheduledCheckInterval</key>
  <integer>14400</integer>
</dict>
</plist>
PLIST

if [[ -n "$SPARKLE_ED_KEY" ]]; then
  /usr/libexec/PlistBuddy -c "Add :SUPublicEDKey string $SPARKLE_ED_KEY" "$APP_DIR/Contents/Info.plist"
fi

SPARKLE_FW="$PKG_DIR/.build/release/Sparkle.framework"
if [[ -d "$SPARKLE_FW" ]]; then
  mkdir -p "$APP_DIR/Contents/Frameworks"
  cp -R "$SPARKLE_FW" "$APP_DIR/Contents/Frameworks/Sparkle.framework"
  install_name_tool -add_rpath "@executable_path/../Frameworks" "$APP_DIR/Contents/MacOS/xBrain" 2>/dev/null || true
fi

if [[ "$WITH_RUNTIME" == "1" ]]; then
  RUNTIME_SRC="$DIST_DIR/runtime"
  if [[ ! -d "$RUNTIME_SRC" ]]; then
    bash "$SCRIPT_DIR/bundle_runtime.sh" "$RUNTIME_SRC"
  fi
  cp -R "$RUNTIME_SRC" "$APP_DIR/Contents/Resources/runtime"
fi

CODESIGN_IDENTITY="${CODESIGN_IDENTITY:--}"
if [[ -d "$APP_DIR/Contents/Frameworks/Sparkle.framework" ]]; then
  codesign --force --deep --sign "$CODESIGN_IDENTITY" "$APP_DIR/Contents/Frameworks/Sparkle.framework"
fi
if [[ -d "$APP_DIR/Contents/Resources/runtime" ]]; then
  while IFS= read -r -d '' f; do
    if file -b "$f" | grep -q "Mach-O"; then
      chmod u+w "$f" 2>/dev/null || true
      codesign --force --sign "$CODESIGN_IDENTITY" "$f"
    fi
  done < <(find "$APP_DIR/Contents/Resources/runtime" -type f -print0)
  codesign -vv "$APP_DIR/Contents/Resources/runtime/postgres/bin/initdb"
  for dylib in "$APP_DIR/Contents/Resources/runtime/postgres/lib/"*.dylib; do
    [[ -f "$dylib" ]] || continue
    codesign -vv "$dylib"
  done
fi
if [[ "$CODESIGN_IDENTITY" == "-" ]]; then
  codesign --force --deep --sign - "$APP_DIR"
else
  codesign --force --deep --options runtime --timestamp --sign "$CODESIGN_IDENTITY" "$APP_DIR"
fi

echo "Built $APP_DIR"

if [[ "$INSTALL_APP" == "1" ]]; then
  rm -rf "/Applications/xBrain.app"
  cp -R "$APP_DIR" "/Applications/xBrain.app"
  echo "Installed /Applications/xBrain.app"
fi
