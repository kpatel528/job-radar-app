"""The browser extension's API, the job-sheet sync, direct links and short resume names. No network."""
import io
import zipfile
from datetime import datetime, timedelta, timezone
from xml.sax.saxutils import escape

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app import autopilot, cron, db, direct, documents, pipeline, quick_tailor
from app.models import Application, Document, Job, Run
from app.normalize import norm_url
from app.sources.public_sheet import LAYOUTS, PublicSheet

H = {"X-JR": "1"}
NOON = datetime(2026, 12, 24, 17, 10, tzinfo=timezone.utc)  # 12:10 in Toronto


@pytest.fixture
def client():
    from app.main import app
    return TestClient(app)


@pytest.fixture
def ext(client):
    key = client.post("/api/extension/key", headers=H).json()["key"]
    return TestClient(client.app, headers={**H, "Authorization": f"Bearer {key}"})


def _job(title="Data Analyst Intern", url="https://job-boards.greenhouse.io/acme/jobs/12345", company="Acme", **kw):
    with db.session_scope() as s:
        c = pipeline.get_company(s, company)
        j = Job(company_id=c.id, title=title, norm_title=title.lower(), canonical_key=f"{title}|{url}", apply_url=url, norm_url=norm_url(url), locations=["Toronto, ON"],
                **{"posted_at": datetime.now(timezone.utc), "relevance": 80, "eligibility": "ok", **kw})
        s.add(j)
        s.flush()
        return j.id


# ---------------- the key ----------------
def test_the_key_opens_only_the_extension_addresses(client, monkeypatch):
    monkeypatch.setenv("JR_PASSWORD", "x" * 12)
    monkeypatch.setattr("app.runtime.login_required", lambda: True)
    assert client.post("/api/extension/key", headers=H).status_code == 401  # only when signed in
    key = autopilot.new_key()["key"]
    auth = {**H, "Authorization": f"Bearer {key}"}
    assert client.get("/api/ext/queue", headers=auth).status_code == 200
    assert client.get("/api/ext/queue", headers=H).status_code == 401
    wrong = key[:-1] + ("y" if key.endswith("x") else "x")
    assert client.get("/api/ext/queue", headers={**H, "Authorization": f"Bearer {wrong}"}).status_code == 401
    for path in ("/api/jobs", "/api/settings", "/api/secrets", "/api/bank", "/api/extension"):
        assert client.get(path, headers=auth).status_code in (401, 404), path
    assert client.post("/api/ext/outcome", json={"job_id": 1, "outcome": "ready"}, headers={"Authorization": f"Bearer {key}"}).status_code == 403  # no X-JR
    autopilot.new_key()
    assert client.get("/api/ext/queue", headers=auth).status_code == 401  # the old key stopped working


def test_only_a_hash_of_the_key_is_kept(client):
    from app.models import Setting
    key = client.post("/api/extension/key", headers=H).json()["key"]
    with db.session_scope() as s:
        assert key not in str([r.value for r in s.execute(select(Setting)).scalars()])
    client.delete("/api/extension/key", headers=H)
    assert client.get("/api/ext/me", headers={"Authorization": f"Bearer {key}"}).status_code == 401


# ---------------- queue and outcomes ----------------
def test_queue_order_and_what_is_left_out(ext):
    good = _job()
    abroad = _job("US Intern", "https://jobs.lever.co/x/1", international=True, relevance=99)
    unclear = _job("Maybe Intern", "https://jobs.lever.co/x/2", eligibility="unclear", relevance=95)
    for kw in ({"eligibility": "no"}, {"dismissed": True}, {"deadline": "2020-01-01"}, {"auto_state": "closed"}, {"status": "closed"}):
        _job(f"Out {kw}", f"https://jobs.lever.co/x/{list(kw)[0]}", **kw)
    done = _job("Applied Intern", "https://jobs.lever.co/x/9")
    with db.session_scope() as s:
        s.add(Application(job_id=done, stage="Applied", applied_at=datetime.now(timezone.utc)))
    assert [j["id"] for j in ext.get("/api/ext/queue").json()["jobs"]] == [good, unclear]
    assert [j["id"] for j in ext.get("/api/ext/queue?abroad=true").json()["jobs"]] == [good, unclear, abroad]


