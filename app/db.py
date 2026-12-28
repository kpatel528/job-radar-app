from __future__ import annotations

import threading
import time
from contextlib import contextmanager

from sqlalchemy import create_engine, event
from sqlalchemy.exc import DisconnectionError
from sqlalchemy.orm import DeclarativeBase, sessionmaker

from . import runtime
from .config import DATA_DIR, DB_PATH


class Base(DeclarativeBase):
    pass


def make_engine(url: str | None = None):
    if url is None:
        url = runtime.database_url()
    if url is None:
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        url = f"sqlite:///{DB_PATH}"
    if url.startswith("sqlite"):
        eng = create_engine(url, connect_args={"check_same_thread": False})

        @event.listens_for(eng, "connect")
        def _pragmas(dbapi_conn, _):
            cur = dbapi_conn.cursor()
            cur.execute("PRAGMA journal_mode=WAL")
            cur.execute("PRAGMA foreign_keys=ON")
            cur.execute("PRAGMA busy_timeout=5000")
            cur.close()
    else:  # Postgres (Neon / Vercel Postgres). Serverless: small pool, drop dead connections.
        eng = create_engine(url, pool_size=3, max_overflow=7, pool_recycle=280)
        _ping_when_idle(eng)
    return eng


IDLE = 5  # seconds. A connection used more recently than this is taken as alive.


def _ping_when_idle(eng) -> None:
    """Drop dead connections, as pool_pre_ping does, but only ask about one that has been lying around. A page that opens
    several sessions paid an extra trip for each. Wall-clock time, because a frozen serverless instance stops the other clock."""
    @event.listens_for(eng, "checkin")
    def _used(dbapi_conn, record):
        record.info["used"] = time.time()

    @event.listens_for(eng, "checkout")
    def _check(dbapi_conn, record, proxy):
        if "used" in record.info and not 0 <= time.time() - record.info["used"] < IDLE:
            try:
                alive = eng.dialect.do_ping(dbapi_conn)
            except eng.dialect.dbapi.Error:
                alive = False
            if not alive:
                raise DisconnectionError()  # the pool throws it away and hands out a new one


MIGRATION = 1  # raise when a step in _migrate changes without a change in models.py

engine = None
SessionLocal = None
_init_lock = threading.Lock()


def init(url: str | None = None):
    global engine, SessionLocal
    from . import (
        models,  # noqa: F401  (register tables)
        tenancy,
    )

    if engine is not None:
        engine.dispose()  # close the old pool's connections; Postgres allows only so many
    engine = make_engine(url)
    want = _fingerprint(engine)
    if _have_fingerprint(engine) != want:  # a new or older database; otherwise skip about 30 catalogue queries per cold start
        _migrate(engine, want)
    tenancy.install()
    SessionLocal = sessionmaker(bind=engine, expire_on_commit=False)
    return engine


def _fingerprint(eng) -> str:
    """Changes whenever a table, column, index or unique rule in models.py does (or MIGRATION below)."""
    import hashlib
    parts = [f"m{MIGRATION}", eng.dialect.name]
    for t in Base.metadata.sorted_tables:
        parts.append(t.name + ":" + ",".join(f"{c.name} {c.type.compile(dialect=eng.dialect)}" for c in t.columns))
        parts += sorted(i.name or "" for i in t.indexes) + sorted(str(c.name) for c in t.constraints if c.name)
    return hashlib.sha256("|".join(parts).encode()).hexdigest()


def _have_fingerprint(eng) -> str | None:
    from sqlalchemy import text
    from sqlalchemy.exc import OperationalError, ProgrammingError
    try:
        with eng.connect() as conn:
            return conn.execute(text("SELECT fingerprint FROM schema_state WHERE id = 1")).scalar()
    except (OperationalError, ProgrammingError):  # no such table yet
        return None


