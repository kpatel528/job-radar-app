"""The protections in app/security.py, app/texguard.py and app/db.py: what a stranger, or another account, must not be able to do."""
import time
from types import SimpleNamespace

import httpx
import pytest
from sqlalchemy import inspect, text

from app import db, latex, liveness, runtime, security, tenancy, texguard

from .test_accounts import H, _client, _signup, site  # noqa: F401  (site is a fixture)

SECRET = "SECRETMARK42"


# ---------------- replies ----------------
def test_every_reply_carries_the_security_headers(site):  # noqa: F811
    c = _client(site)
    for path, status in (("/login", 200), ("/", 303), ("/api/jobs", 401), ("/healthz", 200), ("/static/app.js", 200)):
        r = c.get(path, follow_redirects=False)
        assert r.status_code == status, path
        assert r.headers["x-content-type-options"] == "nosniff" and r.headers["x-frame-options"] == "SAMEORIGIN", path
    assert "script-src 'self';" in c.get("/login").headers["content-security-policy"]
    assert c.get("/api/jobs").headers["cache-control"] == "no-store"


def test_pages_have_no_inline_script_or_handler():
    import re

    from app.config import WEB_DIR
    for f in [*WEB_DIR.glob("*.html"), *WEB_DIR.glob("*.js")]:
        src = f.read_text()
        assert not re.search(r'<script(?![^>]*\bsrc=)', src), f.name
        assert not re.search(r'\son[a-z]+="', src), f.name


def test_buttons_name_known_actions():
    import re

    from app.config import WEB_DIR
    app_js, all_js = (WEB_DIR / "app.js").read_text(), "".join(f.read_text() for f in WEB_DIR.glob("*.js"))
    table = app_js[app_js.index("const DO = {"):app_js.index("const doIt")]
    used = set(re.findall(r'data-do="(\w+)"', all_js))
    assert used and used == set(re.findall(r"^  (\w+):", table, re.M))


def test_a_refused_login_never_repeats_the_password(site):  # noqa: F811
    r = _client(site).post("/api/login", json={"password": {"x": SECRET}}, headers=H)
    assert r.status_code == 422 and SECRET not in r.text and isinstance(r.json()["detail"], str)
    r = _client(site).post("/api/login", json={"password": SECRET * 40}, headers=H)
    assert r.status_code == 422 and SECRET not in r.text


def test_oversized_bodies_are_refused_with_or_without_a_length(site):  # noqa: F811
    c = _client(site)
    big = b"x" * (security.MAX_BODY + 1)
    assert c.post("/api/login", content=big, headers=H).status_code == 413
    assert c.post("/api/login", content=(big[i:i + 1_000_000] for i in range(0, len(big), 1_000_000)), headers=H).status_code == 413


# ---------------- rate limits ----------------
@pytest.fixture(autouse=True)
def still_clock(monkeypatch):
    """Limits count in fixed blocks of time. A test that runs as a new block starts would see its count begin again."""
    monkeypatch.setattr(security, "time", SimpleNamespace(time=lambda now=time.time(): now))


def test_password_guessing_is_stopped_even_from_many_addresses(site):  # noqa: F811
    c = _client(site)
    codes = [c.post("/api/login", json={"password": "nope", "email": "a@b.co"}, headers={**H, "x-forwarded-for": f"9.9.9.{i}"}).status_code for i in range(62)]
    assert codes[:60] == [401] * 60 and codes[60:] == [429, 429]
    assert c.post("/api/login", json={"password": "owner-password-123"}, headers=H).status_code == 200  # another account isn't locked


def test_costly_actions_have_a_limit_per_account(site, monkeypatch):  # noqa: F811
    monkeypatch.setattr(security, "COSTLY", [("/api/rescore", 2, 600)])
    a, _ = _signup(site, "a@example.com")
    b, _ = _signup(site, "b@example.com")
    assert [a.post("/api/rescore", headers=H).status_code for _ in range(3)] == [200, 200, 429]
    assert b.post("/api/rescore", headers=H).status_code == 200


def test_old_counters_are_removed():
    assert security.hit("k", 1, 60) and not security.hit("k", 1, 60)
    with db.session_scope() as s:
        s.execute(text("UPDATE rate_limits SET expires = 5"))
        security.prune(s)
        assert s.execute(text("SELECT COUNT(*) FROM rate_limits")).scalar() == 0