def test_newest_first_keeps_a_fresh_job_when_the_list_is_cut_short(ext):
    now = datetime.now(timezone.utc)
    old = _job("Old Intern", "https://jobs.lever.co/x/1", relevance=99, posted_at=now - timedelta(days=9))
    undated = _job("Undated Intern", "https://jobs.lever.co/x/2", relevance=98, posted_at=None)
    fresh = _job("Fresh Intern", "https://jobs.lever.co/x/3", relevance=60, posted_at=now - timedelta(hours=2))
    ids = lambda q: [j["id"] for j in ext.get("/api/ext/queue" + q).json()["jobs"]]  # noqa: E731
    assert ids("?order=newest") == [undated, fresh, old]  # no date: placed by when it was found, which is now
    assert ids("?order=newest&limit=2") == [undated, fresh]
    assert ids("?limit=1") == [old]


def test_a_closed_link_is_reported_but_the_job_is_not_closed(ext):
    jid = _job()
    assert ext.post("/api/ext/outcome", json={"job_id": jid, "outcome": "closed", "note": "Says it is no longer open"}).status_code == 200
    with db.session_scope() as s:
        j = s.get(Job, jid)
        assert j.status == "open" and j.check_result == "maybe_closed"
    assert ext.get("/api/ext/queue").json()["jobs"] == []
    rep = ext.get("/api/ext/report").json()["jobs"]
    assert rep[0]["state"] == "closed" and rep[0]["note"] == "Says it is no longer open"
    assert ext.post("/api/ext/summary", json={"run": "run-12345678"}).json()["closed"] == 1
    assert ext.post("/api/ext/outcome", json={"job_id": jid, "outcome": "hacked"}).status_code == 400


def _resume(job_id, pages=1):
    with db.session_scope() as s:
        meta = {"company": "Acme", "title": "Data Analyst Intern", "job_id": job_id, "checks": {"pages": pages}, "jd": "x"}
        tex = documents.store(s, "resume_tex", "a.tex", b"tex", meta=meta)
        pdf = documents.store(s, "resume", "PriyaMehta_Acme_Data.pdf", b"%PDF-1", meta={**meta, "tex_doc_id": tex.id})
        return tex.id, pdf.id


def test_resume_is_built_once_and_recorded_with_the_application(ext, monkeypatch):
    jid, calls = _job(), []

    def fake(body):
        calls.append(body)
        tex, pdf = _resume(jid)
        return {"tex_doc_id": tex, "pdf_doc_id": pdf, "checks": {"pages": 1}, "run": {"cost": 0.02}, "missing": []}
    monkeypatch.setattr("app.routes_studio.tailor_new", fake)
    jd = "Build SQL reports and dashboards for store managers across Canada. " * 12
    a = ext.post("/api/ext/resume", json={"job_id": jid, "jd": jd}).json()
    b = ext.post("/api/ext/resume", json={"job_id": jid, "jd": jd}).json()
    assert len(calls) == 1 and calls[0].jd == jd.strip() and a["pdf_doc_id"] == b["pdf_doc_id"] and b["reused"]
    assert ext.get(f"/api/ext/resume/{a['pdf_doc_id']}").content == b"%PDF-1"
    assert ext.post("/api/ext/outcome", json={"job_id": jid, "outcome": "applied"}).status_code == 200
    with db.session_scope() as s:
        ap = s.execute(select(Application)).scalar_one()
        assert ap.stage == "Applied" and ap.resume_version_id == a["pdf_doc_id"]
        assert s.get(Document, a["pdf_doc_id"]).status == "submitted"


