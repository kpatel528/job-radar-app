"""M8 ops: encrypted 'Export everything', 'Delete everything', data inventory."""
from __future__ import annotations

import base64
import io
import json
import os
import shutil
import tempfile
import zipfile
from datetime import datetime
from pathlib import Path

from cryptography.fernet import Fernet
from cryptography.hazmat.primitives.kdf.scrypt import Scrypt
from sqlalchemy import func, select

from . import chatgpt, db, runtime, tenancy
from .bank import BANK_DIR
from .config import DATA_DIR, PROFILE_PATH, ROOT, TZ
from .documents import DOC_DIR
from .models import Base

EXPORT_DIR = ROOT / "exports"
MAGIC = b"JOBRADAR-EXPORT-v1\n"


def _key(passphrase: str, salt: bytes) -> bytes:
    kdf = Scrypt(salt=salt, length=32, n=2**15, r=8, p=1)
    return base64.urlsafe_b64encode(kdf.derive(passphrase.encode()))


def export_all(passphrase: str) -> Path:
    """One encrypted archive (scrypt + Fernet) of DB snapshot, content bank, documents and PROFILE.yaml.
    Encrypted documents stay encrypted with the Keychain key inside; a decrypted copy of the key is NOT included."""
    if len(passphrase) < 10:
        raise ValueError("Use a passphrase of at least 10 characters")
    buf = io.BytesIO()
    db.ensure()
    sqlite = db.is_sqlite()
    snap = (DATA_DIR if not runtime.CLOUD else Path(tempfile.mkdtemp())) / "export-snapshot.db"
    if sqlite:
        snap.parent.mkdir(parents=True, exist_ok=True)
        with db.engine.connect() as c:
            c.exec_driver_sql(f"VACUUM INTO '{snap}'")
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        if sqlite:
            z.write(snap, "data/jobradar.db")
        else:
            z.writestr("data/tables.json", json.dumps(_dump_tables(), default=str))
        if runtime.db_storage():
            from .models import Blob, SecretValue  # noqa: F401
            with db.session_scope() as s:
                for b in s.query(Blob).all():
                    if _mine(b.key):
                        z.writestr("blobs/" + b.key.split("/", 1)[-1].replace(":", "__"), bytes(b.data))
        for base, arc in ((BANK_DIR, "content_bank"), (DOC_DIR, "documents")):
            if base.exists():
                for f in base.rglob("*"):
                    if f.is_file():
                        z.write(f, f"{arc}/{f.relative_to(base)}")
        if PROFILE_PATH.exists() and tenancy.is_owner():
            z.write(PROFILE_PATH, "PROFILE.yaml")
        z.writestr("README.txt", "Decrypt with: .venv/bin/python scripts/decrypt_export.py <file> <out.zip>\n"
                                 "Files marked encrypted in the documents table also need the Keychain key 'data_encryption_key'.\n")
    snap.unlink(missing_ok=True)
    salt = os.urandom(16)
    token = Fernet(_key(passphrase, salt)).encrypt(buf.getvalue())
    out_dir = Path(tempfile.mkdtemp()) if runtime.CLOUD else EXPORT_DIR
    out_dir.mkdir(exist_ok=True)
    out = out_dir / f"jobradar-export-{datetime.now(TZ):%Y%m%d-%H%M}.jrx"
    out.write_bytes(MAGIC + salt + token)
    return out


def _mine(blob_key: str) -> bool:
    """Is this stored file the current user's? The owner's keys are plain; other users' are prefixed u<id>/."""
    import re
    return blob_key.startswith(tenancy.key("")) if not tenancy.is_owner() else not re.match(r"^u\d+/", blob_key)


def _dump_tables() -> dict:
    """The current user's rows only. API keys, stored files (written separately) and accounts are left out."""
    uid = tenancy.current()
    out = {}
    with db.engine.connect() as c:
        for t in Base.metadata.sorted_tables:
            if "user_id" not in t.c:
                continue  # secret_values, blobs, users
            out[t.name] = [dict(r._mapping) for r in c.execute(t.select().where(t.c.user_id == uid))]
    return out


def decrypt_export(path: Path, passphrase: str, out_zip: Path) -> None:
    raw = path.read_bytes()
    assert raw.startswith(MAGIC), "not a Job Radar export"
    salt, token = raw[len(MAGIC):len(MAGIC) + 16], raw[len(MAGIC) + 16:]
    out_zip.write_bytes(Fernet(_key(passphrase, salt)).decrypt(token))


