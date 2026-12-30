import os

import pytest
from cryptography.fernet import Fernet

from app import db

_KEY = Fernet.generate_key()
import app.secrets as _S  # noqa: E402

ORIG_SECRETS_GET = _S.get


@pytest.fixture(autouse=True)
def fresh_db(tmp_path, monkeypatch):
    pg = os.environ.get("TEST_DATABASE_URL")  # e.g. postgresql+psycopg://… to run the suite on Postgres
    if pg:
        from app.db import Base, make_engine
        eng = make_engine(pg)
        Base.metadata.drop_all(eng)
        eng.dispose()
    db.init(pg or f"sqlite:///{tmp_path/'t.db'}")
    # never touch the real Keychain, content bank, documents or network in tests
    monkeypatch.setattr("app.secrets.get", lambda name: None)
    monkeypatch.setattr("app.secrets._fernet", lambda: Fernet(_KEY))
    monkeypatch.setenv("JR_CHATGPT_DIR", str(tmp_path / "chatgpt"))  # never your real ChatGPT sign-in: tests would use your plan
    import app.bank as B
    import app.documents as D
    import app.ops as O
    monkeypatch.setattr(B, "BANK_DIR", tmp_path / "cb")
    monkeypatch.setattr(B, "BANK_PATH", tmp_path / "cb" / "bank.yaml")
    monkeypatch.setattr(D, "DOC_DIR", tmp_path / "docs")
    monkeypatch.setattr(O, "PROFILE_PATH", tmp_path / "PROFILE.yaml")
    monkeypatch.setattr(O, "DOC_DIR", tmp_path / "docs")
    monkeypatch.setattr(O, "BANK_DIR", tmp_path / "cb")
    monkeypatch.setattr(O, "EXPORT_DIR", tmp_path / "exports")
    monkeypatch.setattr(O, "DATA_DIR", tmp_path)
    monkeypatch.setattr("app.config.PROFILE_PATH", tmp_path / "PROFILE.yaml")  # never read your real profile
    yield