def test_a_job_marked_applied_by_mistake_can_be_put_back(ext):
    jid = _job()
    tex, pdf = _resume(jid)
    with db.session_scope() as s:
        s.get(Job, jid).auto_resume_id = tex
    on_list = lambda: [j["id"] for j in ext.get("/api/ext/queue").json()["jobs"]]  # noqa: E731
    say = lambda o: ext.post("/api/ext/outcome", json={"job_id": jid, "outcome": o})  # noqa: E731
    assert say("applied").status_code == 200 and on_list() == []
    assert say("not_sent").status_code == 200 and on_list() == [jid]
    with db.session_scope() as s:
        a = s.execute(select(Application)).scalar_one()
        assert (a.stage, a.applied_at) == ("Saved", None) and s.get(Document, pdf).status == "draft"
    assert say("applied").status_code == 200 and on_list() == []  # and it can be sent for real later
    with db.session_scope() as s:
        a = s.execute(select(Application)).scalar_one()
        assert a.applied_at and s.get(Document, pdf).status == "submitted"
        a.stage = "Interviewing"
    assert say("not_sent").status_code == 409 and on_list() == []  # an answer from the employer is never thrown away


def test_every_studio_resume_is_listed_newest_version_only(ext):
    def make(company, title, pages=1):
        with db.session_scope() as s:
            tex = Document(kind="resume_tex", name="t.tex", meta={"company": company, "title": title})
            s.add(tex)
            s.flush()
            pdf = Document(kind="resume", name="PriyaMehta_RBC_Data.pdf", meta={"tex_doc_id": tex.id, "checks": {"pages": pages}})
            s.add(pdf)
            s.flush()
            return pdf.id
    make("RBC", "Data Analyst")
    new, other = make("RBC", "Data Analyst"), make("RBC", "Data Engineer")
    make("Acme", "Two pages", pages=2)
    with db.session_scope() as s:
        s.add(Document(kind="resume", name="uploaded.pdf", meta={}))
    assert [r["id"] for r in ext.get("/api/ext/resumes").json()["resumes"]] == [other, new]  # same file name, different jobs: both kept


def test_the_queue_says_which_jobs_have_a_resume(ext):
    studio, noted, two_pages, none = _job(title="Data Intern A"), _job(title="Data Intern B"), _job(title="Data Intern C"), _job(title="Data Intern D")
    with db.session_scope() as s:
        for jid, pages in ((studio, 1), (noted, 1), (two_pages, 2)):
            tex = Document(kind="resume_tex", name="t.tex", meta={"job_id": jid} if jid != noted else {})
            s.add(tex)
            s.flush()
            s.add(Document(kind="resume", name="r.pdf", sha256="x", meta={"tex_doc_id": tex.id, "checks": {"pages": pages}}))
            if jid != studio:
                s.get(Job, jid).auto_resume_id = tex.id
    got = {j["id"]: j["built"] for j in ext.get("/api/ext/queue").json()["jobs"]}
    assert got == {studio: True, noted: True, two_pages: False, none: False}


def test_extension_cannot_download_other_documents(ext):
    with db.session_scope() as s:
        t = documents.store(s, "transcript", "t.pdf", b"%PDF-secret").id
        other = documents.store(s, "resume", "old.pdf", b"%PDF-old").id
    assert ext.get(f"/api/ext/resume/{t}").status_code == 404 and ext.get(f"/api/ext/resume/{other}").status_code == 404


# ---------------- sheets ----------------
def _csv(layout, *rows):
    head = LAYOUTS[layout]["header"]
    return "\n".join([",".join(f'"{h}"' for h in head)] + [",".join(f'"{r.get(h, "")}"' for h in head) for r in rows])


GTA = {"Company": "Saputo", "Role": "Data Engineer Intern", "Location / mode": "Mississauga, ON – hybrid", "Term": "May 10 – Aug 13, 2027",
       "Posted": "2026-11-16/17 (Workday showed 'Posted Today')", "Deadline": "Not shown", "I am": "Applied", "Why it fits / flags": "private note",
       "Apply URL": "https://saputo.wd5.myworkdayjobs.com/x/job/Intern_JR68381"}


