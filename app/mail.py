"""Job emails: read the mailbox (read-only), keep only what is about an application, sort it, and tie it to the job.

Rules only, no AI: the text of an email never leaves this app, and only the sender, subject, date and the one sentence that
decided the category are stored. An email is data: nothing in it is followed, and its links are never stored or opened.

What an email may change by itself: a confirmation marks the job Applied; an interview or test invitation moves it forward.
A rejection only asks: the application closes when the owner confirms.
"""
from __future__ import annotations

import email
import email.policy
import html
import imaplib
import re
from datetime import date, datetime, time, timedelta, timezone
from email.utils import parseaddr, parsedate_to_datetime
from html.parser import HTMLParser

from sqlalchemy import select

from . import secrets
from .config import TZ
from .models import Application, ApplicationEvent, Assessment, Company, Job, JobEmail
from .normalize import norm_company, norm_title

TO_DO = ("action", "interview", "assessment", "offer", "rejection")  # these wait for the owner; confirmations don't
PRE_APPLY = ("Saved", "Preparing", "Ready to apply")
ORDER = [*PRE_APPLY, "Applied", "Assessment", "Interviewing", "Offer", "Closed"]
MAX_PER_SYNC = 300


class MailError(Exception):
    """A problem the owner can fix. The text is shown as it is, so it never holds a password."""

    def __init__(self, msg: str, login: bool = False):
        super().__init__(msg)
        self.login = login


# ---------------- text ----------------
class _Text(HTMLParser):
    SKIP = {"style", "script", "head", "title"}
    BREAK = {"p", "div", "br", "tr", "li", "h1", "h2", "h3", "h4", "table"}

    def __init__(self):
        super().__init__()
        self.out: list[str] = []
        self.skip = 0

    def handle_starttag(self, tag, attrs):
        self.skip += tag in self.SKIP
        if tag in self.BREAK:
            self.out.append("\n")

    def handle_endtag(self, tag):
        self.skip -= tag in self.SKIP and self.skip > 0
        if tag in self.BREAK:
            self.out.append("\n")

    def handle_data(self, data):
        if not self.skip:
            self.out.append(data)


def html_text(raw: str) -> str:
    p = _Text()
    p.feed(raw)
    return "".join(p.out)


def clean(text: str) -> str:
    """Readable lines: no web addresses, invisible padding or repeated spaces."""
    t = html.unescape(text or "").replace("\r", "")
    t = re.sub(r"[\u034f\u00ad\u200b-\u200f\u2060\ufeff]", "", t).replace("\u2019", "'").replace("\u00a0", " ")
    t = re.sub(r"(?:https?://|www\.)[^\s)>\]]+", " ", t)
    lines = [re.sub(r"[ \t|]+", " ", x).strip() for x in t.split("\n")]
    return "\n".join(x for x in lines if x)


# ---------------- what kind of email ----------------
ATS = re.compile(r"(?:myworkday|otp\.workday|greenhouse|lever\.co|ashbyhq|smartrecruiters|icims|taleo|successfactors|bamboohr|jobvite|applytojob|"
                 r"workable|recruitee|teamtailor|breezy|avature|dayforce|ultipro|ukg\.|eightfold|phenom|njoyn|amazon\.jobs|hackerrank|codesignal|"
                 r"hirevue|codility|testgorilla|indeedapply)", re.I)
ALERT_FROM = re.compile(r"jobalert|match\.indeed|glassdoor|jobnotification|jobs2web|csjobs\.ca|jobright|wellfound|weworkremotely|ziprecruiter|"
                        r"(?:notifications|messages|invitations|jobalerts|news)-noreply@linkedin|simplify\.jobs|joinhandshake", re.I)
ALERT_SUBJECT = re.compile(r"\bnew jobs?\b|\bjob alerts?\b|\bjobs? (?:posted|for you|picked)|\bis hiring\b|\bapply now\b|\bgreat fit\b|\btop job matches\b", re.I)
JOBISH = re.compile(r"\b(?:role|position|careers?|recruit\w*|talent|hiring|candidate|internship|intern|co-?op|opportunity|job|engineer|developer|analyst|scientist)\b", re.I)
NOT_JOB = re.compile(r"\b(?:credit card|mortgage|loan|insurance quote|apartment|tenant|lease|study permit|api key)\b", re.I)
CODE = re.compile(r"\b(?:verification|security|one[- ]time|access|login) (?:code|passcode|password)\b", re.I)
# "If you are selected for an interview…" and "we may not be able to…" say nothing about this application.
HEDGE = re.compile(r"\b(?:if|should you|should your|may not|might not|whether|only (?:those|candidates)|candidates selected|applications not selected|in the event|"
                   r"unable to (?:respond|reply|contact)|(?:every|each) (?:applicant|candidate)|once (?:we|our|your))\b", re.I)

