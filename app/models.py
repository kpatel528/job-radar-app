"""Schema (SQLite locally, Postgres in the cloud). Every table holding user data has user_id; app/tenancy.py scopes it."""
from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy import JSON, Boolean, DateTime, Float, ForeignKey, Index, Integer, LargeBinary, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column, relationship

from .db import Base


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


class Setting(Base):
    __tablename__ = "settings"
    user_id: Mapped[int] = mapped_column(Integer, primary_key=True)
    key: Mapped[str] = mapped_column(String, primary_key=True)
    value: Mapped[dict] = mapped_column(JSON)


class Source(Base):
    __tablename__ = "sources"
    __table_args__ = (UniqueConstraint("user_id", "key", name="uq_sources_user_key"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(Integer, default=1)
    key: Mapped[str] = mapped_column(String)  # e.g. "github:SimplifyJobs/New-Grad-Positions"
    kind: Mapped[str] = mapped_column(String)
    config: Mapped[dict] = mapped_column(JSON, default=dict)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    international_only: Mapped[bool] = mapped_column(Boolean, default=False)
    baseline_taken_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_success_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    state: Mapped[dict] = mapped_column(JSON, default=dict)


class Run(Base):
    __tablename__ = "runs"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(Integer, default=1)
    kind: Mapped[str] = mapped_column(String)  # scheduled | manual | international | baseline
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    status: Mapped[str] = mapped_column(String, default="running")  # running|success|partial|failed
    stats: Mapped[dict] = mapped_column(JSON, default=dict)


class SourceRun(Base):
    __tablename__ = "source_runs"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(Integer, default=1)
    run_id: Mapped[int] = mapped_column(ForeignKey("runs.id"))
    source_key: Mapped[str] = mapped_column(String)
    status: Mapped[str] = mapped_column(String, default="running")
    items_seen: Mapped[int] = mapped_column(Integer, default=0)
    items_new: Mapped[int] = mapped_column(Integer, default=0)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    cost_usd: Mapped[float] = mapped_column(Float, default=0.0)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class Company(Base):
    __tablename__ = "companies"
    __table_args__ = (UniqueConstraint("user_id", "norm_name", name="uq_companies_user_norm_name"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(Integer, default=1)
    name: Mapped[str] = mapped_column(String)
    norm_name: Mapped[str] = mapped_column(String)
    watchlist: Mapped[bool] = mapped_column(Boolean, default=False)
    industry: Mapped[str | None] = mapped_column(String, nullable=True)


class Job(Base):
    __tablename__ = "jobs"
    __table_args__ = (UniqueConstraint("user_id", "canonical_key", name="uq_jobs_user_canonical_key"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(Integer, default=1)
    company_id: Mapped[int] = mapped_column(ForeignKey("companies.id"))
    company: Mapped[Company] = relationship(lazy="selectin")  # batch-load: no query per job in lists
    title: Mapped[str] = mapped_column(String)
    norm_title: Mapped[str] = mapped_column(String)
    locations: Mapped[list] = mapped_column(JSON, default=list)
    remote_scope: Mapped[str | None] = mapped_column(String, nullable=True)
    employment_type: Mapped[str | None] = mapped_column(String, nullable=True)  # internship|fulltime|parttime|contract
    term: Mapped[str | None] = mapped_column(String, nullable=True)
    posted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    first_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    last_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    deadline: Mapped[str | None] = mapped_column(String, nullable=True)
    salary_text: Mapped[str | None] = mapped_column(String, nullable=True)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    apply_url: Mapped[str | None] = mapped_column(String, nullable=True)
    norm_url: Mapped[str | None] = mapped_column(String, nullable=True, index=True)
    requisition_id: Mapped[str | None] = mapped_column(String, nullable=True)
    canonical_key: Mapped[str] = mapped_column(String)
    sponsorship: Mapped[str | None] = mapped_column(String, nullable=True)
    status: Mapped[str] = mapped_column(String, default="open")  # open|closed|stale
    last_checked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    check_result: Mapped[str | None] = mapped_column(String, nullable=True)  # live | maybe_closed | error
    verified_source: Mapped[bool] = mapped_column(Boolean, default=False)
    is_new: Mapped[bool] = mapped_column(Boolean, default=False)  # surfaced as new (not baseline)
    first_run_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    reopened: Mapped[bool] = mapped_column(Boolean, default=False)
    international: Mapped[bool] = mapped_column(Boolean, default=False)
    # scoring (latest)
    track: Mapped[str | None] = mapped_column(String, nullable=True)
    relevance: Mapped[float | None] = mapped_column(Float, nullable=True)
    breakdown: Mapped[dict] = mapped_column(JSON, default=dict)
    eligibility: Mapped[str | None] = mapped_column(String, nullable=True)  # ok|unclear|no
    eligibility_reasons: Mapped[list] = mapped_column(JSON, default=list)
    priority: Mapped[str | None] = mapped_column(String, nullable=True)  # High|Medium|Low
    flags: Mapped[list] = mapped_column(JSON, default=list)
    extraction: Mapped[dict] = mapped_column(JSON, default=dict)
    explanation: Mapped[dict] = mapped_column(JSON, default=dict)
    top_pick_run_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    dismissed: Mapped[bool] = mapped_column(Boolean, default=False)
    notified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # browser extension (app/autopilot.py)
    direct_url: Mapped[str | None] = mapped_column(String, nullable=True)  # the employer's own posting, when apply_url is a job board
    auto_state: Mapped[str | None] = mapped_column(String, nullable=True)  # closed|needs|ready|applied|skipped|error
    auto_note: Mapped[str | None] = mapped_column(String, nullable=True)
    auto_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    auto_resume_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    ahead_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)  # app/advance.py last tried this job
    ahead_failures: Mapped[int] = mapped_column(Integer, default=0)
    ahead_note: Mapped[str | None] = mapped_column(String, nullable=True)
    sources: Mapped[list[JobSource]] = relationship(back_populates="job", cascade="all, delete-orphan", lazy="selectin")


class JobSource(Base):
    __tablename__ = "job_sources"
    __table_args__ = (UniqueConstraint("user_id", "source_key", "source_job_id", name="uq_job_sources_user_source"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(Integer, default=1)
    job_id: Mapped[int] = mapped_column(ForeignKey("jobs.id"))
    job: Mapped[Job] = relationship(back_populates="sources")
    source_key: Mapped[str] = mapped_column(String)
    source_job_id: Mapped[str] = mapped_column(String)
    source_url: Mapped[str | None] = mapped_column(String, nullable=True)
    seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    baseline: Mapped[bool] = mapped_column(Boolean, default=False)


class Application(Base):
    __tablename__ = "applications"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(Integer, default=1)
    job_id: Mapped[int] = mapped_column(ForeignKey("jobs.id"), unique=True)
    job: Mapped[Job] = relationship(lazy="selectin")
    stage: Mapped[str] = mapped_column(String, default="Saved")
    outcome: Mapped[str | None] = mapped_column(String, nullable=True)
    interested: Mapped[bool] = mapped_column(Boolean, default=False)
    applied_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    contact_enc: Mapped[str | None] = mapped_column(Text, nullable=True)  # encrypted JSON {name,email,notes}
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    archived: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    jd_snapshot: Mapped[str | None] = mapped_column(Text, nullable=True)
    deadline: Mapped[str | None] = mapped_column(String, nullable=True)
    first_response_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    resume_version_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    outcome_details: Mapped[str | None] = mapped_column(Text, nullable=True)


class ApplicationEvent(Base):
    __tablename__ = "application_events"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(Integer, default=1)
    application_id: Mapped[int] = mapped_column(ForeignKey("applications.id"))
    at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    kind: Mapped[str] = mapped_column(String)
    detail: Mapped[dict] = mapped_column(JSON, default=dict)


class LLMCall(Base):
    __tablename__ = "llm_calls"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(Integer, default=1)
    at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    provider: Mapped[str] = mapped_column(String)
    model: Mapped[str] = mapped_column(String)
    task: Mapped[str] = mapped_column(String)
    tokens_in: Mapped[int] = mapped_column(Integer, default=0)
    tokens_out: Mapped[int] = mapped_column(Integer, default=0)
    est_cost: Mapped[float] = mapped_column(Float, default=0.0)
    cost: Mapped[float] = mapped_column(Float, default=0.0)
    status: Mapped[str] = mapped_column(String, default="ok")


class BudgetEntry(Base):
    __tablename__ = "budget_ledger"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(Integer, default=1)
    at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    category: Mapped[str] = mapped_column(String)  # ai | data
    amount: Mapped[float] = mapped_column(Float)
    note: Mapped[str | None] = mapped_column(String, nullable=True)


class AuditLog(Base):
    __tablename__ = "audit_log"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(Integer, default=1)
    at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    kind: Mapped[str] = mapped_column(String)
    detail: Mapped[dict] = mapped_column(JSON, default=dict)


class Notification(Base):
    __tablename__ = "notifications"
    __table_args__ = (UniqueConstraint("user_id", "dedup_key", name="uq_notifications_user_dedup_key"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(Integer, default=1)
    channel: Mapped[str] = mapped_column(String)
    dedup_key: Mapped[str] = mapped_column(String)
    payload: Mapped[dict] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    deliver_after: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)


# ---------------- M5: pipeline detail ----------------
class Interview(Base):
    __tablename__ = "interviews"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(Integer, default=1)
    application_id: Mapped[int] = mapped_column(ForeignKey("applications.id", ondelete="CASCADE"))
    round: Mapped[str] = mapped_column(String, default="Round 1")
    kind: Mapped[str | None] = mapped_column(String, nullable=True)  # phone / technical / behavioral / onsite / final
    at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    location: Mapped[str | None] = mapped_column(String, nullable=True)
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    outcome: Mapped[str | None] = mapped_column(String, nullable=True)
    calendar_reminder_dismissed: Mapped[bool] = mapped_column(Boolean, default=False)


class Assessment(Base):
    __tablename__ = "assessments"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(Integer, default=1)
    application_id: Mapped[int] = mapped_column(ForeignKey("applications.id", ondelete="CASCADE"))
    kind: Mapped[str] = mapped_column(String, default="Online assessment")
    due_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    done: Mapped[bool] = mapped_column(Boolean, default=False)
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)


class JobEmail(Base):
    """An email about an application (app/mail.py). Its text is not kept, only the sentence that decided the category."""
    __tablename__ = "job_emails"
    __table_args__ = (UniqueConstraint("user_id", "message_id", name="uq_job_emails_user_message"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(Integer, default=1)
    message_id: Mapped[str] = mapped_column(String)  # Gmail's own ID, as in its web address
    at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    sender: Mapped[str] = mapped_column(String)
    sender_name: Mapped[str | None] = mapped_column(String, nullable=True)
    subject: Mapped[str] = mapped_column(String)
    category: Mapped[str] = mapped_column(String)  # action|interview|assessment|offer|rejection|confirmation
    confirms: Mapped[bool] = mapped_column(Boolean, default=False)  # it proves the application was received
    company: Mapped[str | None] = mapped_column(String, nullable=True)
    title: Mapped[str | None] = mapped_column(String, nullable=True)
    why: Mapped[str | None] = mapped_column(Text, nullable=True)
    due: Mapped[str | None] = mapped_column(String, nullable=True)  # YYYY-MM-DD
    job_id: Mapped[int | None] = mapped_column(ForeignKey("jobs.id", ondelete="SET NULL"), nullable=True)
    application_id: Mapped[int | None] = mapped_column(ForeignKey("applications.id", ondelete="SET NULL"), nullable=True)
    assessment_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    likely: Mapped[list] = mapped_column(JSON, default=list)  # job IDs to choose from when the match isn't certain
    done: Mapped[bool] = mapped_column(Boolean, default=False)


class Lead(Base):
    """A company worth writing to (app/network.py)."""
    __tablename__ = "leads"
    __table_args__ = (UniqueConstraint("user_id", "norm_name", name="uq_leads_user_norm_name"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(Integer, default=1)
    norm_name: Mapped[str] = mapped_column(String)
    name: Mapped[str] = mapped_column(String)
    mode: Mapped[str] = mapped_column(String, default="near")  # near|remote
    town: Mapped[str | None] = mapped_column(String, nullable=True)
    website: Mapped[str | None] = mapped_column(String, nullable=True)
    linkedin: Mapped[str | None] = mapped_column(String, nullable=True)  # their page's name, from their own website; "" when it links to none
    size: Mapped[str | None] = mapped_column(String, nullable=True)
    what: Mapped[str | None] = mapped_column(Text, nullable=True)
    hiring: Mapped[str | None] = mapped_column(String, nullable=True)
    source: Mapped[str | None] = mapped_column(String, nullable=True)
    source_url: Mapped[str | None] = mapped_column(String, nullable=True)
    score: Mapped[int] = mapped_column(Integer, default=0)
    reasons: Mapped[list] = mapped_column(JSON, default=list)
    status: Mapped[str] = mapped_column(String, default="new")  # new|picked|skipped|no
    note: Mapped[str | None] = mapped_column(String, nullable=True)
    refuses: Mapped[bool] = mapped_column(Boolean, default=False)  # the site says no unsolicited messages
    checked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class Contact(Base):
    """Someone at a company in `leads`. The name and address are encrypted; the draft says [name]."""
    __tablename__ = "contacts"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(Integer, default=1)
    lead_id: Mapped[int] = mapped_column(ForeignKey("leads.id", ondelete="CASCADE"))
    mode: Mapped[str] = mapped_column(String, default="near")
    kind: Mapped[str] = mapped_column(String, default="person")  # person|inbox|search
    role: Mapped[str | None] = mapped_column(String, nullable=True)
    who_enc: Mapped[str | None] = mapped_column(Text, nullable=True)
    source_url: Mapped[str | None] = mapped_column(String, nullable=True)  # the page that names them
    found_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    status: Mapped[str] = mapped_column(String, default="new")  # new|sent|replied|no|skipped|bounced
    picked_on: Mapped[str | None] = mapped_column(String, nullable=True)  # YYYY-MM-DD, the day it was shown
    contacted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    channel: Mapped[str | None] = mapped_column(String, nullable=True)  # gmail (sent from here)|email|linkedin
    follow_ups: Mapped[int | None] = mapped_column(Integer, nullable=True)  # sent so far, two at most
    last_sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)  # the latest follow-up
    replied_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    message: Mapped[dict | None] = mapped_column(JSON, nullable=True)


class Event(Base):
    """Something to go to, from a published calendar (app/events.py)."""
    __tablename__ = "events"
    __table_args__ = (UniqueConstraint("user_id", "uid", name="uq_events_user_uid"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(Integer, default=1)
    uid: Mapped[str] = mapped_column(String)
    title: Mapped[str] = mapped_column(String)
    starts_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    ends_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    place: Mapped[str | None] = mapped_column(String, nullable=True)
    url: Mapped[str | None] = mapped_column(String, nullable=True)
    host: Mapped[str | None] = mapped_column(String, nullable=True)
    why: Mapped[str | None] = mapped_column(String, nullable=True)  # Careers|Tech
    link: Mapped[str | None] = mapped_column(String, nullable=True)  # set when a company you know is hosting
    source: Mapped[str | None] = mapped_column(String, nullable=True)
    status: Mapped[str] = mapped_column(String, default="new")  # new|going|hidden
    gone: Mapped[bool] = mapped_column(Boolean, default=False)  # no longer in its calendar


class Reminder(Base):
    __tablename__ = "reminders"
    __table_args__ = (UniqueConstraint("user_id", "dedup_key", name="uq_reminders_user_dedup_key"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(Integer, default=1)
    application_id: Mapped[int | None] = mapped_column(ForeignKey("applications.id", ondelete="CASCADE"), nullable=True)
    kind: Mapped[str] = mapped_column(String)
    dedup_key: Mapped[str] = mapped_column(String)
    due_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    message: Mapped[str] = mapped_column(Text)
    ping: Mapped[bool] = mapped_column(Boolean, default=False)
    ignore_quiet: Mapped[bool] = mapped_column(Boolean, default=False)
    needs_confirm: Mapped[bool] = mapped_column(Boolean, default=False)  # e.g. "closed?" / "no response?"
    snoozed_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    done: Mapped[bool] = mapped_column(Boolean, default=False)


# ---------------- M6: documents and resume studio ----------------
class Document(Base):
    __tablename__ = "documents"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(Integer, default=1)
    application_id: Mapped[int | None] = mapped_column(ForeignKey("applications.id", ondelete="SET NULL"), nullable=True)
    kind: Mapped[str] = mapped_column(String)  # resume, cover_letter, packet, jd_snapshot, transcript, certificate, reference, portfolio, answers, other
    name: Mapped[str] = mapped_column(String)
    path: Mapped[str | None] = mapped_column(String, nullable=True)  # relative to documents/
    sha256: Mapped[str | None] = mapped_column(String, nullable=True)
    encrypted: Mapped[bool] = mapped_column(Boolean, default=False)
    status: Mapped[str] = mapped_column(String, default="draft")  # draft / approved / frozen / submitted
    meta: Mapped[dict] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class BankCandidate(Base):
    """A bullet extracted from an old resume, awaiting owner approval before entering the content bank."""
    __tablename__ = "bank_candidates"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(Integer, default=1)
    source: Mapped[str] = mapped_column(String)
    trust: Mapped[int] = mapped_column(Integer, default=3)  # 1 skill bank, 2 finished .tex, 3 old resumes
    entry_title: Mapped[str] = mapped_column(String)
    entry_id: Mapped[str | None] = mapped_column(String, nullable=True)
    text: Mapped[str] = mapped_column(Text)
    group_key: Mapped[str] = mapped_column(String)
    tags: Mapped[list] = mapped_column(JSON, default=list)
    conflicts: Mapped[list] = mapped_column(JSON, default=list)
    status: Mapped[str] = mapped_column(String, default="pending")  # pending / approved / rejected
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class AIOutput(Base):
    """Saved outputs of on-request AI features (prep, STAR, networking drafts, digests, bake-off)."""
    __tablename__ = "ai_outputs"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(Integer, default=1)
    kind: Mapped[str] = mapped_column(String)
    job_id: Mapped[int | None] = mapped_column(ForeignKey("jobs.id", ondelete="SET NULL"), nullable=True)
    model: Mapped[str | None] = mapped_column(String, nullable=True)
    content: Mapped[dict] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


# ---------------- cloud / shared storage ----------------
class Blob(Base):
    """Files kept in the database in cloud/shared mode: bank.yaml, PROFILE.yaml, documents (doc:<n>)."""
    __tablename__ = "blobs"
    key: Mapped[str] = mapped_column(String, primary_key=True)
    data: Mapped[bytes] = mapped_column(LargeBinary)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)


class SecretValue(Base):
    """API keys entered in the web UI when the Keychain isn't available. Value is Fernet-encrypted with JR_MASTER_KEY."""
    __tablename__ = "secret_values"
    name: Mapped[str] = mapped_column(String, primary_key=True)
    value_enc: Mapped[str] = mapped_column(Text)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)


class Task(Base):
    """A long action (search, tailoring, model comparison) the page can leave and come back to."""
    __tablename__ = "tasks"
    id: Mapped[str] = mapped_column(String, primary_key=True)  # made by the page, so it can poll before the reply arrives
    user_id: Mapped[int] = mapped_column(Integer, default=1)
    kind: Mapped[str] = mapped_column(String)
    label: Mapped[str] = mapped_column(String, default="")
    status: Mapped[str] = mapped_column(String, default="running")  # running | done | error
    result: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class RateLimit(Base):
    """Uses of something in one time window (app/security.py). Not personal: the key is an account number or a hashed address."""
    __tablename__ = "rate_limits"
    key: Mapped[str] = mapped_column(String, primary_key=True)
    window_no: Mapped[int] = mapped_column(Integer, primary_key=True)
    n: Mapped[int] = mapped_column(Integer, default=0)
    expires: Mapped[int] = mapped_column(Integer, index=True)


class SchemaState(Base):
    """Which version of the tables this database already has, so a cold start can skip checking them (app/db.py)."""
    __tablename__ = "schema_state"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    fingerprint: Mapped[str] = mapped_column(String)


class User(Base):
    """An account. User 1 is the owner (password from JR_PASSWORD); others sign up with email + password."""
    __tablename__ = "users"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    email: Mapped[str] = mapped_column(String, unique=True)
    pw_hash: Mapped[str | None] = mapped_column(String, nullable=True)  # scrypt; None for the owner
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    last_login_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    disabled: Mapped[bool] = mapped_column(Boolean, default=False)
    sessions_from: Mapped[int] = mapped_column(Integer, default=0, server_default="0")  # unix time; sign-ins older than this have ended
    recovery_hash: Mapped[str | None] = mapped_column(String, nullable=True)  # the code that sets a new password; works once
    reset_hash: Mapped[str | None] = mapped_column(String, nullable=True)  # a link the owner made for them; works once
    reset_until: Mapped[int | None] = mapped_column(Integer, nullable=True)  # unix time
    share: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")  # the owner lets them use the owner's API keys (app/shared.py)
    share_cap: Mapped[float] = mapped_column(Float, default=5.0, server_default="5")  # at most this many dollars a month
    share_ok: Mapped[dict | None] = mapped_column(JSON, nullable=True)  # what they accepted: {at, cap, most, jobs, price}


class SharedUse(Base):
    """One paid request an account made with the owner's key. It goes on that person's bill."""
    __tablename__ = "shared_use"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(Integer, default=1)
    at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    month: Mapped[str] = mapped_column(String)  # 2027-01, Toronto time
    what: Mapped[str] = mapped_column(String)  # shared.LABELS
    provider: Mapped[str] = mapped_column(String)
    units: Mapped[int] = mapped_column(Integer, default=1)  # requests, or TheirStack credits
    amount: Mapped[float] = mapped_column(Float)  # US dollars
    __table_args__ = (Index("ix_shared_use_user_month", "user_id", "month"),)


class Bill(Base):
    """A finished month's total for one account. Never changes once made, except when the owner marks it paid."""
    __tablename__ = "bills"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(Integer, default=1)
    month: Mapped[str] = mapped_column(String)
    lines: Mapped[list] = mapped_column(JSON, default=list)
    cents: Mapped[int] = mapped_column(Integer)
    closed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    paid_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    __table_args__ = (UniqueConstraint("user_id", "month", name="uq_bills_user_month"),)


# ---------------- indexes for the lists people open most ----------------
# Every query is limited to one account (app/tenancy.py), so user_id comes first.
Index("ix_jobs_user_status_relevance", Job.user_id, Job.status, Job.relevance)
Index("ix_jobs_user_first_seen", Job.user_id, Job.first_seen_at)
Index("ix_jobs_user_auto", Job.user_id, Job.auto_at)
Index("ix_jobs_company", Job.company_id)
Index("ix_job_sources_job", JobSource.job_id)
Index("ix_applications_user_updated", Application.user_id, Application.updated_at)
Index("ix_application_events_application", ApplicationEvent.application_id)
Index("ix_interviews_application", Interview.application_id)
Index("ix_assessments_application", Assessment.application_id)
Index("ix_documents_user_kind", Document.user_id, Document.kind, Document.id)
Index("ix_documents_application", Document.application_id)
Index("ix_runs_user_started", Run.user_id, Run.started_at)
Index("ix_source_runs_run", SourceRun.run_id)
Index("ix_llm_calls_user_at", LLMCall.user_id, LLMCall.at)
Index("ix_budget_ledger_user_at", BudgetEntry.user_id, BudgetEntry.at)
Index("ix_audit_log_kind_at", AuditLog.kind, AuditLog.at)
Index("ix_notifications_user_sent", Notification.user_id, Notification.sent_at)
Index("ix_reminders_user_due", Reminder.user_id, Reminder.done, Reminder.due_at)
Index("ix_tasks_user_started", Task.user_id, Task.started_at)
Index("ix_bank_candidates_user_status", BankCandidate.user_id, BankCandidate.status)
Index("ix_leads_user_mode_status", Lead.user_id, Lead.mode, Lead.status, Lead.score)
Index("ix_contacts_lead", Contact.lead_id)
Index("ix_contacts_user_picked", Contact.user_id, Contact.picked_on)
Index("ix_ai_outputs_user_kind", AIOutput.user_id, AIOutput.kind, AIOutput.id)