def test_gta_sheet_rows_and_private_columns():
    sh = PublicSheet("abc", "gta")
    rows = sh.parse(_csv("gta", GTA, {**GTA, "Role": "Old Intern", "Deadline": "2026-12-01", "Apply URL": "https://x.co/1"}, {"Role": "no company"}))
    assert [x.title for x in rows] == ["Data Engineer Intern", "Old Intern"]  # copied as it is, even past its deadline
    r = rows[0]
    assert r.employment_type == "internship" and r.posted_at.date().isoformat() == "2026-11-16" and "private note" not in str(r)
    with pytest.raises(Exception, match="header changed"):
        sh.parse("Name,Phone\na,b")


def test_sheet_sync_adds_only_what_is_missing(monkeypatch):
    _job("Data Engineer Intern", "https://saputo.wd5.myworkdayjobs.com/x/job/Intern_JR68381", company="Saputo")
    sh = PublicSheet("abc", "gta")
    text = _csv("gta", GTA, {**GTA, "Role": "ML Intern", "Apply URL": "https://saputo.wd5.myworkdayjobs.com/x/job/ML_JR99999"})
    monkeypatch.setattr(sh, "fetch", lambda since, st: sh.parse(text))
    first = pipeline.run_pipeline("sheets", [sh], NOON, use_ai=False)
    again = pipeline.run_pipeline("sheets", [sh], NOON + timedelta(hours=6), use_ai=False)
    assert first["new"] == 1 and again["new"] == 0  # a month-old posting is still copied, and never twice
    with db.session_scope() as s:
        assert len(s.execute(select(Job)).scalars().all()) == 2


def test_a_sheet_row_is_kept_without_a_job_word_in_its_title(monkeypatch):
    """A sheet is copied as it is: no job word, place or level rule applies, and nothing in it is hidden."""
    from app.settings_store import update_settings
    with db.session_scope() as s:
        update_settings(s, {"job_prefs": {"text": "software", "filters": {"title_terms": ["software"], "countries": ["CA"]}}, "blocked_places": ["US", "QC"]})
    site = "https://zorp.wd3.myworkdayjobs.com/x/job/Toronto/"
    base = {**GTA, "Company": "Zorp", "Location / mode": "Toronto, ON"}
    sh = PublicSheet("abc", "gta")
    text = _csv("gta", {**base, "Role": "Consultant Intern (May 2027 - 4 Months) (148594)", "Apply URL": "https://zorp.test/148594"},
                {**base, "Role": "Business Analyst, Summer 2027 (Co-op) - 4 Months (R100034906)", "Apply URL": site + "BA-4_R100034906-2"},
                {**base, "Role": "Business Analyst, Summer 2027 (Co-op) - 8 Months (R100031559)", "Apply URL": site + "BA-8_R100031559"},
                {**base, "Role": "2027 CAE, Summer Risk Analyst (4 months) (R-0000195800)", "Apply URL": site + "Risk_R-0000195800"},
                {**base, "Role": "Senior Consultant (4 months)", "Apply URL": "https://zorp.test/2"},
                {**base, "Role": "Consultant Intern, Berlin", "Location / mode": "Berlin, Germany", "Apply URL": "https://zorp.test/3"},
                {**base, "Role": "Data Intern, Montreal", "Location / mode": "Montreal, QC", "Apply URL": "https://zorp.test/4"})
    put_away = _job("Data Intern, Montreal", "https://zorp.test/4", company="Zorp")
    with db.session_scope() as s:
        s.get(Job, put_away).dismissed = True
    monkeypatch.setattr(sh, "fetch", lambda since, st: sh.parse(text))
    pipeline.run_pipeline("sheets", [sh], NOON, use_ai=False)
    with db.session_scope() as s:
        got = {j.title: j.eligibility for j in s.execute(select(Job).where(Job.dismissed.is_(False))).scalars()}
    assert got == {"Consultant Intern (May 2027 - 4 Months)": "ok", "Business Analyst, Summer 2027 (Co-op) - 4 Months": "ok",
                   "Business Analyst, Summer 2027 (Co-op) - 8 Months": "ok", "2027 CAE, Summer Risk Analyst (4 months)": "ok",
                   "Senior Consultant (4 months)": "unclear", "Consultant Intern, Berlin": "unclear", "Data Intern, Montreal": "ok"}


