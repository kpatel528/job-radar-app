#!/bin/zsh
# Start Job Radar on http://127.0.0.1:8765 (this Mac only)
#   ./run.sh          its own data on this Mac
#   ./run.sh --live   your live site's data, to write resumes and cover letters with your ChatGPT plan
umask 077
cd "$(dirname "$0")" || exit 1
if [[ -f data/server.log && ! -L data/server.log ]]; then
  chmod 600 data/server.log || exit 1
  # launchd keeps this descriptor open. Truncate in place after rotating on startup.
  if (( $(stat -f %z data/server.log) > 5242880 )); then
    tail -c 5242880 data/server.log > data/server.log.previous.tmp.$$ &&
      mv -f data/server.log.previous.tmp.$$ data/server.log.previous && : > data/server.log
  fi
fi
if [[ "$1" == "--live" ]]; then
  for f in .env.local .env.cloud; do
    [[ -f $f ]] || { echo "Missing $f. It holds your live site's settings (README, \"Your ChatGPT plan\")."; exit 1; }
    set -a; . ./$f; set +a
  done
  export JR_MAC_WRITER=1
fi
# No access log: it would hold the one-time code from the ChatGPT sign-in
exec .venv/bin/uvicorn app.main:app --host 127.0.0.1 --port 8765 --no-access-log
