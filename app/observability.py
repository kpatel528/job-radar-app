"""Observability: structured JSON request logs, request ids, Prometheus metrics and health probes.

- Every request gets an X-Request-ID (kept if the caller sent one) and one JSON log line on stdout:
  {"event": "request", "request_id", "method", "route", "status", "duration_ms"}. Vercel, Docker and Kubernetes
  all collect stdout, so the same logs work everywhere.
- GET /metrics serves Prometheus text format. Two kinds of numbers:
  * per-process counters/histograms (requests, latency) - exact on one server, per-instance on serverless;
  * business gauges read from the database at scrape time (jobs, runs, AI spend, background tasks), so they are
    correct no matter how many instances are running.
  Locally /metrics is open (the app only listens on 127.0.0.1); in the cloud it needs the cron secret as a
  bearer token, so job data never leaks.
- GET /healthz (liveness: the process answers) and GET /readyz (readiness: the database answers), used by Docker
  HEALTHCHECK and Kubernetes probes.
"""
from __future__ import annotations

import hmac
import json
import logging
import sys
import time
import uuid
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from threading import Lock

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import PlainTextResponse
from sqlalchemy import func, select, text

from . import db, runtime

router = APIRouter()

# ---------------- logs ----------------
log = logging.getLogger("jobradar")
class _Stdout(logging.StreamHandler):
    """Writes to whatever sys.stdout is at the time (servers and test runners swap it)."""
    @property
    def stream(self):
        return sys.stdout

    @stream.setter
    def stream(self, _):
        pass


if not log.handlers:
    h = _Stdout()
    h.setFormatter(logging.Formatter("%(message)s"))
    log.addHandler(h)
    log.setLevel(logging.INFO)
    log.propagate = False


def log_event(event: str, **fields) -> None:
    log.info(json.dumps({"ts": datetime.now(timezone.utc).isoformat(timespec="milliseconds"), "event": event, **fields},
                        default=str, separators=(",", ":")))


# ---------------- in-process metrics ----------------
BUCKETS = (0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0, 10.0, 30.0, 60.0, 300.0)
_lock = Lock()
_requests: dict[tuple, int] = defaultdict(int)          # (method, route, status) -> count
_hist: dict[tuple, list] = {}                            # (method, route) -> [bucket counts..., sum, count]
_started = time.time()


def _route(request: Request) -> str:
    """The route template ('/api/jobs/{job_id}'), never the raw path, so ids don't explode the label count."""
    r = request.scope.get("route")
    path = getattr(r, "path", None)
    if path:
        return path
    p = request.url.path
    return "/static/*" if p.startswith("/static/") else "other"


def observe(method: str, route: str, status: int, seconds: float) -> None:
    with _lock:
        _requests[(method, route, str(status))] += 1
        h = _hist.setdefault((method, route), [0] * len(BUCKETS) + [0.0, 0])
        for i, b in enumerate(BUCKETS):
            if seconds <= b:
                h[i] += 1
        h[-2] += seconds
        h[-1] += 1


async def middleware(request: Request, call_next):
    rid = request.headers.get("x-request-id") or uuid.uuid4().hex[:16]
    rid = "".join(c for c in rid if c.isalnum() or c in "-_")[:64] or uuid.uuid4().hex[:16]
    t0 = time.perf_counter()
    status = 500
    try:
        response = await call_next(request)
        status = response.status_code
        response.headers["X-Request-ID"] = rid
        return response
    finally:
        secs = time.perf_counter() - t0
        route = _route(request)
        observe(request.method, route, status, secs)
        if route not in ("/metrics", "/healthz", "/readyz", "/static/*"):
            log_event("request", request_id=rid, method=request.method, route=route, status=status,
                      duration_ms=round(secs * 1000, 1))


# ---------------- Prometheus text format ----------------
def _esc(v: str) -> str:
    return str(v).replace("\\", "\\\\").replace("\n", "\\n").replace('"', '\\"')


def _labels(**kv) -> str:
    return "{" + ",".join(f'{k}="{_esc(v)}"' for k, v in kv.items()) + "}" if kv else ""


class _Out:
    def __init__(self):
        self.lines: list[str] = []

    def metric(self, name: str, kind: str, help_: str, samples: list[tuple[dict, float]]):
        self.lines += [f"# HELP {name} {help_}", f"# TYPE {name} {kind}"]
        self.lines += [f"{name}{_labels(**lbl)} {float(v):g}" for lbl, v in samples]