def _migrate(eng, want: str) -> None:
    """Bring the tables up to date. On Postgres one instance at a time does it (advisory lock); every step can safely run twice."""
    from sqlalchemy import text

    with eng.connect() as lock:
        if eng.dialect.name == "postgresql":
            lock.execute(text("SELECT pg_advisory_xact_lock(727401)"))  # freed when this transaction ends, also behind a connection pooler
        if _have_fingerprint(eng) == want:
            return  # another instance finished while this one waited
        Base.metadata.create_all(eng)
        _add_missing_columns(eng)
        _add_missing_indexes(eng)
        _per_user_uniques(eng)
        _ensure_owner(eng)
        with eng.begin() as conn:
            conn.execute(text("INSERT INTO schema_state (id, fingerprint) VALUES (1, :f) ON CONFLICT (id) DO UPDATE SET fingerprint = :f"), {"f": want})


def _add_missing_indexes(eng) -> None:
    for table in Base.metadata.sorted_tables:
        for ix in table.indexes:
            ix.create(eng, checkfirst=True)


def _per_user_uniques(eng):
    """Postgres: replace the old single-user unique rules (e.g. jobs.canonical_key) with (user_id, ...) ones, so two
    users can both track the same posting. Forward-only and idempotent. SQLite (the Mac app) is single-user: skipped."""
    if eng.dialect.name != "postgresql":
        return
    from sqlalchemy import UniqueConstraint, inspect, text

    insp = inspect(eng)
    with eng.begin() as conn:
        for table in Base.metadata.sorted_tables:
            wanted = [c for c in table.constraints if isinstance(c, UniqueConstraint) and "user_id" in c.columns.keys()]
            if not wanted:
                continue
            have = insp.get_unique_constraints(table.name)
            for w in wanted:
                cols = [c for c in w.columns.keys() if c != "user_id"]
                for h in have:  # the old rule: same columns without user_id
                    if sorted(h["column_names"]) == sorted(cols):
                        conn.execute(text(f'ALTER TABLE {table.name} DROP CONSTRAINT "{h["name"]}"'))
                if not any(h["name"] == w.name for h in have):
                    conn.execute(text(f'ALTER TABLE {table.name} ADD CONSTRAINT "{w.name}" UNIQUE ({", ".join(w.columns.keys())})'))


def _ensure_owner(eng):
    """User 1 is the owner; make sure the row exists so sign-ups never take id 1."""
    from sqlalchemy import text

    with eng.begin() as conn:
        if conn.execute(text("SELECT 1 FROM users WHERE id = 1")).first() is None:
            conn.execute(text("INSERT INTO users (id, email, disabled, created_at) VALUES (1, 'owner', :f, CURRENT_TIMESTAMP)"),
                         {"f": False})
        if eng.dialect.name == "postgresql":
            conn.execute(text("SELECT setval(pg_get_serial_sequence('users', 'id'), GREATEST((SELECT MAX(id) FROM users), 1))"))


def ensure():
    """Lazy init for serverless (startup events may not run on every cold start)."""
    if SessionLocal is None:
        with _init_lock:
            if SessionLocal is None:
                init()


@contextmanager
def session_scope():
    ensure()
    s = SessionLocal()
    try:
        yield s
        s.commit()
    except Exception:
        s.rollback()
        raise
    finally:
        s.close()


def is_sqlite() -> bool:
    ensure()
    return engine.dialect.name == "sqlite"


def _add_missing_columns(eng):
    """Tiny forward-only migration: add nullable columns that exist in the models but not in the DB."""
    from sqlalchemy import inspect, text

    insp = inspect(eng)
    pg = eng.dialect.name == "postgresql"
    with eng.begin() as conn:
        for table in Base.metadata.sorted_tables:
            have = {c["name"] for c in insp.get_columns(table.name)}
            for col in table.columns:
                if col.name not in have:
                    ddl_type = col.type.compile(dialect=eng.dialect)
                    default = ""
                    if col.default is not None and getattr(col.default, "is_scalar", False):
                        v = col.default.arg
                        if isinstance(v, bool):
                            default = f" DEFAULT {('true' if v else 'false') if pg else int(v)}"
                        elif isinstance(v, (int, float)):
                            default = f" DEFAULT {v}"
                        elif isinstance(v, str):
                            default = " DEFAULT '" + v.replace("'", "''") + "'"
                    conn.execute(text(f'ALTER TABLE {table.name} ADD COLUMN "{col.name}" {ddl_type}{default}'))
