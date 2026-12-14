#!/bin/bash
# Builds ~/Applications/PTT Dictate.app, a menu bar app that runs menubar.py.
#
# Python changes need no rebuild: the app runs the scripts in this folder.
# Rebuild only after moving the folder or changing app/launcher.c.
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
APP="$HOME/Applications/PTT Dictate.app"
PY="$HERE/.venv/bin/python"

[ -x "$PY" ] || { echo "Missing $PY: create the venv first (see README)"; exit 1; }
mkdir -p "$APP/Contents/MacOS"

clang -O2 -Wall \
  -DPYTHON="\"$PY\"" -DSCRIPT="\"$HERE/menubar.py\"" \
  -o "$APP/Contents/MacOS/ptt-dictate" "$HERE/app/launcher.c"

cat > "$APP/Contents/Info.plist" <<PLIST
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>CFBundleIdentifier</key><string>local.ptt-dictate</string>
  <key>CFBundleName</key><string>PTT Dictate</string>
  <key>CFBundleDisplayName</key><string>PTT Dictate</string>
  <key>CFBundleExecutable</key><string>ptt-dictate</string>
  <key>CFBundlePackageType</key><string>APPL</string>
  <key>CFBundleShortVersionString</key><string>0.1</string>
  <key>CFBundleVersion</key><string>1</string>
  <key>LSMinimumSystemVersion</key><string>13.0</string>
  <key>LSUIElement</key><true/>
  <key>NSMicrophoneUsageDescription</key><string>PTT Dictate records while you hold the dictation key and transcribes on this Mac.</string>
</dict>
</plist>
PLIST

# Sign with the local certificate from make_signing_cert.sh if there is one, so macOS keeps
# the app's permissions across rebuilds; otherwise ad-hoc (permissions reset on every rebuild).
KC="$HOME/.ptt-dictate-signing/signing.keychain-db"
if [ -f "$KC" ]; then
  security unlock-keychain -p "$(cat "$HOME/.ptt-dictate-signing/keychain-password")" "$KC"
  ID="$(security find-identity -p codesigning "$KC" | awk '/PTT Dictate Local Signing/ {print $2; exit}')"
  codesign --force --keychain "$KC" --sign "$ID" "$APP"
  echo "Signed with PTT Dictate Local Signing (permissions survive rebuilds)"
else
  codesign --force --sign - "$APP"
  echo "Signed ad hoc: run ./make_signing_cert.sh once so rebuilds keep permissions"
fi
echo "Built $APP"