def test_each_sheet_row_is_its_own_job(monkeypatch):
    base = {**GTA, "Company": "Zorp", "Location / mode": "Toronto, ON"}
    search = "https://jobs.test/search?q=data"
    rows = [{**base, "Role": "Developer (Co-op) - 4 Months", "Apply URL": "https://jobs.test/a"}, {**base, "Role": "Developer (Co-op) - 8 Months", "Apply URL": "https://jobs.test/b"},
            {**base, "Role": "Software Engineer I", "Apply URL": "https://jobs.test/c"}, {**base, "Role": "Software Engineer I", "Apply URL": "https://jobs.test/d"},
            {**base, "Role": "Data Analyst Intern", "Apply URL": search}, {**base, "Company": "Quux", "Role": "Cloud Co-op", "Apply URL": search}]
    sh = PublicSheet("abc", "gta")
    monkeypatch.setattr(sh, "fetch", lambda since, st: sh.parse(_csv("gta", *rows)))
    assert pipeline.run_pipeline("sheets", [sh], NOON, use_ai=False)["new"] == 6
    assert pipeline.run_pipeline("sheets", [sh], NOON + timedelta(hours=6), use_ai=False)["new"] == 0


def _xlsx(rows, links=(), tab="Jobs"):
    """A small workbook as Google exports it. rows: cells per row, a tuple being ("formula", shown); links: {"D2": url}."""
    m, r = "http://schemas.openxmlformats.org/spreadsheetml/2006/main", "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
    p = "http://schemas.openxmlformats.org/package/2006/relationships"
    words, body = [], ""
    for n, row in enumerate(rows, 1):
        body += f'<row r="{n}">'
        for c, v in zip("ABCDEFGHIJKLMN", row, strict=False):
            if isinstance(v, tuple):
                body += f'<c r="{c}{n}" t="str"><f>{escape(v[0])}</f><v>{escape(v[1])}</v></c>'
            else:
                words.append(v)
                body += f'<c r="{c}{n}" t="s"><v>{len(words) - 1}</v></c>'
        body += "</row>"
    links = dict(links)
    files = {"xl/workbook.xml": f'<workbook xmlns="{m}" xmlns:r="{r}"><sheets><sheet name="Other" sheetId="2" r:id="rId9"/><sheet name="{tab}" sheetId="1" r:id="rId5"/></sheets></workbook>',
             "xl/_rels/workbook.xml.rels": f'<Relationships xmlns="{p}"><Relationship Id="rId5" Target="worksheets/sheet1.xml"/></Relationships>',
             "xl/sharedStrings.xml": f'<sst xmlns="{m}">' + "".join(f"<si><t>{escape(w)}</t></si>" for w in words) + "</sst>",
             "xl/worksheets/sheet1.xml": f'<worksheet xmlns="{m}" xmlns:r="{r}"><sheetData>{body}</sheetData><hyperlinks>'
             + "".join(f'<hyperlink ref="{k}" r:id="h{i}"/>' for i, k in enumerate(links)) + "</hyperlinks></worksheet>",
             "xl/worksheets/_rels/sheet1.xml.rels": f'<Relationships xmlns="{p}">' + "".join(f'<Relationship Id="h{i}" Target="{escape(u)}"/>' for i, u in enumerate(links.values())) + "</Relationships>"}
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as z:
        for k, v in files.items():
            z.writestr(k, v)
    return out.getvalue()