def _business(out: _Out) -> None:
    from .models import BudgetEntry, Job, LLMCall, Run, SourceRun, Task
    now = datetime.now(timezone.utc)
    month = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    with db.session_scope() as s:
        rows = s.execute(select(Job.status, Job.eligibility, func.count()).group_by(Job.status, Job.eligibility)).all()
        out.metric("jobradar_jobs", "gauge", "Jobs in the database by status and eligibility.",
                   [({"status": st or "unknown", "eligibility": el or "unknown"}, n) for st, el, n in rows])
        new24 = s.scalar(select(func.count()).select_from(Job).where(Job.first_seen_at >= now - timedelta(days=1))) or 0
        out.metric("jobradar_jobs_new_24h", "gauge", "Jobs first seen in the last 24 hours.", [({}, new24)])
        runs = s.execute(select(Run.status, func.count()).where(Run.started_at >= now - timedelta(days=7)).group_by(Run.status)).all()
        out.metric("jobradar_runs_7d", "gauge", "Search runs started in the last 7 days, by status.", [({"status": st}, n) for st, n in runs])
        last = s.scalar(select(func.max(Run.finished_at)).where(Run.status.in_(("success", "partial"))))
        if last:
            last = last if last.tzinfo else last.replace(tzinfo=timezone.utc)
            out.metric("jobradar_last_successful_run_timestamp_seconds", "gauge", "When the last successful search finished.",
                       [({}, last.timestamp())])
        src = s.execute(select(SourceRun.source_key, SourceRun.status, func.count()).where(SourceRun.started_at >= now - timedelta(days=1))
                        .group_by(SourceRun.source_key, SourceRun.status)).all()
        out.metric("jobradar_source_runs_24h", "gauge", "Source fetches in the last 24 hours by source and status.",
                   [({"source": k.split(":")[0], "status": st}, n) for k, st, n in src])
        spend = s.execute(select(BudgetEntry.category, func.coalesce(func.sum(BudgetEntry.amount), 0.0)).where(BudgetEntry.at >= month)
                          .group_by(BudgetEntry.category)).all()
        out.metric("jobradar_spend_month_usd", "gauge", "Money spent this calendar month, by category (ai, data).",
                   [({"category": c}, v) for c, v in spend])
        calls = s.execute(select(LLMCall.task, LLMCall.model, func.count(), func.coalesce(func.sum(LLMCall.cost), 0.0))
                          .where(LLMCall.at >= month).group_by(LLMCall.task, LLMCall.model)).all()
        out.metric("jobradar_ai_calls_month", "gauge", "AI calls this month by task and model.",
                   [({"task": t, "model": m}, n) for t, m, n, _ in calls])
        out.metric("jobradar_ai_cost_month_usd", "gauge", "AI cost this month by task and model.",
                   [({"task": t, "model": m}, c) for t, m, _, c in calls])
        errs = s.scalar(select(func.count()).select_from(LLMCall).where(LLMCall.at >= now - timedelta(days=1), LLMCall.status != "ok")) or 0
        out.metric("jobradar_ai_errors_24h", "gauge", "AI calls that failed in the last 24 hours.", [({}, errs)])
        tasks = s.execute(select(Task.kind, Task.status, func.count()).where(Task.started_at >= now - timedelta(days=1))
                          .group_by(Task.kind, Task.status)).all()
        out.metric("jobradar_tasks_24h", "gauge", "Background tasks started in the last 24 hours by kind and status.",
                   [({"kind": k, "status": st}, n) for k, st, n in tasks])


def render() -> str:
    out = _Out()
    with _lock:
        reqs = sorted(_requests.items())
        hist = {k: list(v) for k, v in _hist.items()}
    out.metric("jobradar_http_requests_total", "counter", "HTTP requests handled by this process.",
               [({"method": m, "route": r, "status": st}, n) for (m, r, st), n in reqs])
    out.lines += ["# HELP jobradar_http_request_duration_seconds Request latency.", "# TYPE jobradar_http_request_duration_seconds histogram"]
    for (m, r), h in sorted(hist.items()):
        for i, b in enumerate(BUCKETS):
            out.lines.append(f"jobradar_http_request_duration_seconds_bucket{_labels(method=m, route=r, le=f'{b:g}')} {h[i]}")
        out.lines.append(f"jobradar_http_request_duration_seconds_bucket{_labels(method=m, route=r, le='+Inf')} {h[-1]}")
        out.lines.append(f"jobradar_http_request_duration_seconds_sum{_labels(method=m, route=r)} {h[-2]:g}")
        out.lines.append(f"jobradar_http_request_duration_seconds_count{_labels(method=m, route=r)} {h[-1]}")
    out.metric("jobradar_process_uptime_seconds", "gauge", "Seconds since this process started.", [({}, time.time() - _started)])
    out.metric("jobradar_info", "gauge", "Deployment mode.", [({"mode": "cloud" if runtime.CLOUD else "local"}, 1)])
    try:
        _business(out)
        up = 1
    except Exception as e:  # noqa: BLE001 - metrics must still answer when the database doesn't
        log_event("metrics_db_error", error=str(e)[:200])
        up = 0
    out.metric("jobradar_database_up", "gauge", "1 if the database answered the metrics queries.", [({}, up)])
    return "\n".join(out.lines) + "\n"


def _authorized(request: Request) -> bool:
    if not runtime.CLOUD:
        return True
    secret = runtime.metrics_token() or runtime.cron_secret()
    auth = request.headers.get("authorization", "")
    return bool(secret) and hmac.compare_digest(auth.encode(), f"Bearer {secret}".encode())


@router.get("/metrics")
def metrics(request: Request):
    if not _authorized(request):
        raise HTTPException(401)
    return PlainTextResponse(render(), media_type="text/plain; version=0.0.4; charset=utf-8")


@router.api_route("/healthz", methods=["GET", "HEAD"])  # HEAD for uptime monitors
def healthz():
    return {"ok": True}


@router.api_route("/readyz", methods=["GET", "HEAD"])
def readyz():
    try:
        with db.session_scope() as s:
            s.execute(text("SELECT 1"))
    except Exception as e:  # noqa: BLE001
        raise HTTPException(503, "database unavailable") from e
    return {"ok": True}