_ROLE = r"(?:interview|screening|phone screen|video call)"
_TEST = r"(?:assessment|coding (?:challenge|test|exercise)|online test|technical test|hackerrank|codesignal|codility|hirevue|case study|take-home)"
RULES: list[tuple[str, re.Pattern]] = [
    ("offer", re.compile(r"pleased to (?:extend|offer)|offer of employment|your offer letter|extend(?:ing)? (?:you )?an? (?:formal )?offer", re.I)),
    ("rejection", re.compile(
        r"(?:\bnot|won't) (?:to )?(?:be )?(?:able to )?(?:mov|proceed|progress|continu|advanc)(?:e|ing|\b)\w*|"
        r"(?:pursue|selected|chosen|proceed with|proceeding with|forward with|credentials of) (?:other|another) (?:candidate|applicant)|"
        r"regret to inform|(?:role|position|vacancy|requisition|opportunity) (?:has|have) (?:now )?been (?:filled|closed|cancell?ed)|"
        r"no longer (?:under consideration|being considered|considering)|you (?:were|have|are) not (?:been )?(?:selected|successful|shortlisted)|"
        r"your application (?:was|has|is) (?:not (?:been )?(?:selected|successful)|unsuccessful)|unfortunately,? (?:we|your|you|the|at this)", re.I)),
    ("interview", re.compile(
        rf"invit\w* (?:you )?(?:to|for) (?:\w+[ -]){{0,5}}{_ROLE}|(?:schedule|book|arrange|set up) (?:\w+[ -]){{0,4}}(?:{_ROLE}|call|chat|conversation)|"
        rf"your {_ROLE} (?:is|has been|with|on)|{_ROLE} (?:invitation|confirmation|details)|would (?:like|love) to (?:speak|chat|meet|talk) with you", re.I)),
    ("assessment", re.compile(rf"(?:complete|take|start|invit\w+|submit)\b[^.]{{0,60}}\b{_TEST}|{_TEST} (?:invitation|link|is ready)", re.I)),
]
ACCOUNT = re.compile(r"(?:verify|activate|confirm) your (?:candidate|careers?|applicant) account|complete setup for your candidate account|set the password for your account", re.I)
ACTION = re.compile(r"action (?:is )?(?:required|needed)|application is (?:incomplete|not complete)|(?:finish|complete|resume) your application|"
                    r"(?:please|need you to|must) (?:\w+ ){0,3}(?:upload|provide|submit|send|ensure|complete|fill)\b[^.]{0,80}"
                    r"\b(?:transcript|resume|document|references?|form|questionnaire|work permit|availability|information)", re.I)
CONFIRM = re.compile(r"(?:received|submitted|submitting|sent)[^.]{0,40}\bapplication|application[^.]{0,60}\b(?:received|submitted|sent to|is being reviewed|will be [\w ]{0,20}reviewed)|"
                     r"thank(?:s| you)[^.]{0,30} for (?:applying|your application|completing your application|the time[^.]{0,20}appl|submitting)|"
                     r"for taking the time[^.]{0,20} appl(?:y|ied)|appreciate (?:the time|you taking the time)[^.]{0,20} (?:to apply|applying)|"
                     r"thank you for your interest in (?:the|our) [^.]{3,140}(?:position|role)", re.I)


def _sentences(text: str) -> list[str]:
    return [x.strip() for x in re.split(r"(?<=[.!?])\s+|\n+", text) if x.strip()]


def _first(rx: re.Pattern, sents: list[str]) -> str | None:
    return next((x for x in sents if rx.search(x) and not HEDGE.search(x)), None)