def test_links_hidden_behind_a_word_in_a_sheet_are_read_and_filled_in(monkeypatch):
    base = {**GTA, "Company": "Zorp & Co", "Location / mode": "Toronto, ON", "Apply link": "Apply", "Apply URL": ""}
    rows = [{**base, "Role": "Data Intern (R-100200)"}, {**base, "Role": "Web Intern"}, {**base, "Role": "Lab Intern", "Apply link": "Link needed"},
            {**base, "Role": "Shop Intern", "Apply URL": "https://zorp.test/shop"}]
    head, sheet = LAYOUTS["gta"]["header"], {"ok": False}
    cells = [head] + [[r.get(h, "") for h in head] for r in rows]
    cells[1][3] = ('HYPERLINK("https://zorp.test/data?a=1&b=2","Apply")', "Apply")

    def get(url, params=None, **k):
        req = httpx.Request("GET", url)
        if "export" not in url:
            return httpx.Response(200, text=_csv("gta", *rows), request=req)
        return httpx.Response(200, content=_xlsx(cells, {"D3": "https://zorp.test/web", "D4": "mailto:x@zorp.test"}), request=req) if sheet["ok"] else httpx.Response(500, request=req)
    monkeypatch.setattr("app.sources.public_sheet.httpx.get", get)
    links = lambda: {j.title: j.apply_url for j in s.execute(select(Job)).scalars()}  # noqa: E731
    # Copied by the version that didn't read hidden links.
    old = PublicSheet("abc", "gta")
    monkeypatch.setattr(old, "fetch", lambda since, st: old.parse(_csv("gta", *rows[:1])))
    pipeline.run_pipeline("sheets", [old], NOON, use_ai=False)
    sh = PublicSheet("abc", "gta")
    pipeline.run_pipeline("sheets", [sh], NOON, use_ai=False)  # the links can't be read right now: those rows wait
    with db.session_scope() as s:
        assert links() == {"Data Intern": None, "Shop Intern": "https://zorp.test/shop"}
    sheet["ok"] = True
    for hours in (6, 12):  # a second sync adds nothing twice
        pipeline.run_pipeline("sheets", [sh], NOON + timedelta(hours=hours), use_ai=False)
        with db.session_scope() as s:
            assert links() == {"Data Intern": "https://zorp.test/data?a=1&b=2", "Web Intern": "https://zorp.test/web", "Lab Intern": None, "Shop Intern": "https://zorp.test/shop"}
            assert len(s.execute(select(Job)).scalars().all()) == 4


def test_us_and_quebec_only_jobs_are_blocked():
    from app.geo import blocked
    no = [["New York, NY, United States"], ["San Jose"], ["US-MD-Fort Meade"], ["Florida", "Remote in USA"], ["Montréal, QC", "Remote"], ["Candiac"],
          ["Saint-Aubert, Québec, CA"], ["Montreal, QC, Canada", "Boston, MA"], ["Sun Life Montreal Metcalfe"]]
    yes = [["Toronto, ON or Montreal"], ["Ottawa", "Montreal"], ["San Jose, CA", "Canada"], ["Remote"], [], ["Toronto, Ontario, CA"], ["London, England"],
           ["Vancouver, BC"], ["Victoria, BC"], ["Remote, Canada"]]
    assert [x for x in no if not blocked(x, ["US", "QC"])] == [] and [x for x in yes if blocked(x, ["US", "QC"])] == []
    assert blocked(["Bronfman Building"], ["QC"], "McGill University") and not blocked(["Bronfman Building"], ["US"], "McGill University")
    assert not blocked(["Boston, MA"], []) and not blocked(["Montreal, QC"], ["US"])


def test_a_contract_in_months_is_not_an_internship():
    rows = PublicSheet("abc", "gta").parse(_csv("gta", {**GTA, "Role": "IT Support Technician (6-Month Contract)", "Term": ""}, {**GTA, "Role": "QA Intern (12-month contract)"}))
    assert [r.employment_type for r in rows] == ["fulltime", "internship"]


