#!/bin/bash
# Builds Robin.app: the SwiftUI shell plus Robin's Python source in Resources.
#   ./build.sh                 bundles the Robin source in the folder above
#   ROBIN_SRC=/path ./build.sh bundles another Robin checkout
#   OUT=/path ./build.sh       writes Robin.app there instead of build/
set -euo pipefail
cd "$(dirname "$0")"

ROOT="$PWD"
ROBIN_SRC="${ROBIN_SRC:-$(cd "$ROOT/.." && pwd)}"
OUT="${OUT:-$ROOT/build}"
APP="$OUT/Robin.app"
VERSION="1.2.0"

if [ ! -f "$ROBIN_SRC/ui.py" ]; then
  echo "Robin's source (ui.py) was not found in $ROBIN_SRC. Run build.sh from RobinMac/ inside the repo, or set ROBIN_SRC." >&2
  exit 1
fi

echo "==> Compiling Swift"
swift build -c release
BIN="$(swift build -c release --show-bin-path)/RobinMac"
[ -x "$BIN" ] || { echo "build failed"; exit 1; }

echo "==> Assembling $APP"
rm -rf "$APP"
mkdir -p "$APP/Contents/MacOS" "$APP/Contents/Resources"
cp "$BIN" "$APP/Contents/MacOS/Robin"

# Robin's source, without git metadata, tests or Docker files. The page's
# logo is in assets/; nothing in .github is needed at runtime.
rsync -a --delete \
  --exclude /.github \
  --exclude /RobinMac --exclude .git --exclude tests --exclude __pycache__ \
  --exclude .env --exclude investigations --exclude Dockerfile --exclude .dockerignore \
  "$ROBIN_SRC/" "$APP/Contents/Resources/robin/"
cp "$ROOT/Resources/robin_launcher.py" "$APP/Contents/Resources/"
COMMIT="$(git -C "$ROBIN_SRC" rev-parse --short HEAD 2>/dev/null || echo local)"
HASH="$(cd "$APP/Contents/Resources/robin" && find . -type f -print0 | sort -z | xargs -0 shasum | shasum | cut -c1-12)"
echo "$COMMIT-$HASH" > "$APP/Contents/Resources/robin/.bundle-stamp"

# Icon from Robin's logo.
LOGO="$ROBIN_SRC/.github/assets/logo.png"
if [ -f "$LOGO" ]; then
  ICONSET="$OUT/AppIcon.iconset"
  rm -rf "$ICONSET"; mkdir -p "$ICONSET"
  # Square it onto a transparent canvas first so sips doesn't stretch it.
  SQ="$OUT/logo-square.png"
  W=$(sips -g pixelWidth "$LOGO" | awk '/pixelWidth/{print $2}')
  H=$(sips -g pixelHeight "$LOGO" | awk '/pixelHeight/{print $2}')
  S=$(( W > H ? W : H ))
  sips -p "$S" "$S" "$LOGO" --out "$SQ" >/dev/null
  for sz in 16 32 128 256 512; do
    sips -z $sz $sz "$SQ" --out "$ICONSET/icon_${sz}x${sz}.png" >/dev/null
    sips -z $((sz*2)) $((sz*2)) "$SQ" --out "$ICONSET/icon_${sz}x${sz}@2x.png" >/dev/null
  done
  iconutil -c icns "$ICONSET" -o "$APP/Contents/Resources/AppIcon.icns"
fi

cat > "$APP/Contents/Info.plist" <<PLIST
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>CFBundleName</key><string>Robin</string>
  <key>CFBundleDisplayName</key><string>Robin</string>
  <key>CFBundleIdentifier</key><string>local.robin.mac</string>
  <key>CFBundleExecutable</key><string>Robin</string>
  <key>CFBundleIconFile</key><string>AppIcon</string>
  <key>CFBundlePackageType</key><string>APPL</string>
  <key>CFBundleShortVersionString</key><string>$VERSION</string>
  <key>CFBundleVersion</key><string>$COMMIT</string>
  <key>NSHumanReadableCopyright</key><string>© 2026 Max Sangalli. Based on the original Robin, © 2025 Apurv Singh Gautam. MIT license.</string>
  <key>LSMinimumSystemVersion</key><string>14.0</string>
  <key>LSApplicationCategoryType</key><string>public.app-category.developer-tools</string>
  <key>NSHighResolutionCapable</key><true/>
  <key>NSPrincipalClass</key><string>NSApplication</string>
  <key>NSAppTransportSecurity</key>
  <dict><key>NSAllowsLocalNetworking</key><true/></dict>
</dict>
</plist>
PLIST

echo "==> Signing (ad hoc)"
codesign --force --deep --sign - "$APP"

echo "==> Done: $APP"
