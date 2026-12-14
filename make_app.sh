#!/bin/bash
# Builds ~/Applications/PTT Dictate.app, a menu bar app that runs menubar.py.
#
# Python changes need no rebuild: the app runs the scripts in this folder.
# Rebuilding changes the app's signature, so macOS may ask for permissions again.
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

codesign --force --sign - "$APP"
echo "Built $APP"
