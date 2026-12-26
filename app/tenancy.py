"""Who the current request (or cron pass) is acting for, and the database rules that keep users apart.

- Every table with a ``user_id`` column is filtered to the current user on every ORM query (select, get, update,
  delete), and new rows are stamped with the current user. Code never has to remember to add ``user_id``.
- Tables keyed by name (stored files, API keys) are separated by a key prefix: the owner (user 1) keeps the plain
  key, so the owner's existing data needs no migration; other users get ``u<id>/``.
- The owner is user 1: the Mac app, cron's own housekeeping and the original password login.
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from contextvars import ContextVar, copy_context

from sqlalchemy import event
from sqlalchemy.orm import Session, with_loader_criteria

OWNER = 1
_uid: ContextVar[int] = ContextVar("jr_user_id", default=OWNER)


def current() -> int:
    return _uid.get()


def is_owner() -> bool:
    return current() == OWNER


def set_current(uid: int):
    """Set for the rest of this context (a request). Returns a token for reset()."""
    return _uid.set(int(uid))


def reset(token) -> None:
    _uid.reset(token)


@contextmanager
def acting_as(uid: int):
    tok = _uid.set(int(uid))
    try:
        yield
    finally:
        _uid.reset(tok)


class Pool(ThreadPoolExecutor):
    """Worker threads that act for the same account as the code that started them. A plain thread pool would act as the owner."""
    def submit(self, fn, /, *args, **kwargs):
        return super().submit(copy_context().run, fn, *args, **kwargs)


def key(name: str, uid: int | None = None) -> str:
    """Storage / secret key for the current user."""
    uid = current() if uid is None else uid
    return name if uid == OWNER else f"u{uid}/{name}"


# ---------------- automatic scoping ----------------
_installed = False


def _tenant_classes():
    from .db import Base
    return [m.class_ for m in Base.registry.mappers if "user_id" in m.columns and m.class_.__name__ != "User"]


def install() -> None:
    """Register the session events once per process."""
    global _installed
    if _installed:
        return
    _installed = True
    classes = _tenant_classes()

    @event.listens_for(Session, "do_orm_execute")
    def _scope(state):
        if state.execution_options.get("all_users"):
            return
        if state.is_select or state.is_update or state.is_delete:
            uid = current()  # a closure variable: SQLAlchemy caches the lambda but binds uid fresh on every query
            for cls in classes:
                state.statement = state.statement.options(
                    with_loader_criteria(cls, lambda c: c.user_id == uid, include_aliases=True))

    @event.listens_for(Session, "before_flush")
    def _stamp(session, flush_context, instances):
        uid = current()
        for obj in session.new:
            if hasattr(obj, "user_id") and type(obj).__name__ != "User":
                obj.user_id = uid
