"""Blob storage in the database (cloud / shared mode). Pass the caller session for transactional reads and writes."""
from __future__ import annotations

from . import db, memo, tenancy
from .models import Blob


def get(key: str, s=None) -> bytes | None:
    key = tenancy.key(key)
    if s is not None:
        b = s.get(Blob, key)
        return bytes(b.data) if b else None
    data = memo.get("file", key)
    if data is memo.MISSING:
        with db.session_scope() as s:
            b = s.get(Blob, key)
            data = bytes(b.data) if b else None
        if len(data or b"") < 200_000:  # settings-sized files, not PDFs
            memo.put("file", key, data)
    return data


def _put(s, key: str, data: bytes) -> None:
    b = s.get(Blob, key)
    if b:
        b.data = data
    else:
        s.add(Blob(key=key, data=data))


def put(key: str, data: bytes, s=None) -> None:
    """Pass the caller's session to write in the same transaction (needed on SQLite, nicer on Postgres)."""
    key = tenancy.key(key)
    memo.drop("file", key)
    if s is not None:
        _put(s, key, data)
        return
    with db.session_scope() as s2:
        _put(s2, key, data)


def delete(key: str, s=None) -> None:
    key = tenancy.key(key)
    memo.drop("file", key)
    if s is not None:
        b = s.get(Blob, key)
        if b:
            s.delete(b)
            s.flush()
        return
    with db.session_scope() as s2:
        b = s2.get(Blob, key)
        if b:
            s2.delete(b)


def size(prefix: str = "") -> int:
    from sqlalchemy import func, select
    with db.session_scope() as s:
        q = select(func.coalesce(func.sum(func.length(Blob.data)), 0))
        if prefix:
            q = q.where(Blob.key.startswith(prefix))
        return int(s.execute(q).scalar() or 0)