# ---------------- other accounts and the server's files ----------------
def test_other_accounts_cant_make_the_server_read_or_run_a_file(site, tmp_path):  # noqa: F811
    f = tmp_path / "secret.tex"
    f.write_text(SECRET)
    c, _ = _signup(site, "c@example.com")
    for path in ("/api/bank/bootstrap", "/api/bank/import"):
        assert c.post(path, json={"path": str(f)}, headers=H).status_code == 403
    assert c.patch("/api/settings", json={"latex": {"check_script": str(f)}}, headers=H).status_code == 403
    assert c.patch("/api/settings", json={"latex": {"template_tex": str(f)}}, headers=H).status_code == 200  # only ever an upload's name
    with tenancy.acting_as(2):
        assert latex.resolve_file(str(f)) is None
    assert latex.resolve_file(str(f)) == f  # the owner, on their own Mac


def test_on_the_hosted_site_a_setting_is_never_a_path(tmp_path, monkeypatch):
    f = tmp_path / "x.tex"
    f.write_text("x")
    monkeypatch.setattr(runtime, "CLOUD", True)
    assert latex.resolve_file(str(f)) is None
    with pytest.raises(Exception, match="own Mac"):
        security.own_mac_only()


def test_settings_reject_unknown_names_and_wrong_shapes(site):  # noqa: F811
    c, _ = _signup(site, "d@example.com")
    assert c.patch("/api/settings", json={"is_owner": True}, headers=H).status_code == 400
    assert c.patch("/api/settings", json={"weights": 5}, headers=H).status_code == 400
    assert c.patch("/api/settings", json={"weights": {"skills": 40}}, headers=H).status_code == 200


# ---------------- LaTeX ----------------
DOC = "\\documentclass{article}\n\\begin{document}\n%s\n\\end{document}\n"


@pytest.mark.parametrize("body", [
    r"\input{/etc/passwd}", r"\input /etc/passwd", r"\include{x}", r"\begin{input}/etc/passwd\end{input}", r"\openin5=/etc/passwd \read5 to \x",
    r"\csname input\endcsname{/etc/passwd}", r"^^5cinput{/etc/passwd}", r"\catcode`\|=0 |input{/etc/passwd}", r"\includegraphics{/x.png}",
    "%\\newcommand{\\input}{}\n\\input{/etc/passwd}", r"\newcommand{\a}{\newcommand{\InputIfFileExists}{}}\InputIfFileExists{/etc/passwd}{}{}",
    r"\let\x\input \x{/etc/passwd}", r"\write18{id}", r"\usepackage{/tmp/x}", r"\usepackage{catchfile}", r"\begin{verbatiminput}", r"\font\x=[/etc/x]",
    r"\@@input /etc/passwd", r"\begin {input}", r"\directlua{x}", r"\newenvironment{input}{}{}\begin{input}/etc/passwd"])
def test_latex_that_could_reach_files_is_refused(body):
    assert texguard.problem(DOC % body)


def test_the_resumes_this_app_makes_are_allowed():
    doc = {"contact": {"name": "Asha Rao", "email": "a@example.com", "linkedin": "linkedin.com/in/x"}, "headline_title": "Data Analyst", "headline_skills": ["SQL"],
           "education": [{"school": "S & T", "degree": "BSc", "coursework": ["ML"]}], "skill_lines": [{"label": "L", "items": ["C#", r"\input{/etc/passwd}"]}],
           "sections": [{"name": "Experience", "entries": [{"title": "T", "bullets": ["Did 30% ^ ~ {x}"]}]}]}
    assert texguard.problem(latex.render_resume(doc)) is None
    assert texguard.problem(latex.render_letter(doc["contact"], "Today", ["Team"], ["P"])) is None
    assert texguard.problem(r"\documentclass[letterpaper,11pt]{article}\usepackage[empty]{fullpage}\newcommand{\mine}[1]{\textbf{#1}}"
                            r"\begin{document}\mine{x}\begin{itemize}\item y\end{itemize}\end{document}") is None


