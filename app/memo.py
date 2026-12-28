"""What one page view has already read, so it isn't asked of the database again.

A page used to open a new connection for every saved key and stored file it looked at, and each of those costs several
trips. `start()` gives a GET request an empty memory that is thrown away with it, so nothing can go stale between
requests. `warm()` fills it in the page's own session: all keys in one trip, the files it needs in another.
Nothing is decrypted here: keys stay encrypted until something asks for one.
"""
from __future__ import annotations

from contextvars import ContextVar

from sqlalchemy import select

from . import runtime, tenancy

_mem: ContextVar[dict | None] = ContextVar("jr_memo", default=None)
MISSING = object()


def start():
    return _mem.set({})


def stop(token) -> None:
    _mem.reset(token)


def get(kind: str, key: str):
    """What was read before, or MISSING. `key` includes the account (tenancy.key)."""
    m = _mem.get()
    return MISSING if m is None else m.get((kind, key), MISSING)


def put(kind: str, key: str, value) -> None:
    m = _mem.get()
    if m is not None:
        m[kind, key] = value


def drop(kind: str, key: str) -> None:
    m = _mem.get()
    if m is not None:
        m.pop((kind, key), None)


def warm(s, *, settings: tuple[str, ...] = (), files: tuple[str, ...] = (), keys: bool = False) -> None:
    """Read what a page is about to need. Without a memory (a background job), only the settings are read ahead."""
    from .models import Blob, SecretValue, Setting
    if settings:  # held by the session, so its own s.get(Setting, ...) finds them
        s.info["settings"] = s.execute(select(Setting).where(Setting.user_id == tenancy.current(), Setting.key.in_(settings))).scalars().all()
    if _mem.get() is None:
        return
    if files and runtime.db_storage():
        names = [tenancy.key(f) for f in files]
        have = {k: bytes(d) for k, d in s.execute(select(Blob.key, Blob.data).where(Blob.key.in_(names))).all()}
        for n in names:
            put("file", n, have.get(n))
    if keys and runtime.master_key():
        from .secrets import KNOWN
        names = [tenancy.key(k) for k in KNOWN]
        have = dict(s.execute(select(SecretValue.name, SecretValue.value_enc).where(SecretValue.name.in_(names))).all())
        for n in names:
            put("key", n, have.get(n))
