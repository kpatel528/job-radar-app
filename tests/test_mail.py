"""Job emails: sorting, matching to jobs, what they change, and the read-only Gmail sync. Every email here is made up."""
from datetime import date, datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app import cron, db, mail
from app.models import Application, Assessment, Company, Job, JobEmail

H = {"X-JR": "1"}
T0 = datetime(2026, 12, 22, 15, 0, tzinfo=timezone.utc)


def add_job(company, title, url=None):
    with db.session_scope() as s:
        c = s.execute(select(Company).where(Company.name == company)).scalar_one_or_none()
        if not c:
            c = Company(name=company, norm_name=mail.norm_company(company))
            s.add(c)
            s.flush()
        n = len(s.execute(select(Job.id)).all())
        j = Job(company_id=c.id, title=title, norm_title=mail.norm_title(title), apply_url=url, canonical_key=f"k{n}")
        s.add(j)
        s.flush()
        return j.id


def msg(subject, text, sender="no-reply@us.greenhouse-mail.io", name="", hours=0, mid=None):
    return {"id": mid or f"{abs(hash((subject, text, hours))):x}", "at": T0 + timedelta(hours=hours), "name": name, "sender": sender, "subject": subject, "text": text}


def ingest(*messages):
    with db.session_scope() as s:
        return mail.ingest(s, list(messages))


def emails():
    with db.session_scope() as s:
        rows = s.execute(select(JobEmail).order_by(JobEmail.at, JobEmail.id)).scalars().all()
        s.expunge_all()
        return rows


def app_of(job_id):
    with db.session_scope() as s:
        a = s.execute(select(Application).where(Application.job_id == job_id)).scalar_one_or_none()
        return a and (a.stage, a.outcome, a.applied_at is not None)


@pytest.mark.parametrize("subject,text,kind", [
    ("Thank you for applying", "We have received your application for the Data Intern role. Due to volume, we may not be able to move forward with every applicant.", "confirmation"),
    ("Your application has been received!", "Candidates selected for an interview will be contacted. Applications not selected for an interview remain in our talent pool.", "confirmation"),
    ("Thank you", "Thank you for your interest in the ML Intern position. We will contact you if your experience matches. If you are selected, we will schedule an interview.", "confirmation"),
    ("Your application for ML Intern at Acme", "Thank you for your interest in Acme and for taking the time to apply for the ML Intern position.", "confirmation"),
    ("Your application for ML Intern at Acme", "Thank you for your interest in joining Acme! We appreciate the time you took to apply for a role with us.", "confirmation"),
    ("Thank you for your interest", "Thank you for taking the time to apply to the Analyst role. After careful consideration, we've decided to move forward with other candidates.", "rejection"),
    ("Application update", "The role has been filled, and we will not be moving forward with your application at this time.", "rejection"),
    ("Follow-up", "We regret to inform you that we have decided to pursue other candidates for the Analyst position.", "rejection"),
    ("Thank you for applying", "Thank you for applying for the Analyst role. We have determined that the credentials of other candidates may better fit our needs.", "rejection"),
    ("Next steps", "Good news about the Developer Intern role! We would like to speak with you. Please schedule a 30 minute call with our recruiter.", "interview"),
    ("Next steps", "We are moving forward with your application for the Data Intern position. We invite you to a first interview.", "interview"),
    ("Coding challenge", "Thank you for applying to the Software Intern role. Please complete the HackerRank assessment within 5 days.", "assessment"),
    ("Your application", "Thank you for your application for the Analyst Co-op position. Please ensure your resume and transcript have been uploaded.", "action"),
    ("Action required", "Your application is incomplete for the Data Intern role.", "action"),
    ("An offer", "We are pleased to offer you the position of Data Intern.", "offer"),
])
def test_an_email_is_sorted_by_what_it_says(subject, text, kind):
    assert mail.classify("careers@acme.example", subject, mail.clean(text))[0] == kind


@pytest.mark.parametrize("sender,subject,text", [
    ("noreply@glassdoor.com", "Data Analyst role at Acme: you would be a great fit!", "Apply now! We received your application preferences for this role."),
    ("acme-jobnotification@noreply.jobs2web.com", "New jobs posted from Acme", "Thank you for your interest in our position"),
    ("api@tools.example", "Application key created", "Your API key has been created for your application. The job radar App."),
    ("bank@bank.example", "Application received", "We received your credit card application."),
    ("acme@otp.workday.com", "Your verification code", "Use this verification code for your candidate account."),
    ("shop@store.example", "Boxing week", "Up to 30% off."),
])
def test_other_mail_is_left_out(sender, subject, text):
    assert mail.classify(sender, subject, text) is None