def inventory(s) -> dict:
    mine = [t for t in Base.metadata.sorted_tables if "user_id" in t.c]
    counts = s.execute(select(*[select(func.count()).select_from(t).where(t.c.user_id == tenancy.current()).scalar_subquery() for t in mine])).one()
    tables = [{"table": t.name, "rows": n} for t, n in zip(mine, counts, strict=True)]
    def size(p: Path):
        return p.stat().st_size if p.is_file() else sum(f.stat().st_size for f in p.rglob("*") if f.is_file()) if p.exists() else 0
    if runtime.db_storage():
        from . import storage
        return {
            "tables": tables,
            "locations": [
                {"what": "Database (jobs, pipeline, settings, logs)", "where": "Postgres (DATABASE_URL)", "bytes": None, "sensitive": "contacts encrypted"},
                {"what": "Content bank (resume facts)", "where": "database, blob bank.yaml", "bytes": storage.size("bank.yaml"), "sensitive": "yes"},
                {"what": "Documents", "where": "database, blobs doc:*", "bytes": storage.size("doc:"), "sensitive": "transcript encrypted"},
                {"what": "Profile", "where": "database, blob PROFILE.yaml", "bytes": storage.size("PROFILE.yaml"), "sensitive": "yes (permit dates)"},
                {"what": "API keys", "where": "database, encrypted with JR_MASTER_KEY (set in Vercel env)", "bytes": None, "sensitive": "yes"},
            ],
            "sent_to_ai": "Job descriptions, content-bank facts, public profile skills, public company descriptions (Network). Never: transcript, permit dates, contacts' names or addresses. When you ask for an email on the Network page, that person's LinkedIn link, name and company go to Hunter.",
            "filevault": "n/a (hosted)" if runtime.CLOUD else _filevault(),
        }
    return {
        "tables": tables,
        "locations": [
            {"what": "Database (jobs, pipeline, settings, logs)", "where": str(DATA_DIR / "jobradar.db"), "bytes": size(DATA_DIR), "sensitive": "contacts encrypted"},
            {"what": "Content bank (resume facts)", "where": str(BANK_DIR), "bytes": size(BANK_DIR), "sensitive": "yes"},
            {"what": "Documents (resumes, letters, packets, library)", "where": str(DOC_DIR), "bytes": size(DOC_DIR), "sensitive": "transcript encrypted"},
            {"what": "Profile", "where": str(PROFILE_PATH), "bytes": PROFILE_PATH.stat().st_size if PROFILE_PATH.exists() else 0, "sensitive": "yes (permit dates)"},
            {"what": "API keys + encryption key", "where": "macOS Keychain, service 'job-radar'", "bytes": None, "sensitive": "yes"},
            {"what": "ChatGPT sign-in", "where": str(chatgpt.FILE), "bytes": size(chatgpt.FILE), "sensitive": "yes, never exported"},
            {"what": "Exports", "where": str(EXPORT_DIR), "bytes": size(EXPORT_DIR), "sensitive": "passphrase-encrypted"},
        ],
        "sent_to_ai": "Job descriptions, content-bank facts, public profile skills, public company descriptions (Network). Never: transcript, permit dates, contacts' names or addresses. When you ask for an email on the Network page, that person's LinkedIn link, name and company go to Hunter.",
        "filevault": _filevault(),
    }


def _filevault() -> str:
    try:
        import subprocess
        r = subprocess.run(["/usr/bin/fdesetup", "status"], capture_output=True, text=True, timeout=5)
        return r.stdout.strip() or "unknown"
    except Exception:  # noqa: BLE001
        return "unknown"


def delete_account() -> None:
    """Removes the current user completely: their data, stored files, API keys and the account itself. Never the owner."""
    uid = tenancy.current()
    if uid == tenancy.OWNER:
        raise ValueError("The owner account can't be deleted here.")
    from . import shared
    shared.leaving()
    delete_everything("DELETE EVERYTHING")
    from .models import Bill, Blob, SecretValue, SharedUse, User
    mine = tenancy.key("")  # "u<id>/", which starts every file and key of this account
    with db.engine.begin() as c:
        for col in (Blob.__table__.c.key, SecretValue.__table__.c.name):
            c.execute(col.table.delete().where(col.startswith(mine, autoescape=True)))
        for m in (SharedUse, Bill):
            c.execute(m.__table__.delete().where(m.__table__.c.user_id == uid))
        c.execute(User.__table__.delete().where(User.__table__.c.id == uid))


def delete_everything(confirm: str) -> dict:
    """Wipes the current user's jobs, pipeline, documents and content bank. Keeps the account, PROFILE.yaml, API keys,
    exports and what it used on the owner's keys (that is still owed). Other users' data is never touched."""
    if confirm != "DELETE EVERYTHING":
        raise ValueError("Type DELETE EVERYTHING to confirm")
    db.ensure()
    sqlite = db.is_sqlite()
    uid = tenancy.current()
    from .models import Blob
    with db.engine.begin() as c:
        if sqlite:
            c.exec_driver_sql("PRAGMA foreign_keys=OFF")
        for t in reversed(Base.metadata.sorted_tables):
            if "user_id" in t.c and t.name not in ("shared_use", "bills"):
                c.execute(t.delete().where(t.c.user_id == uid))
        for (k,) in c.execute(select(Blob.key)).all():
            if _mine(k) and not k.split("/", 1)[-1] == "PROFILE.yaml":
                c.execute(Blob.__table__.delete().where(Blob.__table__.c.key == k))
        if sqlite:
            c.exec_driver_sql("PRAGMA foreign_keys=ON")
    if runtime.CLOUD:
        return {"deleted": True}
    for p in (DOC_DIR, BANK_DIR):
        if p.exists():
            shutil.rmtree(p)
    return {"deleted": True}
