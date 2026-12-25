"""Store a secret in the macOS Keychain without echoing it.

Usage:  .venv/bin/python scripts/set_secret.py            (lists names)
        .venv/bin/python scripts/set_secret.py anthropic_api_key
"""
import getpass
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from app import secrets  # noqa: E402

if len(sys.argv) < 2:
    for k, desc in secrets.KNOWN.items():
        print(f"{'✔' if secrets.get(k) else '·'} {k:32s} {desc}")
    sys.exit(0)
name = sys.argv[1]
if name not in secrets.KNOWN:
    sys.exit(f"Unknown secret name. Choose one of: {', '.join(secrets.KNOWN)}")
value = getpass.getpass(f"Paste value for {name} (input hidden): ").strip()
if not value:
    sys.exit("Empty value, nothing stored.")
secrets.set(name, value)
print(f"Stored {name} in the macOS Keychain.")