def test_the_right_opening_is_picked_by_its_number():
    four = add_job("Globex", "2027 Summer Data Analyst (4 Months)", "https://globex.wd3.myworkdayjobs.com/x/job/T/Data-Analyst_R-0000100001")
    eight = add_job("Globex", "2027 Summer Data Analyst (8 Months)", "https://globex.wd3.myworkdayjobs.com/x/job/T/Data-Analyst_R-0000100002")
    body = "We have received your application for the 2027 Summer Data Analyst ({} Months) role (Req ID R-{} )."
    out = ingest(msg("Thank You For Applying!", body.format(8, "0000100002"), "globex@myworkday.com"), msg("Thank You For Applying!", body.format(4, "0000100009"), "globex@myworkday.com", hours=1))
    assert out["new"] == 2 and out["matched"] == 1  # the second is another opening: not guessed
    assert app_of(eight) == ("Applied", None, True) and app_of(four) is None


def test_a_job_listed_twice_goes_to_the_listing_you_applied_with():
    add_job("Globex", "Data Science Internship (10001)", "https://jobs.globex.example/10001")
    mine = add_job("Globex International", "Data Science Internship")
    with db.session_scope() as s:
        s.add(Application(job_id=mine, stage="Applied", applied_at=T0 - timedelta(minutes=3)))
    ingest(msg("Thank you", "Thank you for your application for the role of Data Science Internship (10001).", "jobs@globex.example", "Globex Careers"))
    add_job("Hooli", "Software Engineer Academy", "https://jobs.hooli.example/100002")
    mine2, other = add_job("Hooli", "New Grad 2027: Software Engineer Academy"), add_job("Hooli", "Data Engineer Academy 2027")
    with db.session_scope() as s:
        s.add_all([Application(job_id=x, stage="Applied", applied_at=T0 + timedelta(hours=2)) for x in (mine2, other)])
    ingest(msg("Thanks for applying to Software Engineer - Hooli Sports Academy (Req ID 100002) at Hooli!", "We've received your application.", "jobs@hooli.example", "Hooli", 2))
    assert [e.job_id for e in emails()] == [mine, mine2]


def test_a_company_that_signs_with_its_initials_is_matched_by_the_moment_you_applied():
    j = add_job("Arrow, Birch & Cole Financial", "Data Engineer - Private Markets")
    text = "Thank you for submitting an application for the Data Engineer, Private Markets opportunity."
    ingest(msg("Thank you for applying!", text, "noreply@abcgroup.example"))
    assert emails()[0].job_id is None  # the title alone isn't proof
    with db.session_scope() as s:
        s.add(Application(job_id=j, stage="Applied", applied_at=T0 + timedelta(hours=5)))
    ingest(msg("Thank you for applying!", text, "noreply@abcgroup.example", hours=5))
    assert emails()[1].job_id == j


def test_company_and_title_are_read_from_the_usual_wordings():
    d = mail.details
    assert d("", "x@us.greenhouse-mail.io", "Your application for Software Engineering Intern 2027 (Toronto) at Hoo", "Hi") == ("Hoo", "Software Engineering Intern 2027 (Toronto)")
    assert d("", "acme@myworkday.com", "Thanks for applying to the AI Co-op Student - R00100003 at Acme International!", "") == ("Acme International", "AI Co-op Student")
    assert d("Globex Hiring Team", "no-reply@ashbyhq.com", "Hello", "We received your application for the AI/ML Engineer Intern (2027) role.") == ("Globex", "AI/ML Engineer Intern (2027)")
    assert d("Kelp Communications", "mail@hire.lever.co", "Thanks", "Thank you for applying for the Embedded Intern (May 2027) (4 - 12 months) position at Kelp.") == (
        "Kelp Communications", "Embedded Intern (May 2027) (4 - 12 months)")
    assert d("Acme", "jobs@acme.example", "Acme Careers", "Thank you for your interest in Acme Drilling. We have received your application for the open Data Developer Intern position.")[1] == "Data Developer Intern"
    assert d("Acme", "jobs@acme.example", "Next step", "Thanks for your interest in joining us as a  Data Science Internship . As the next step, we invite you.")[1] == "Data Science Internship"
    assert d("LinkedIn", "jobs-noreply@linkedin.com", "Sam, your application was sent to Initech", "Your application was sent to Initech\nAI Analyst (New Grad)\nInitech\nEdmonton") == ("Initech", "AI Analyst (New Grad)")


@pytest.mark.parametrize("text,want", [("Complete the screening by: 29-Dec-2026", date(2026, 12, 29)), ("by January 4", date(2027, 1, 4)), ("before Dec 30th, 2026", date(2026, 12, 30)),
                                       ("within 5 days", date(2026, 12, 27)), ("within 48 hours", date(2026, 12, 24)), ("no date", None), ("by 31-Feb-2027", None)])