def classify(sender: str, subject: str, text: str) -> tuple[str, str, bool] | None:
    """(category, the sentence that decided it, does it prove the application was received), or None: not about an application."""
    if ALERT_FROM.search(sender) or ALERT_SUBJECT.search(subject):
        return None
    body = text[:4000]
    both = f"{subject}\n{body}"
    ats = bool(ATS.search(sender))
    if not (ats or JOBISH.search(both)) or (not ats and NOT_JOB.search(both)) or CODE.search(subject):
        return None
    sents = [subject, *_sentences(body)]
    got = _first(CONFIRM, sents)
    for kind, rx in RULES:
        hit = _first(rx, sents)
        if hit:
            return kind, hit, bool(got)
    hit = _first(ACCOUNT, sents)
    if hit and not got:
        return "action", hit, False
    hit = _first(ACTION, sents)
    if hit:
        return "action", hit, bool(got)
    return ("confirmation", got, True) if got else None


# ---------------- what it says: job title, company, IDs, date ----------------
TITLE_WORD = re.compile(r"\b(?:intern\w*|co-?op|student|analyst|engineer\w*|developer|scientist|grad\w*|associate|specialist|assistant|technician|consultant|programmer|"
                        r"administrator|advis[eo]r|coordinator|manager|researcher|architect|tester|qa|support|trainee|program|designer|officer|data|software)\b", re.I)
_T = r"((?:(?![.!?]\s).){4,150}?)"  # a title never runs over the end of a sentence
_END = r"(?=\s+(?:role|position|opportunity|opening|job)\b)"
_TITLES = [
    re.compile(rf"(?:appl(?:y|ying|ied)|application|interest)\s+(?:for|to|in)\s+(?:the\s+)?(?:open\s+|position of\s+|role of\s+|joining us as an?\s+)?{_T}{_END}", re.I),
    re.compile(rf"(?:role|position)(?: of|:)?\s+{_T}(?=\s*(?:\.(?:\s|$)|\bat\b|\bwith\b|\bWe\b|\n|$))", re.I),
    re.compile(rf"(?:submission to|application for|applying (?:to|for)|interest in)\s+(?:the\s+|joining us as an?\s+)?{_T}(?=\s*(?:\.(?:\s|$)|!|\bat\b|\bwith\b|\n|$))", re.I),
]
_SUBJECT_AT = re.compile(r"(?:applying|application|apply|applied)\s+(?:to|for)\s+(?:the\s+)?(.{4,150})\s+at\s+(.{2,60}?)[\s!.]*$", re.I)
_COMPANY = [
    re.compile(r"(?:position|role|opportunity|application|team|applying)\s+(?:at|with|to)\s+([A-Z][\w&'. -]{1,50}?)(?=[.,!\n]|\s+(?:and|as|for|has|is|on)\b|$)"),
    re.compile(r"(?:interest in|applying to|the team at|career (?:at|with))\s+([A-Z][\w&'-]*(?:\s+(?:&\s+)?[A-Z][\w&'-]*){0,3})"),
]
_SENDER_NOISE = re.compile(r"\b(?:careers?|recruit\w*|hiring|talent|acquisition|team|hr|jobs?|no-?reply|notifications?|support|workday|mit_sh_workday_support|via .*)\b", re.I)
_IDS = re.compile(r"\(?\b(?:req(?:uisition)?|job)?\s*(?:id|#)?[:\s#-]*\b[A-Z]{0,3}[-_]?\d{5,}\s*\)?", re.I)
_MONTH = {m: i + 1 for i, m in enumerate("jan feb mar apr may jun jul aug sep oct nov dec".split())}
_M = r"(jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\.?"


def tidy_title(t: str) -> str:
    t = _IDS.sub(" ", t)
    t = re.sub(r"\((?:open|evergreen)\)", " ", t, flags=re.I)
    return re.sub(r"\s+", " ", t).strip(" -–|:,.!")[:160]


def ids_in(text: str) -> set[str]:
    return {x.lstrip("0") for x in re.findall(r"\d{5,}", text or "")}


