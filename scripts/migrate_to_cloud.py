"""Copy this Mac's Job Radar data into the cloud Postgres database (run once, by you).

    .venv/bin/python scripts/migrate_to_cloud.py --new-key            # writes JR_MASTER_KEY + CRON_SECRET to .env.cloud
    DATABASE_URL='postgresql://…' .venv/bin/python scripts/migrate_to_cloud.py

What it copies: jobs, pipeline, reminders, settings, bank candidates, AI outputs, the content bank, your resume
template, PROFILE.yaml and documents. Encrypted fields are re-encrypted with JR_MASTER_KEY (read from .env.cloud or
the environment). Your transcript and other sensitive documents are NOT copied unless you add --include-sensitive.
API keys are not copied: paste them into Settings → Keys on the website.
"""
from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
ENV_FILE = ROOT / ".env.cloud"


def load_env_file():
    if ENV_FILE.exists():
        for line in ENV_FILE.read_text().splitlines():
            if "=" in line and not line.startswith("#"):
                k, v = line.split("=", 1)
                os.environ.setdefault(k.strip(), v.strip())


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--new-key", action="store_true", help="create .env.cloud with a new JR_MASTER_KEY and CRON_SECRET")
    ap.add_argument("--include-sensitive", action="store_true", help="also copy transcript / encrypted documents")
    ap.add_argument("--no-profile", action="store_true", help="don't copy PROFILE.yaml")
    ap.add_argument("--force", action="store_true", help="copy even if the cloud database already has jobs")
    a = ap.parse_args()

    if a.new_key:
        import secrets as pysecrets

        from cryptography.fernet import Fernet
        if ENV_FILE.exists():
            sys.exit(".env.cloud already exists; delete it first if you really want new keys (old encrypted data would become unreadable).")
        ENV_FILE.write_text(f"JR_MASTER_KEY={Fernet.generate_key().decode()}\nCRON_SECRET={pysecrets.token_urlsafe(32)}\n")
        os.chmod(ENV_FILE, 0o600)
        print(f"Wrote {ENV_FILE.name} (keys not shown). Paste both lines into Vercel → Settings → Environment Variables.")
        return

    load_env_file()
    target = os.environ.get("DATABASE_URL") or os.environ.get("POSTGRES_URL")
    mk = os.environ.get("JR_MASTER_KEY")
    if not target or not mk:
        sys.exit("Set DATABASE_URL (from Neon / Vercel Storage) and JR_MASTER_KEY (.env.cloud) first.")

    from cryptography.fernet import Fernet
    from sqlalchemy import create_engine, func, select, text

    # 1) read local data with the Keychain key (local mode)
    saved = {k: os.environ.pop(k) for k in ("DATABASE_URL", "POSTGRES_URL", "JR_MASTER_KEY") if k in os.environ}
    from app import bank, config, db, documents, secrets
    from app.models import Application, Base, Blob, Document, Job, SecretValue
    db.init()
    local_engine = db.engine
    local_f = secrets._fernet()
    cloud_f = Fernet(mk.encode())
    settings_row = None
    os.environ.update(saved)

    from app import runtime
    url = runtime.database_url()
    tgt = create_engine(url)
    Base.metadata.create_all(tgt)
    with tgt.connect() as c:
        n = c.execute(select(func.count()).select_from(Job.__table__)).scalar()
    if n and not a.force:
        sys.exit(f"The cloud database already has {n} jobs. Use --force to copy anyway (rows with the same id are skipped).")

    skip = {SecretValue.__tablename__, Blob.__tablename__}
    copied = {}
    with local_engine.connect() as src, tgt.begin() as dst:
        for t in Base.metadata.sorted_tables:
            if t.name in skip:
                continue
            rows = [dict(r._mapping) for r in src.execute(t.select())]
            if t.name == Application.__tablename__:
                for r in rows:
                    if r.get("contact_enc"):
                        r["contact_enc"] = cloud_f.encrypt(local_f.decrypt(r["contact_enc"].encode())).decode()
            if t.name == Document.__tablename__:
                kept = []
                for r in rows:
                    if r["encrypted"] and not a.include_sensitive:
                        continue
                    raw = (documents.DOC_DIR / r["path"]).read_bytes() if not r["path"].startswith("db:") else None
                    if raw is None:
                        continue
                    data = local_f.decrypt(raw) if r["encrypted"] else raw
                    payload = cloud_f.encrypt(data) if r["encrypted"] else data
                    key = f"doc:{r['id']}"
                    dst.execute(Blob.__table__.insert().values(key=key, data=payload))
                    r["path"] = "db:" + key
                    kept.append(r)
                rows = kept
            if t.name == "settings":
                settings_row = rows
            have = set()
            pk = [c.name for c in t.primary_key.columns]
            if a.force and pk:
                have = {tuple(r) for r in dst.execute(select(*[t.c[k] for k in pk]))}
            rows = [r for r in rows if tuple(r[k] for k in pk) not in have]
            if rows:
                dst.execute(t.insert(), rows)
            copied[t.name] = len(rows)
        # Postgres: move id sequences past the copied ids
        if tgt.dialect.name == "postgresql":
            for t in Base.metadata.sorted_tables:
                if "id" in t.c and t.c.id.primary_key and t.c.id.autoincrement:
                    dst.execute(text(f"SELECT setval(pg_get_serial_sequence('{t.name}','id'), COALESCE((SELECT MAX(id) FROM {t.name}), 1))"))

        def put(key: str, data: bytes):
            dst.execute(Blob.__table__.delete().where(Blob.key == key))
            dst.execute(Blob.__table__.insert().values(key=key, data=data))

        if bank.BANK_PATH.exists():
            put("bank.yaml", bank.BANK_PATH.read_bytes())
        if not a.no_profile and config.PROFILE_PATH.exists():
            put("PROFILE.yaml", config.PROFILE_PATH.read_bytes())
        # resume template / base .tex named in Settings
        for row in settings_row or []:
            latex = (row.get("value") or {}).get("latex", {}) if isinstance(row.get("value"), dict) else {}
            for k in ("template_tex", "base_resume_tex"):
                p = Path(latex.get(k) or "").expanduser()
                if latex.get(k) and p.exists():
                    put("file:" + p.name, p.read_bytes())

    print("Copied rows:", ", ".join(f"{k} {v}" for k, v in copied.items() if v))
    print("Also copied: content bank" + ("" if a.no_profile else ", PROFILE.yaml") + ", resume template, documents"
          + ("" if a.include_sensitive else " (sensitive documents skipped)"))
    print("Next: open the website → Settings → Keys, and paste your API keys.")


if __name__ == "__main__":
    main()
