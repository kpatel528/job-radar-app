#!/bin/zsh
# Start Job Radar on http://127.0.0.1:8765 (local only)
cd "$(dirname "$0")"
exec .venv/bin/uvicorn app.main:app --host 127.0.0.1 --port 8765
