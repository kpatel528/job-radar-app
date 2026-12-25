from cryptography.fernet import Fernet
from fastapi.testclient import TestClient

from app.geo import is_canada


def test_widget_needs_login_and_returns_there(monkeypatch):
    from app.main import app
    monkeypatch.setenv("JR_PASSWORD", "owner-password-123")
    monkeypatch.setenv("JR_MASTER_KEY", Fernet.generate_key().decode())
    c = TestClient(app)
    r = c.get("/widget", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/login?next=/widget"
    assert c.post("/api/login", json={"email": "", "password": "owner-password-123"}, headers={"X-JR": "1"}).status_code == 200
    r = c.get("/widget")
    assert r.status_code == 200 and "Job Radar widget" in r.text


def test_us_cities_with_canadian_names_are_not_canada():
    for us in ("Hamilton Township, NJ, United States", "Vancouver, WA", "Victoria, TX, USA"):
        assert not is_canada(us)
    for ca in ("Hamilton", "Vancouver, BC", "Toronto, ON, Canada", "Montreal, QC, CA", "Remote in Canada", "Montreal, QC, CA, H3B 4T9"):
        assert is_canada(ca)