def test_sheets_sync_twice_a_day_and_retry_after_a_failure(monkeypatch):
    ran, result = [], {"status": "ok", "new": 0, "errors": 0}
    monkeypatch.setattr(pipeline, "sync_sheets", lambda now=None: ran.append(now) or dict(result))
    assert cron.sheets_due(NOON - timedelta(minutes=10)) is None  # 12:00
    assert cron.sheets_due(NOON) and cron.sheets_due(NOON + timedelta(minutes=30)) is None
    result["errors"] = 1
    six = NOON + timedelta(hours=6)
    assert cron.sheets_due(six)["errors"] == 1
    result["errors"] = 0
    assert cron.sheets_due(six + timedelta(minutes=5)) and cron.sheets_due(six + timedelta(minutes=10)) is None
    assert len(ran) == 3


def test_a_sheet_sync_does_not_count_as_the_main_search():
    from app.settings_store import get_settings
    six = datetime(2026, 12, 24, 23, 5, tzinfo=timezone.utc)  # 18:05
    with db.session_scope() as s:
        s.add_all([Run(kind="sheets", started_at=six - timedelta(minutes=2)), Run(kind="quick-add", started_at=six - timedelta(minutes=1))])
        s.flush()
        assert cron.due_run_slot(s, get_settings(s), six) == "18:00"


# ---------------- direct links ----------------
def test_job_boards_are_recognised():
    for u in ("https://www.linkedin.com/jobs/view/1", "https://ca.indeed.com/viewjob?jk=1", "https://jobright.ai/jobs/info/1", "https://csjobs.ca/jobs/1"):
        assert direct.is_board(u)
    for u in ("https://job-boards.greenhouse.io/clio/jobs/1", "https://notlinkedin.com/x", "https://careers.google.dev/1", None):
        assert not direct.is_board(u)
    assert direct.slugs("Themis Solutions Inc. (Clio)")[0] == "clio"


def test_direct_match_must_be_the_same_job():
    def row(title, loc="Toronto, ON", url="u1", company=""):
        return {"title": title, "locations": [loc], "url": url, "company": company}
    m = lambda rows: direct.match("Clio", "Software Developer Intern, Summer 2027", ["Toronto, ON"], rows)  # noqa: E731
    assert m([row("Software Developer Intern (Summer 2027)")])
    assert not m([row("Software Developer Intern (Fall 2027)")]) and not m([row("Software Developer (Summer 2027)")])
    assert not m([row("Software Developer Intern (Summer 2027)", "Austin, TX")])
    assert not m([row("Software Developer Intern (Summer 2027)", company="Clio Snacks Bakery of Ohio".replace("Clio", "Other"))])
    assert not m([row("Software Developer Intern (Summer 2027)"), row("Software Developer Intern (Summer 2027)", url="u2")])  # two: can't tell


def test_resolve_never_opens_a_board_and_keeps_the_direct_link(ext, monkeypatch):
    jid = _job(url="https://jobright.ai/jobs/info/1")
    monkeypatch.setattr(direct, "find", lambda *a: None)
    assert ext.post("/api/ext/resolve", json={"job_id": jid}).json()["board"] is True
    monkeypatch.setattr(direct, "find", lambda *a: {"url": "https://jobs.lever.co/acme/1", "jd": "J" * 900})
    r = ext.post("/api/ext/resolve", json={"job_id": jid}).json()
    assert r["url"] == "https://jobs.lever.co/acme/1" and not r["board"] and len(r["jd"]) == 900
    assert ext.get("/api/ext/queue").json()["jobs"][0]["url"] == "https://jobs.lever.co/acme/1"