def test_only_other_accounts_are_limited_and_the_compiler_gets_no_keys(monkeypatch, tmp_path):
    seen = {}

    def fake_run(cmd, **kw):
        seen.update(kw["env"])
        (tmp_path / "ran").write_text("1")
        raise RuntimeError("stop")
    monkeypatch.setenv("JR_MASTER_KEY", SECRET)
    monkeypatch.setattr(latex, "pdflatex_path", lambda: "/bin/pdflatex")
    monkeypatch.setattr(latex.subprocess, "run", fake_run)
    with tenancy.acting_as(2):
        ok, msg = latex.compile_tex(DOC % r"\input{/etc/passwd}", tmp_path / "o.pdf")
        assert not ok and "\\input" in msg and not (tmp_path / "ran").exists()
    with pytest.raises(RuntimeError):
        latex.compile_tex(DOC % r"\input{mine}", tmp_path / "o.pdf")
    assert SECRET not in str(seen) and seen["openin_any"] == "p"


# ---------------- fetching ----------------
@pytest.mark.parametrize("url", ["http://127.0.0.1/", "http://localhost:8765/", "http://169.254.169.254/latest/meta-data/", "http://10.0.0.5/", "http://[::1]/",
                                 "http://[::ffff:127.0.0.1]/", "file:///etc/passwd", "http://user:pw@example.com/", "http://0.0.0.0/", "http://2130706433/", "gopher://x/", "nonsense"])
def test_private_addresses_are_never_fetched(url):
    with pytest.raises(httpx.HTTPError):
        security.fetch_public(url, {})
    assert liveness.check_url(url) == "error"


def test_redirects_are_checked_and_the_checked_address_is_used(monkeypatch):
    names = {"ok.example": "93.184.216.34", "evil.example": "192.168.1.1"}
    monkeypatch.setattr(security.socket, "getaddrinfo", lambda h, p, **k: [(2, 1, 6, "", (names[h], p))])
    asked = []

    def reply(req):
        asked.append((req.url.host, req.headers["host"], req.extensions.get("sni_hostname")))
        if req.url.path == "/go":
            return httpx.Response(302, headers={"location": "https://evil.example/"})
        return httpx.Response(200, text="Position has been filled")
    c = httpx.Client(transport=httpx.MockTransport(reply))
    assert security.fetch_public("https://ok.example/a", {}, client=c) == (200, "Position has been filled")
    assert asked == [("93.184.216.34", "ok.example", "ok.example")]
    with pytest.raises(security.BlockedAddress):
        security.fetch_public("https://ok.example/go", {}, client=c)


def test_only_web_links_are_shown():
    assert security.web_url("https://a.co/x") and security.web_url(" JavaScript:alert(1)") is None and security.web_url("data:text/html,x") is None and security.web_url(None) is None


# ---------------- lists and the database ----------------
def test_job_list_limits_and_literal_search(site):  # noqa: F811
    c, _ = _signup(site, "e@example.com")
    assert c.get("/api/jobs?limit=100000").status_code == 422
    for i, t in enumerate(("100% Remote Intern", "Data Intern", "SQL_Intern")):
        assert c.post("/api/quick-add", json={"company": f"C{i}", "title": t, "url": f"https://x.co/{i}"}, headers=H).status_code == 200
    q = "/api/jobs?tab=all&only_new=false&show_ineligible=true"
    assert [j["title"] for j in c.get(q + "&q=100%25").json()["jobs"]] == ["100% Remote Intern"]
    assert [j["title"] for j in c.get(q + "&q=l_i").json()["jobs"]] == ["SQL_Intern"]
    a = c.get(q + "&limit=2").json()
    b = c.get(f"{q}&limit=2&after={a['jobs'][-1]['id']}").json()
    assert a["more"] and not b["more"] and len({j["id"] for j in a["jobs"] + b["jobs"]}) == 3


def test_a_current_database_skips_the_schema_work_and_an_old_one_gets_it(tmp_path, monkeypatch):
    url = db.engine.url.render_as_string(hide_password=False)
    ran = []
    real = db._migrate
    monkeypatch.setattr(db, "_migrate", lambda e, w: (ran.append(1), real(e, w)))
    db.init(url)
    assert not ran
    with db.engine.begin() as c:
        c.execute(text("DROP INDEX ix_jobs_company"))
        c.execute(text("UPDATE schema_state SET fingerprint = 'old'"))
    db.init(url)
    assert ran and "ix_jobs_company" in {i["name"] for i in inspect(db.engine).get_indexes("jobs")}


