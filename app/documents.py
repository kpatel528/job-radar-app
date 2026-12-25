"""Local document storage under documents/ (gitignored). Sensitive files (transcript) are Fernet-encrypted at rest."""
from __future__ import annotations

import hashlib
import io
import tempfile
from pathlib import Path

from . import secrets
from .config import ROOT
from .models import Document

DOC_DIR = ROOT / "documents"
SENSITIVE_KINDS = {"transcript"}


def sha256(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def folder(application_id: int | None) -> Path:
    p = DOC_DIR / (f"app_{application_id}" if application_id else "library")
    p.mkdir(parents=True, exist_ok=True)
    return p


def store(s, kind: str, name: str, data: bytes, application_id: int | None = None, meta: dict | None = None,
          encrypt: bool | None = None, status: str = "draft") -> Document:
    enc = (kind in SENSITIVE_KINDS) if encrypt is None else encrypt
    payload = secrets._fernet().encrypt(data) if enc else data
    from . import runtime
    if runtime.db_storage():
        from . import storage
        d = Document(kind=kind, name=name, path="", sha256=sha256(data), encrypted=enc,
                     application_id=application_id, meta=meta or {}, status=status)
        s.add(d)
        s.flush()
        d.path = f"db:doc:{d.id}"
        storage.put(f"doc:{d.id}", payload, s)
        return d
    base = folder(application_id)
    safe = "".join(ch if ch.isalnum() or ch in "._-" else "_" for ch in name)[:80]
    path = base / safe
    i = 2
    while path.exists():
        path = base / f"{Path(safe).stem}_{i}{Path(safe).suffix}"
        i += 1
    path.write_bytes(payload)
    d = Document(kind=kind, name=name, path=str(path.relative_to(DOC_DIR)), sha256=sha256(data), encrypted=enc,
                 application_id=application_id, meta=meta or {}, status=status)
    s.add(d)
    s.flush()
    return d


def _raw(d: Document) -> bytes:
    if d.path.startswith("db:"):
        from sqlalchemy.orm import object_session

        from . import storage, tenancy
        from .models import Blob
        s = object_session(d)
        b = s.get(Blob, tenancy.key(d.path[3:], d.user_id)) if s is not None else None
        raw = bytes(b.data) if b is not None else (None if s is not None else storage.get(d.path[3:]))
        if raw is None:
            raise FileNotFoundError(d.name)
        return raw
    return (DOC_DIR / d.path).read_bytes()


def remove(d: Document) -> None:
    if d.path.startswith("db:"):
        from sqlalchemy.orm import object_session

        from . import storage
        storage.delete(d.path[3:], object_session(d))
    else:
        (DOC_DIR / d.path).unlink(missing_ok=True)


def read(d: Document) -> bytes:
    raw = _raw(d)
    return secrets._fernet().decrypt(raw) if d.encrypted else raw


def merge_pdfs(s, docs: list[Document], application_id: int | None, name: str) -> Document:
    from pypdf import PdfReader, PdfWriter

    w = PdfWriter()
    for d in docs:
        if not d.name.lower().endswith(".pdf"):
            raise ValueError(f"{d.name} is not a PDF")
        for p in PdfReader(io.BytesIO(read(d))).pages:
            w.add_page(p)
    buf = io.BytesIO()
    w.write(buf)
    has_sensitive = any(d.encrypted for d in docs)
    return store(s, "packet", name, buf.getvalue(), application_id, meta={"parts": [d.id for d in docs]}, encrypt=has_sensitive)


def tmp_pdf(d: Document) -> Path:
    t = Path(tempfile.mkstemp(suffix=".pdf")[1])
    t.write_bytes(read(d))
    return t