# ---------------- names ----------------
@pytest.mark.parametrize("company,title,want", [
    ("Shopify Inc.", "Data Engineer Intern, Summer 2027 (4 months)", "PriyaMehta_Shopify_DataEng"),
    ("NBK", "Junior Mainframe Developer Co-op Intern", "PriyaMehta_NBK_JrMainframeDev"),
    ("NBK", "Junior Software Developer Co-op Intern", "PriyaMehta_NBK_JrSoftwareDev"),
    ("Royal Bank of Canada", "Quantitative Analyst", "PriyaMehta_RoyalBan_QuantAnalyst"),
    ("Société Générale", "Software Developer (New Grad)", "PriyaMehta_SocieteGe_SoftwareDev"),
    ("The Extremely Long Named Consulting Partnership of Toronto", "Cloud Intern", None),
    ("", "", "PriyaMehta"),
])
def test_resume_names_are_short(company, title, want):
    n = quick_tailor.short_name("Priya Mehta", company, title)
    assert (n == want or want is None) and len(n) <= 32 and n.replace("_", "").isalnum()


def test_budget_stop_is_told_apart_from_a_bad_description(monkeypatch):
    """402 makes the extension stop the whole run instead of failing job after job."""
    import pytest
    from fastapi import HTTPException

    from app import autopilot, budget, routes_studio
    from app.models import Company, Job
    with db.session_scope() as s:
        c = Company(name="Acme", norm_name="acme")
        s.add(c)
        s.flush()
        j = Job(company_id=c.id, title="Data Intern", norm_title="data intern", canonical_key="acme|1", apply_url="https://x.example/1", description="d" * 700)
        s.add(j)
        s.flush()
        jid = j.id
    for err, code in ((budget.BudgetExceeded("Daily AI limit reached"), 402), (ValueError("Paste the full job description"), 400)):
        def tailor(body, err=err):
            routes_studio._err(err)
        monkeypatch.setattr(routes_studio, "tailor_new", tailor)
        with pytest.raises(HTTPException) as e:
            autopilot.resume(autopilot.ResumeIn(job_id=jid))
        assert e.value.status_code == code


def test_page_links_follow_file_contents():
    import hashlib

    from app.config import WEB_DIR
    from app.main import _page
    for name, files in (("index.html", ("app.js", "studio.js", "style.css")), ("login.html", ("style.css",)), ("widget.html", ("style.css",))):
        html = _page(name).body.decode()
        for f in files:
            assert f"/static/{f}?v={hashlib.sha256((WEB_DIR / f).read_bytes()).hexdigest()[:10]}" in html


def test_every_job_at_one_company_gets_its_own_file_name(ext):
    """Four NBK resumes were all "..._SWE.pdf", so another job's file on the page passed for this one."""
    from app.models import Company, Job
    ref = "https://nbk.example.com/job/Toronto/Software-Developer_R1000"
    jobs = [("Junior Mainframe Developer Co-op Intern", "31620-2"), ("Software Developer Co-op Intern", "31568"), ("Software Developer Co-op Intern", "31602")]
    with db.session_scope() as s:
        co = Company(name="NBK", norm_name="nbk")
        s.add(co)
        s.flush()
        for n, (title, r) in enumerate(jobs):
            j = Job(company_id=co.id, title=title, norm_title=title.lower(), canonical_key=f"nbk|{n}", apply_url=ref + r)
            s.add(j)
            s.flush()
            tex = Document(kind="resume_tex", name="X_NBK_SWE.tex", meta={"company": "NBK", "title": title, "job_id": j.id})
            s.add(tex)
            s.flush()
            s.add(Document(kind="resume", name="X_NBK_SWE.pdf", meta={"tex_doc_id": tex.id, "checks": {"pages": 1}}))
            s.flush()
    got = ext.get("/api/ext/resumes").json()["resumes"][::-1]
    assert len({r["name"] for r in got}) == 3 and "JrMainframeDev" in got[0]["name"] and got[2]["name"].endswith("_2.pdf")
    assert [r["ref"] for r in got] == ["R100031620", "R100031568", "R100031602"]
