"""Decrypt a Job Radar export: .venv/bin/python scripts/decrypt_export.py export.jrx out.zip"""
import getpass
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from app.ops import decrypt_export  # noqa: E402

decrypt_export(Path(sys.argv[1]), getpass.getpass("Export passphrase: "), Path(sys.argv[2]))
print("wrote", sys.argv[2])
