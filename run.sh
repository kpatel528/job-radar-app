#!/bin/zsh
# Start Job Radar on http://127.0.0.1:8765 (local only)
cd "$(dirname "$0")"
# Optional: DATABASE_URL and JR_MASTER_KEY here make this Mac work on the website's database (README, "Use both at once")
[[ -f .env.mac ]] && { set -a; source ./.env.mac; set +a }
exec .venv/bin/uvicorn app.main:app --host 127.0.0.1 --port 8765 --no-access-log  # the app logs requests itself, without what is in their addresses
