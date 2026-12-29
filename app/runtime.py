"""Where the app is running and where it keeps things.

local  (default): your Mac. SQLite file, macOS Keychain, files on disk, APScheduler, no login (127.0.0.1 only).
cloud  (Vercel, or JR_MODE=cloud): Postgres from DATABASE_URL, keys encrypted in the database with JR_MASTER_KEY,
       bank/documents/profile stored in the database, Vercel Cron instead of APScheduler, password login.
shared (Mac with DATABASE_URL set): the Mac app works on the same Postgres database as the cloud app, so pdfLaTeX
       builds on the Mac show up on the website. `./run.sh --live` starts it this way (see mac_writer below).
"""
from __future__ import annotations

import os


def _env(name: str) -> str:
    return (os.environ.get(name) or "").strip()


CLOUD = bool(_env("VERCEL")) or _env("JR_MODE") == "cloud"


def database_url() -> str | None:
    url = _env("DATABASE_URL") or _env("POSTGRES_URL") or _env("JR_DATABASE_URL")
    if not url:
        return None
    if url.startswith("postgres://"):
        url = "postgresql://" + url[len("postgres://"):]
    if url.startswith("postgresql://"):
        url = "postgresql+psycopg://" + url[len("postgresql://"):]
    return url


def db_storage() -> bool:
    """Bank, documents and profile live in the database (needed whenever the cloud app must see them)."""
    return CLOUD or bool(database_url()) or _env("JR_DB_STORAGE") == "1"


def mac_writer() -> bool:
    """./run.sh --live: this Mac works on the live site's data to write with your ChatGPT plan. The site keeps doing the searches,
    sheets, emails and reminders, so nothing is done (or paid for) twice."""
    return not CLOUD and _env("JR_MAC_WRITER") == "1"


def master_key() -> str | None:
    """Fernet key that encrypts API keys and sensitive data in the database. Set in Vercel env (and on the Mac in shared mode)."""
    return _env("JR_MASTER_KEY") or None


def password() -> str | None:
    return _env("JR_PASSWORD") or None


def metrics_token() -> str | None:
    return _env("METRICS_TOKEN") or None


def cron_secret() -> str | None:
    return _env("CRON_SECRET") or None


def login_required() -> bool:
    return CLOUD or bool(password())