def test_due_dates(text, want):
    assert mail.due_date(text, T0) == want


def test_an_invitation_moves_the_job_forward_and_a_rejection_waits_for_you():
    from app.main import app
    j = add_job("Globex", "Data Science Internship")
    got = msg("Thank you for your application", "We received your application for the Data Science Internship role.", "jobs@globex.example", "Globex Careers")
    inv = msg("You are invited", "Thanks for your interest in the Data Science Internship position. We invite you to complete an interview with our team.\nComplete it by: 29-Dec-2026",
              "jobs@globex.example", "Globex Careers", 1)
    ingest(got, inv)
    assert app_of(j) == ("Interviewing", None, True)
    first, second = emails()
    assert first.done and not second.done and second.due == "2026-12-29"
    with db.session_scope() as s:
        assert [t.done for t in s.execute(select(Assessment)).scalars()] == [False]
    assert ingest(got, inv)["new"] == 0  # reading them again changes nothing
    ingest(msg("Update", "We will not be moving forward with your application for the Data Science Internship role.", "jobs@globex.example", "Globex Careers", 48))
    assert app_of(j) == ("Interviewing", None, True)
    c = TestClient(app, base_url="https://testserver", headers=H)
    ids = {e["category"]: e["id"] for e in c.get("/api/emails").json()["emails"]}
    assert c.get("/api/status").json()["emails_todo"] == 2
    assert c.post(f"/api/emails/{ids['interview']}/reject").status_code == 400
    assert c.post(f"/api/emails/{ids['rejection']}/reject").json() == {"ok": True}
    assert app_of(j) == ("Closed", "Rejected", True)
    c.post(f"/api/emails/{ids['interview']}/done")
    with db.session_scope() as s:
        assert s.execute(select(Assessment)).scalar_one().done
    assert c.get("/api/status").json()["emails_todo"] == 0


def test_an_unmatched_email_can_be_linked_or_corrected():
    from app.main import app
    a, b = add_job("Acme", "Software Developer Intern, Web Platform"), add_job("Acme", "Software Developer Intern, Mobile Platform")
    ingest(msg("Thank you for applying", "We received your application for the Software Developer Intern role.", "jobs@acme.example", "Acme"))
    c = TestClient(app, base_url="https://testserver", headers=H)
    e = c.get("/api/emails").json()["emails"][0]
    assert e["job_id"] is None and {x["id"] for x in e["likely"]} == {a, b}  # two could fit: it asks
    assert c.post(f"/api/emails/{e['id']}/link", json={"job_id": a}).status_code == 200 and app_of(a) == ("Applied", None, True)
    c.post(f"/api/emails/{e['id']}/link", json={"job_id": b})
    assert app_of(b) == ("Applied", None, True)
    with db.session_scope() as s:
        assert s.execute(select(Application).where(Application.job_id == a)).scalar_one().archived  # it existed only because of the wrong link
    assert c.post(f"/api/emails/{e['id']}/link", json={"company": "", "title": "x"}).status_code == 400
    new = c.post(f"/api/emails/{e['id']}/link", json={"company": "Hooli", "title": "Data Intern"}).json()
    assert app_of(new["job_id"]) == ("Applied", None, True)


def test_verifying_an_account_is_settled_by_the_confirmation():
    ingest(msg("Verify your candidate account", "Click to verify your candidate account.", "acme@otp.workday.com"),
           msg("Thank you", "Thank you for your application for the role of Data Intern.", "acme@myworkday.com", hours=1))
    assert [(e.category, e.done) for e in emails()] == [("action", True), ("confirmation", True)]
    verify = "Click to verify your candidate account."
    ingest(msg("Verify your candidate account", verify, "acme@otp.workday.com", hours=1.01), msg("Verify your candidate account", verify, "hooli@otp.workday.com", hours=1.02))
    assert {e.sender: e.done for e in emails()[2:]} == {"acme@otp.workday.com": True, "hooli@otp.workday.com": False}  # another employer's stays open


