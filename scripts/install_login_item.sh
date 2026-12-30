#!/bin/zsh
# Start Job Radar automatically at login (LaunchAgent). Undo with: scripts/install_login_item.sh --remove
# With --live it works on your live site's data and writes with your ChatGPT plan (see run.sh).
set -e
umask 077
DIR="$(cd "$(dirname "$0")/.." && pwd)"
PLIST="$HOME/Library/LaunchAgents/com.jobradar.app.plist"
if [[ "$1" == "--remove" ]]; then
  launchctl bootout "gui/$(id -u)" "$PLIST" 2>/dev/null || true; rm -f "$PLIST"; echo "Removed login item."; exit 0
fi
LIVE=""; [[ "$1" == "--live" ]] && LIVE="<string>--live</string>"
mkdir -p "$DIR/data"
[[ ! -L "$DIR/data/server.log" ]] || exit 1
touch "$DIR/data/server.log"
chmod 600 "$DIR/data/server.log"
cat > "$PLIST" <<PL
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>Label</key><string>com.jobradar.app</string>
  <key>ProgramArguments</key><array><string>$DIR/run.sh</string>$LIVE</array>
  <key>WorkingDirectory</key><string>$DIR</string>
  <key>RunAtLoad</key><true/>
  <key>KeepAlive</key><dict><key>SuccessfulExit</key><false/></dict>
  <key>StandardOutPath</key><string>$DIR/data/server.log</string>
  <key>StandardErrorPath</key><string>$DIR/data/server.log</string>
</dict></plist>
PL
launchctl bootout "gui/$(id -u)" "$PLIST" 2>/dev/null || true
launchctl bootstrap "gui/$(id -u)" "$PLIST"
echo "Job Radar will now start at login: http://127.0.0.1:8765"
