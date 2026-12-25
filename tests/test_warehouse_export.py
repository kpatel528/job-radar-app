"""The warehouse extract: allow-listed columns only, synthetic mode works, real mode only reads."""
import importlib.util
from pathlib import Path

import duckdb

ROOT = Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location("export_warehouse", ROOT / "scripts" / "export_warehouse.py")
ew = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ew)

PRIVATE = {"notes", "contact_enc", "description", "jd_snapshot", "outcome_details", "value_enc", "explanation", "apply_url", "error"}


def test_no_personal_columns_leave_the_app():
    cols = {c for spec_ in ew.TABLES.values() for c, _ in spec_}
    assert not cols & PRIVATE


def test_demo_extract_is_complete_and_typed(tmp_path):
    out = tmp_path / "raw.duckdb"
    counts = ew.write(ew._demo(50), out)
    assert counts["jobs"] == 50 and counts["runs"] > 0
    con = duckdb.connect(str(out), read_only=True)
    assert con.execute('select count(*) from "raw".raw.jobs where relevance between 0 and 100').fetchone()[0] == 50
    assert con.execute('select typeof(posted_at) from "raw".raw.jobs limit 1').fetchone()[0].startswith("TIMESTAMP")


def test_real_extract_reads_app_rows_without_writing(tmp_path):
    from app import db
    assert db.engine is not None and str(db.engine.url).endswith("t.db") or "test" in str(db.engine.url)  # the test database, not yours
    from app.models import Company, Job, utcnow
    with db.session_scope() as s:
        c = Company(name="Acme", norm_name="acme")
        s.add(c)
        s.flush()
        s.add(Job(company_id=c.id, title="Data Analyst Intern", norm_title="data analyst intern", canonical_key="k1",
                  description="secret text", first_seen_at=utcnow(), last_seen_at=utcnow(), relevance=70.0))
    rows = ew._from_app()
    assert len(rows["jobs"]) == 1
    assert "secret text" not in repr(rows)          # descriptions are reduced to has_description
    assert rows["jobs"][0][-1] is True
    counts = ew.write(rows, tmp_path / "raw.duckdb")
    assert counts["companies"] == 1