# ---------------- Gmail ----------------
class Box:
    """A stand-in for Gmail's IMAP server that refuses anything but reading."""
    raw = (b"From: Acme Careers <jobs@acme.example>\r\nSubject: Thank you for applying\r\nDate: Tue, 22 Dec 2026 10:00:00 -0500\r\nContent-Type: text/html; charset=utf-8\r\n\r\n"
           b"<style>.x{color:red}</style><p>We have received your application for the Data Intern role.</p><a href='https://evil.example/x'>go</a>")

    def __init__(self, *a, **k):
        self.log = []

    def login(self, u, p):
        self.log.append(p)
        if p != "abcdefghijklmnop":
            raise mail.imaplib.IMAP4.error("AUTHENTICATIONFAILED secret detail")

    def list(self):
        return "OK", [b'(\\HasNoChildren) "/" "INBOX"', b'(\\HasNoChildren \\All) "/" "[Gmail]/All Mail"']

    def select(self, folder, readonly=False):
        assert readonly and folder == '"[Gmail]/All Mail"'
        return "OK", [b"1"]

    def uid(self, cmd, *a):
        if cmd == "SEARCH":
            Box.query = a[1]
            return "OK", [b"7"]
        assert cmd == "FETCH" and "PEEK" in a[1]
        if "HEADER" in a[1]:
            return "OK", [(b"1 (X-GM-MSGID 1885523298581491757 UID 7 BODY[HEADER.FIELDS (FROM SUBJECT)] {9}", self.raw.split(b"\r\nDate")[0] + b"\r\n\r\n"), b")"]
        return "OK", [(b"1 (UID 7 BODY[] {9}", self.raw), b")"]

    def logout(self):
        pass


def test_the_morning_sync_reads_gmail_once_and_read_only(monkeypatch):
    keys = {"gmail_address": "me@gmail.example", "gmail_app_password": "abcd efgh ijkl mnop"}
    monkeypatch.setattr(mail.secrets, "get", keys.get)
    monkeypatch.setattr(mail.imaplib, "IMAP4_SSL", Box)
    j = add_job("Acme", "Data Intern")
    seven = datetime(2026, 12, 25, 12, 5, tzinfo=timezone.utc)  # 7:05 in Toronto
    assert cron.emails_due(seven - timedelta(minutes=10)) is None
    assert cron.emails_due(seven)["matched"] == 1 and "after:2026/12/18" in Box.query
    assert app_of(j) == ("Applied", None, True)
    e = emails()[0]
    assert e.message_id == "1a2ab9733bac302d" and "evil" not in f"{e.why}{e.subject}"
    assert cron.emails_due(seven + timedelta(hours=1)) is None
    assert cron.emails_due(seven + timedelta(days=1))["new"] == 0 and "after:2026/12/23" in Box.query


def test_a_refused_password_is_explained_and_never_repeated(monkeypatch):
    from app.main import app
    keys = {"gmail_address": "me@gmail.example", "gmail_app_password": "wrong"}
    monkeypatch.setattr(mail.secrets, "get", keys.get)
    monkeypatch.setattr(mail.secrets, "stored", keys.get)  # the Test button looks only at the account's own key
    monkeypatch.setattr(mail.imaplib, "IMAP4_SSL", Box)
    seven = datetime(2026, 12, 25, 12, 5, tzinfo=timezone.utc)
    assert cron.emails_due(seven)["status"] == "error"
    assert cron.emails_due(seven + timedelta(hours=1)) is None  # not hammered with a password that doesn't work
    c = TestClient(app, base_url="https://testserver", headers=H)
    r = c.get("/api/emails").json()
    assert "app password" in r["error"] and "wrong" not in r["error"] and "secret detail" not in r["error"]
    assert c.post("/api/secrets/gmail_app_password/test").json()["ok"] is False


def test_without_gmail_the_page_says_so():
    from app.main import app
    c = TestClient(app, base_url="https://testserver", headers=H)
    assert c.get("/api/emails").json()["connected"] is False and c.post("/api/emails/sync").status_code == 400
    assert cron.emails_due(datetime(2026, 12, 25, 12, 5, tzinfo=timezone.utc)) is None


def test_the_pipeline_shows_what_an_email_changed_and_when_it_is_due():
    from app.main import app
    add_job("Globex", "Data Intern")
    ingest(msg("Coding test", "Thank you for applying for the Data Intern role. Please complete the HackerRank assessment within 5 days.", "jobs@globex.example", "Globex"))
    c = TestClient(app, base_url="https://testserver", headers=H)
    a = c.get("/api/applications").json()["applications"][0]
    assert a["stage"] == "Assessment" and a["mail"]["category"] == "assessment" and a["next"]["kind"] == "due"
    c.post(f"/api/emails/{a['mail']['id']}/done")
    a = c.get("/api/applications").json()["applications"][0]
    assert a["next"] is None and a["mail"]["done"]
    # moving by hand, and back out of Closed without a leftover outcome
    c.patch(f"/api/applications/{a['id']}", json={"stage": "Closed", "outcome": "Rejected"})
    c.patch(f"/api/applications/{a['id']}", json={"stage": "Assessment", "outcome": ""})
    a = c.get("/api/applications").json()["applications"][0]
    assert (a["stage"], a["outcome"]) == ("Assessment", None)
