"""Track long actions so the page never has to sit and wait.

The page makes a task id, starts the action, and polls GET /api/tasks/{id}. The action itself still runs inside its
request (Vercel freezes background threads once a response is sent), but sync endpoints keep running when the browser
navigates away or reloads, and the result lands here for the page to pick up."""
from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone

from fastapi import HTTPException

from . import db
from .models import Task

_ID = re.compile(r"^[A-Za-z0-9-]{8,64}$")


def run(task_id: str | None, kind: str, label: str, fn):
    """Run fn() and record its outcome under task_id (if given). Returns fn's result; re-raises its error."""
    if not task_id:
        return fn()
    if not _ID.match(task_id):
        raise HTTPException(400, "bad task id")
    with db.session_scope() as s:
        if s.get(Task, task_id):
            raise HTTPException(409, "task already started")
        s.add(Task(id=task_id, kind=kind, label=label[:200]))
    try:
        out = fn()
    except HTTPException as e:
        _finish(task_id, "error", None, str(e.detail))
        raise
    except Exception as e:  # noqa: BLE001
        _finish(task_id, "error", None, str(e)[:500] or e.__class__.__name__)
        raise
    _finish(task_id, "done", out if isinstance(out, dict) else {"value": out}, None)
    return out


def _finish(task_id: str, status: str, result, error):
    with db.session_scope() as s:
        t = s.get(Task, task_id)
        if t:
            t.status, t.result, t.error, t.finished_at = status, result, error, datetime.now(timezone.utc)


def get(task_id: str) -> dict:
    with db.session_scope() as s:
        t = s.get(Task, task_id)
        if not t:
            raise HTTPException(404, "task not found")
        if t.status == "running" and datetime.now(timezone.utc) - t.started_at.replace(tzinfo=t.started_at.tzinfo or timezone.utc) > timedelta(minutes=6):
            t.status, t.error = "error", "This took too long and was stopped. Try again."
        return {"id": t.id, "kind": t.kind, "label": t.label, "status": t.status, "result": t.result, "error": t.error,
                "started_at": t.started_at.isoformat(), "finished_at": t.finished_at.isoformat() if t.finished_at else None}


def prune(s, days: int = 14) -> None:
    from sqlalchemy import delete
    s.execute(delete(Task).where(Task.started_at < datetime.now(timezone.utc) - timedelta(days=days)))
