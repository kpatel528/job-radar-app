#!/bin/bash
# Builds the Job Radar desktop widget (no Xcode or downloads needed).
# Usage: macos/build_widget.sh https://your-job-radar-address [output.app]
set -euo pipefail
cd "$(dirname "$0")/.."
SITE="${1:?Give the address of your Job Radar site}"
OUT="${2:-$HOME/Applications/Job Radar Widget.app}"
case "$SITE" in https://*|http://localhost:*|http://127.0.0.1:*) ;; *) echo "The address must start with https://"; exit 1;; esac
case "$SITE" in *[\"\\\ \|]*) echo "That address has characters that aren't allowed"; exit 1;; esac
case "$OUT" in *.app) ;; *) echo "The output must end in .app"; exit 1;; esac
T="$(mktemp -d)"; trap 'rm -rf "$T"' EXIT
sed "s|__URL__|${SITE%/}/widget|" macos/widget.js > "$T/widget.js"
osacompile -l JavaScript -s -o "$T/w.app" "$T/widget.js"
P="$T/w.app/Contents/Info.plist"
put() { /usr/libexec/PlistBuddy -c "Delete :$1" "$P" 2>/dev/null || true; /usr/libexec/PlistBuddy -c "Add :$1 $2 $3" "$P"; }
put CFBundleIdentifier string com.jobradar.widget
put CFBundleName string "Job Radar Widget"
put LSUIElement bool true
# Icon, from the site's own logo
if qlmanage -t -s 1024 -o "$T" web/favicon.svg >/dev/null 2>&1 && [ -f "$T/favicon.svg.png" ]; then
  mkdir "$T/i.iconset"
  for s in 16 32 128 256 512; do
    sips -z $s $s "$T/favicon.svg.png" --out "$T/i.iconset/icon_${s}x${s}.png" >/dev/null
    sips -z $((s*2)) $((s*2)) "$T/favicon.svg.png" --out "$T/i.iconset/icon_${s}x${s}@2x.png" >/dev/null
  done
  iconutil -c icns "$T/i.iconset" -o "$T/w.app/Contents/Resources/applet.icns"
  rm -f "$T/w.app/Contents/Resources/Assets.car"; /usr/libexec/PlistBuddy -c "Delete :CFBundleIconName" "$P" 2>/dev/null || true
fi
xattr -cr "$T/w.app"
codesign --force --deep -s - "$T/w.app" 2>/dev/null
mkdir -p "$(dirname "$OUT")"
if [ -e "$OUT" ]; then
  [ "$(/usr/libexec/PlistBuddy -c 'Print :CFBundleIdentifier' "$OUT/Contents/Info.plist" 2>/dev/null)" = com.jobradar.widget ] || { echo "$OUT is a different app; not replacing it"; exit 1; }
  rm -rf "$OUT"
fi
ditto "$T/w.app" "$OUT"
echo "Installed: $OUT"