# ---------------- sessions ----------------
def test_sign_out_everywhere_ends_other_sign_ins_only(site):  # noqa: F811
    here, _ = _signup(site, "s1@example.com")
    there, other = _client(site), _client(site)
    assert there.post("/api/login", json={"email": "s1@example.com", "password": "a-good-password"}).status_code == 200
    assert other.post("/api/login", json={"password": "owner-password-123"}).status_code == 200
    assert here.post("/api/account/sign-out-everywhere", headers=H).status_code == 200
    assert here.get("/api/me").status_code == 200 and there.get("/api/me").status_code == 401 and other.get("/api/me").status_code == 200


def test_owner_can_end_every_other_sign_in(site):  # noqa: F811
    a, b = _client(site), _client(site)
    for c in (a, b):
        assert c.post("/api/login", json={"password": "owner-password-123"}).status_code == 200
    assert a.post("/api/account/sign-out-everywhere", headers=H).status_code == 200
    assert a.get("/api/me").status_code == 200 and b.get("/api/me").status_code == 401


def test_changing_the_password_needs_the_old_one_and_ends_other_sign_ins(site):  # noqa: F811
    here, _ = _signup(site, "s2@example.com")
    there = _client(site)
    login = {"email": "s2@example.com", "password": "a-good-password"}
    assert there.post("/api/login", json=login).status_code == 200
    assert here.post("/api/account/password", json={"current": "wrong", "new": "another-good-one"}, headers=H).status_code == 403
    assert here.post("/api/account/password", json={"current": "a-good-password", "new": "short"}, headers=H).status_code == 400
    assert here.post("/api/account/password", json={"current": "a-good-password", "new": "another-good-one"}, headers=H).status_code == 200
    assert here.get("/api/me").status_code == 200 and there.get("/api/me").status_code == 401
    assert _client(site).post("/api/login", json=login).status_code == 401
    assert _client(site).post("/api/login", json={**login, "password": "another-good-one"}).status_code == 200


def test_logout_and_the_https_cookie(site):  # noqa: F811
    from fastapi.testclient import TestClient
    c = TestClient(site, base_url="https://testserver")
    r = c.post("/api/login", json={"password": "owner-password-123"})
    cookie = next(h for h in r.headers.get_list("set-cookie") if h.startswith("__Host-jr_session="))
    assert all(x in cookie for x in ("HttpOnly", "Secure", "Path=/", "SameSite=lax")) and "Domain" not in cookie
    assert c.get("/api/me").status_code == 200
    assert c.post("/api/logout", headers=H).status_code == 200 and c.get("/api/me").status_code == 401


# ---------------- missing or someone else's rows ----------------
def test_missing_rows_are_404_and_file_names_cannot_add_headers(site):  # noqa: F811
    from app import documents
    from app.main import _disposition
    c, _ = _signup(site, "m1@example.com")
    with db.session_scope() as s:  # belongs to the owner
        theirs = documents.store(s, "resume", "a.pdf", b"%PDF-1").id
    for n in (999999, theirs):
        assert c.get(f"/api/documents/{n}/file").status_code == 404
        assert c.delete(f"/api/documents/{n}", headers=H).status_code == 404
        assert c.delete(f"/api/interviews/{n}", headers=H).status_code == 404
    d = _disposition("inline", 'x"\r\nSet-Cookie: a=b; é.pdf')
    assert "\r" not in d and "\n" not in d and d.count('"') == 2 and d.isascii()


def test_the_latex_check_stays_fast_on_a_crafted_file():

    from app import texguard
    t = time.perf_counter()
    for bit in ("\\usepackage[", "\\documentclass[", "\\usepackage{a "):
        assert texguard.problem(bit * (300_000 // len(bit)))
    for bit in ("\\usepackage", "\\newcommand", "\\begin"):
        texguard.problem(bit + " " * 100_000)
    assert time.perf_counter() - t < 5