def details(name: str, sender: str, subject: str, text: str) -> tuple[str, str]:
    """The company and job title as the email words them. Empty when it doesn't say."""
    flat = re.sub(r"\s+", " ", text[:2500])
    if "linkedin.com" in sender:  # "Your application was sent to <company>" / <title> / <company> / <place>
        co = re.search(r"sent to (.+?)$", subject)
        lines = text.split("\n")
        at = next((i for i, x in enumerate(lines) if "was sent to" in x), None)
        return (co.group(1).strip() if co else ""), (tidy_title(lines[at + 1]) if at is not None and len(lines) > at + 1 else "")
    company = title = ""
    m = _SUBJECT_AT.search(subject)
    if m:
        title, company = tidy_title(m.group(1)), m.group(2).strip()
    for src in () if title else (flat, subject):
        for rx in _TITLES:
            got = [tidy_title(x) for x in rx.findall(src)]
            title = next((x for x in got if TITLE_WORD.search(x)), "")
            if title:
                break
        if title:
            break
    if not company:
        who = re.sub(r"\s+", " ", _SENDER_NOISE.sub(" ", name)).strip(" -|@")
        local, _, host = sender.partition("@")
        if re.search(r"(?:myworkday|otp\.workday)", host):
            who = who or (local.upper() if len(local) <= 4 else local.replace("-", " ").title())
        company = who
        for rx in () if company else _COMPANY:
            m = rx.search(f"{flat}\n{subject}")
            if m and not TITLE_WORD.search(m.group(1)):
                company = m.group(1).strip()
                break
        if not company and not ATS.search(sender):
            company = host.split(".")[-2].title() if host.count(".") else ""
    return company[:80], title


def due_date(text: str, sent: datetime) -> date | None:
    """A date the email gives as the last day ("by 29-Dec-2026", "before January 4", "within 5 days")."""
    lead = r"(?:by|before|until|no later than|deadline(?: is)?|due|expires?(?: on)?)[:\s]+(?:\w+day,?\s+)?(?:the\s+)?"
    day = sent.astimezone(TZ).date()
    for rx, order in ((rf"{lead}(\d{{1,2}})(?:st|nd|rd|th)?[\s-]+{_M}(?:[\s,-]+(20\d\d))?", "dmy"), (rf"{lead}{_M}\s+(\d{{1,2}})(?:st|nd|rd|th)?(?:,?\s+(20\d\d))?", "mdy"),
                      (rf"{lead}(20\d\d)-(\d\d)-(\d\d)", "ymd")):
        m = re.search(rx, text, re.I)
        if not m:
            continue
        a, b, c = m.groups()
        try:
            if order == "ymd":
                return date(int(a), int(b), int(c))
            d, mon = (a, b) if order == "dmy" else (b, a)
            got = date(int(c or day.year), _MONTH[mon[:3].lower()], int(d))
            return got if c or got >= day - timedelta(days=30) else got.replace(year=day.year + 1)
        except ValueError:
            continue
    m = re.search(r"within (?:the next )?(\d{1,2}) (business |calendar )?(day|hour)s?", text, re.I)
    if m:
        n = int(m.group(1))
        return day + timedelta(days=max(1, n // 24) if m.group(3).lower() == "hour" else n)
    return None


# ---------------- which job ----------------
_STOP = {"the", "a", "an", "and", "of", "for", "in", "at", "to", "with"}


def _words(t: str) -> set[str]:
    return {re.sub(r"^coop$", "co-op", w) for w in norm_title((t or "").replace("Co-op", "coop").replace("co-op", "coop").replace("Co-Op", "coop")).split()} - _STOP


def similar(a: str, b: str) -> float:
    x, y = _words(tidy_title(a)), _words(tidy_title(b))
    if not x or not y:
        return 0.0
    j = len(x & y) / len(x | y)
    small = min(len(x), len(y))
    return max(j, 0.8 + 0.2 * j) if small >= 3 and (x <= y or y <= x) else j


def job_list(s) -> list[dict]:
    apps = {a.job_id: a for a in s.execute(select(Application)).scalars()}
    out = []
    for i, t, url, direct, req, dismissed, co in s.execute(select(Job.id, Job.title, Job.apply_url, Job.direct_url, Job.requisition_id, Job.dismissed, Company.name)
                                                          .join(Company, Job.company_id == Company.id)):
        out.append({"id": i, "title": t, "ids": ids_in(f"{url or ''} {direct or ''} {req or ''} {t}"), "company": co, "co": norm_company(co),
                    "nt": norm_title(t), "app": apps.get(i), "dismissed": bool(dismissed)})
    return out


def match(jobs: list[dict], *, company: str, title: str, name: str, sender: str, subject: str, text: str, at: datetime) -> tuple[int | None, list[int]]:
    """(the job this email is about, or None when that isn't certain; up to five likely jobs to choose from)."""
    def flat(x):
        return f" {re.sub(r'[^a-z0-9]+', ' ', x.lower().replace('&', ' and '))} "

    top = flat(f"{company} {name} {sender} {subject}")
    everything = top + flat(text[:1500])
    ids = ids_in(f"{subject} {text[:1500]}")
    said = norm_company(company)
    scored = []
    for j in jobs:
        co = j["co"]
        in_top = bool(co) and (f" {co} " in top or (len(co) > 5 and co.replace(" ", "") in sender.replace("-", "")) or (len(said) > 3 and f" {said} " in f" {co} "))
        named = in_top or (len(co) > 2 and f" {co} " in everything)
        sim = similar(title, j["title"]) if title else 0.0
        if len(j["nt"].split()) >= 3 and f" {flat(j['nt']).strip()} " in everything:
            sim = max(sim, 0.97)
        if ids & j["ids"] and (named or sim >= 0.5):
            scored.append((1.5, j))
        elif named and ids and j["ids"] and {len(x) for x in ids} & {len(x) for x in j["ids"]} and (sim < 0.97 or "workday" in sender):
            scored.append((0.1 * sim, j))  # the same kind of ID, but another one: another opening at this company, offered but never assumed
        elif named and sim >= 0.3:
            scored.append((sim, j))
        elif in_top and not title:
            scored.append((0.2, j))
        elif sim >= 0.95 and (len(_words(title)) >= 5 or (j["app"] is not None and j["app"].applied_at and abs(_utc(j["app"].applied_at) - at) < timedelta(minutes=10))):
            scored.append((0.9, j))  # the company goes by another name in its emails, but the title (and the moment you applied) fit
    if not scored:
        return None, []
    # The same opening is often listed twice. The listing marked as applied at that moment is the one the email is about.
    mine = []

    def bare(t):  # "New Grad 2027: Engineer Academy" and "Engineer - Academy" name the same opening
        return re.sub(r"\b(?:20\d\d|new grad\w*|summer|fall|winter|spring)\b", " ", t, flags=re.I)

    for sc, j in scored:
        a = j["app"]
        gap = abs(_utc(a.applied_at) - at) if a is not None and a.applied_at else None
        sim = max(similar(title, j["title"]), similar(bare(title), bare(j["title"]))) if title else 0.0
        if sc >= 0.3 and gap is not None and (sim >= 0.8 and gap < timedelta(days=2) or sim >= 0.45 and gap < timedelta(minutes=5)):
            mine.append(j)
    if len(mine) == 1 and not any(sc >= 1.5 and j["app"] is not None for sc, j in scored):
        likely = [mine[0]["id"], *[j["id"] for _, j in sorted(scored, key=lambda x: -x[0]) if j is not mine[0]]][:5]
        return mine[0]["id"], likely

    def rank(x):
        sc, j = x
        return (round(sc, 2), j["app"] is not None, not j["dismissed"], j["id"])

    scored.sort(key=rank, reverse=True)
    likely = [j["id"] for _, j in scored[:5]]
    best, top_job = scored[0]
    if best >= 0.7:
        tie = [j for sc, j in scored[1:] if best - sc < 0.03 and (j["nt"] != top_job["nt"] or (j["ids"] and top_job["ids"] and j["ids"].isdisjoint(top_job["ids"])))]
        if not tie or (top_job["app"] is not None and all(j["app"] is None for j in tie)):
            return top_job["id"], likely
        return None, likely
    if not title:  # "Thank you for applying!" with no title: certain only if exactly one job here was applied to around that time
        near = [j for _, j in scored if j["app"] is not None and j["app"].applied_at and j["app"].stage != "Closed"
                and abs(_utc(j["app"].applied_at) - at) < timedelta(days=2)]
        if len(near) == 1:
            return near[0]["id"], likely
    return None, likely


def _utc(d: datetime) -> datetime:
    return d if d.tzinfo else d.replace(tzinfo=timezone.utc)


# ---------------- what it changes ----------------
def apply(s, e: JobEmail) -> None:
    """Carry a matched email over to its application. Moves a stage forward only; never closes anything."""
    if not e.job_id:
        return
    a = s.execute(select(Application).where(Application.job_id == e.job_id)).scalar_one_or_none()
    if a is None:
        if e.category == "action" and not e.confirms:
            return
        a = Application(job_id=e.job_id, stage="Applied")
        s.add(a)
        s.flush()
        s.add(ApplicationEvent(application_id=a.id, at=e.at, kind="created", detail={"stage": "Applied", "by": "email"}))
    e.application_id = a.id
    stage = {"interview": "Interviewing", "assessment": "Assessment", "offer": "Offer"}.get(e.category) or ("Applied" if e.confirms or e.category == "rejection" else a.stage)
    if a.stage != "Closed" and ORDER.index(stage) > ORDER.index(a.stage):
        a.stage = stage
        s.add(ApplicationEvent(application_id=a.id, at=e.at, kind="stage", detail={"stage": stage, "by": "email"}))
    if e.confirms and not a.applied_at:
        a.applied_at = e.at
    if e.category in ("interview", "assessment", "offer", "rejection") and not a.first_response_at:
        a.first_response_at = e.at
    if e.category in ("interview", "assessment") and e.due and not e.assessment_id:  # the reminders and the calendar already know these
        t = Assessment(application_id=a.id, kind="Online interview" if e.category == "interview" else "Online assessment",
                       due_at=datetime.combine(date.fromisoformat(e.due), time(23, 59), tzinfo=TZ).astimezone(timezone.utc), notes=e.subject)
        s.add(t)
        s.flush()
        e.assessment_id = t.id
    s.add(ApplicationEvent(application_id=a.id, at=e.at, kind="email", detail={"category": e.category, "subject": e.subject}))
    a.updated_at = datetime.now(timezone.utc)


def ingest(s, messages: list[dict]) -> dict:
    """Sort and store new messages: {id, at, name, sender, subject, text}. Ones already stored are left alone."""
    known = set(s.execute(select(JobEmail.message_id)).scalars())
    jobs = job_list(s)
    out = {"read": len(messages), "new": 0, "matched": 0, "by": {}}
    for m in sorted(messages, key=lambda m: m["at"]):
        sender, subject, text = m["sender"].lower(), clean(m["subject"]).replace("\n", " ")[:300], clean(m["text"])
        if "linkedin.com" in sender:
            text = text.split("View similar jobs")[0]
        got = None if m["id"] in known else classify(sender, subject, text)
        if not got:
            continue
        kind, why, confirms = got
        company, title = details(m.get("name") or "", sender, subject, text)
        job_id, likely = match(jobs, company=company, title=title, name=m.get("name") or "", sender=sender, subject=subject, text=text, at=m["at"])
        job = next((j for j in jobs if j["id"] == job_id), None)
        due = due_date(text[:4000], m["at"]) if kind in ("action", "interview", "assessment", "offer") else None
        e = JobEmail(message_id=m["id"], at=m["at"], sender=sender[:200], sender_name=(m.get("name") or "")[:120], subject=subject, category=kind, confirms=confirms,
                     company=job["company"] if job else company, title=job["title"] if job else title, why=why[:300], due=due.isoformat() if due else None,
                     job_id=job_id, likely=likely, done=kind not in TO_DO)
        if kind == "action" and not confirms and ACCOUNT.search(f"{subject} {why}"):  # sent seconds after the confirmation: settled too
            who = sender.split("@")[0]
            e.done = any(x.sender == sender or (x.sender.split("@")[0] == who and "workday" in sender) for x in s.execute(select(JobEmail).where(
                JobEmail.confirms.is_(True), JobEmail.at <= m["at"], JobEmail.at >= m["at"] - timedelta(hours=1))).scalars())
        s.add(e)
        known.add(m["id"])
        apply(s, e)
        if e.application_id:
            job["app"] = s.get(Application, e.application_id)
            out["matched"] += 1
        if confirms:  # "verify your account" is settled once the same sender confirms the application
            who = sender.split("@")[0]
            for old in s.execute(select(JobEmail).where(JobEmail.category == "action", JobEmail.confirms.is_(False), JobEmail.done.is_(False), JobEmail.at <= m["at"])).scalars():
                if ACCOUNT.search(f"{old.subject} {old.why}") and (old.sender == sender or old.sender.split("@")[0] == who and "workday" in sender):
                    old.done = True
        s.flush()
        out["new"] += 1
        out["by"][kind] = out["by"].get(kind, 0) + 1
    return out


# ---------------- Gmail, read-only ----------------
WORDS = "application applying applied apply interview assessment candidate candidacy recruiter recruiting recruitment talent hackerrank codesignal hirevue codility offer"


def configured() -> bool:
    return bool(secrets.get("gmail_address") and secrets.get("gmail_app_password"))


def connect():
    """A signed-in mailbox opened read-only, so this can't change, mark as read or delete anything."""
    addr, pw = secrets.get("gmail_address"), secrets.get("gmail_app_password")
    if not addr or not pw:
        raise MailError("Connect Gmail first: Settings → API keys → Email.", login=True)
    try:
        box = imaplib.IMAP4_SSL("imap.gmail.com", timeout=30)
    except OSError as e:
        raise MailError("Gmail couldn't be reached. It is tried again within the hour.") from e
    try:
        box.login(addr, re.sub(r"\s", "", pw))
        folder = "INBOX"
        for line in box.list()[1] or []:
            row = (line or b"").decode(errors="replace")
            if "\\All" in row:  # All Mail: also what was archived
                folder = row.rsplit(' "/" ', 1)[-1]
        if box.select(folder, readonly=True)[0] != "OK":
            raise MailError("Gmail opened, but its mail folder didn't. In Gmail → Settings → Labels, tick “Show in IMAP” for All Mail.", login=True)
    except imaplib.IMAP4.error as e:
        close(box)
        raise MailError("Gmail refused the sign-in. Check the address, and paste a new app password.", login=True) from e
    except (MailError, OSError):
        close(box)
        raise
    return box


def close(box) -> None:
    try:
        box.logout()
    except (imaplib.IMAP4.error, OSError):  # already gone
        pass


def parse(raw: bytes, gmail_id: str) -> dict:
    m = email.message_from_bytes(raw, policy=email.policy.default)
    name, sender = parseaddr(str(m.get("From", "")))
    try:
        at = _utc(parsedate_to_datetime(str(m["Date"]))).astimezone(timezone.utc)
    except (TypeError, ValueError):
        at = datetime.now(timezone.utc)
    plain, rich = m.get_body(("plain",)), m.get_body(("html",))
    text = ""
    for part, fix in ((plain, str), (rich, html_text)):
        try:
            text = text if len(text.strip()) > 80 or part is None else fix(part.get_content())
        except (LookupError, UnicodeError, ValueError):  # an unknown text encoding
            continue
    return {"id": gmail_id, "at": at, "name": name, "sender": sender, "subject": str(m.get("Subject", "")), "text": text}


def fetch(since: date, skip: set[str]) -> list[dict]:
    """Messages since that day that mention an application, without the ones already stored."""
    box = connect()
    try:
        query = f"after:{since:%Y/%m/%d} -in:sent -in:drafts {{{WORDS}}}"
        ok, found = box.uid("SEARCH", "X-GM-RAW", f'"{query}"')
        if ok != "OK":
            raise MailError("Gmail's search didn't answer. It is tried again within the hour.")
        out = []
        uids = (found[0] or b"").split()
        for n in range(0, len(uids), 50):  # first only the sender, subject and ID, 50 at a time
            _, rows = box.uid("FETCH", b",".join(uids[n:n + 50]).decode(), "(UID X-GM-MSGID BODY.PEEK[HEADER.FIELDS (FROM SUBJECT)])")
            for row in rows or []:
                if not isinstance(row, tuple):
                    continue
                gid, uid = re.search(rb"X-GM-MSGID (\d+)", row[0]), re.search(rb"UID (\d+)", row[0])
                head = email.message_from_bytes(row[1], policy=email.policy.default)
                if not gid or not uid or f"{int(gid.group(1)):x}" in skip or ALERT_FROM.search(str(head.get("From", ""))) or ALERT_SUBJECT.search(str(head.get("Subject", ""))):
                    continue
                out.append((uid.group(1).decode(), f"{int(gid.group(1)):x}"))
        full = []
        for uid, gid in out[:MAX_PER_SYNC]:  # oldest first, so anything over the limit is picked up by the next sync
            _, rows = box.uid("FETCH", uid, "(BODY.PEEK[])")
            raw = next((r[1] for r in rows or [] if isinstance(r, tuple)), None)
            if raw:
                full.append(parse(raw, gid))
        return full
    except (imaplib.IMAP4.error, OSError) as e:
        raise MailError("Gmail stopped answering. It is tried again within the hour.") from e
    finally:
        close(box)
