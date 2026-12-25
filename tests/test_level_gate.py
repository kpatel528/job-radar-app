import pytest

from app.config import load_profile
from app.scoring import job_level, score_job, years_required


@pytest.mark.parametrize("title,et,desc,entry", [
    ("Software Developer", "fulltime", "Build tools for engineers.", False),
    ("Software Developer", "fulltime", "3+ years of experience required.", False),
    ("AI Director", "fulltime", "", False),
    ("Senior Data Scientist", "fulltime", "", False),
    ("Software Engineer II", "fulltime", "", False),
    ("Lead Data Analyst", "fulltime", "", False),
    ("Machine Learning Engineer", "fulltime", "", False),
    ("Entry Level Analyst", "fulltime", "Requires 3+ years of experience", False),
    ("Data Analyst", "fulltime", "Perfect for recent graduates.", True),
    ("Software Engineer I", "fulltime", "", False),
    ("Software Engineer I, Payments", "fulltime", "", False),
    ("Junior Data Analyst", "fulltime", "", False),
    ("Jr. Developer", "fulltime", "", False),
    ("Data Analyst - Level 1", "fulltime", "", False),
    ("Entry Level Software Engineer", "fulltime", "", False),
    ("Associate Software Engineer", "fulltime", "", False),
    ("Early Career Data Scientist", "fulltime", "Perfect for recent graduates.", False),
    ("Software Engineer", "fulltime", "Great entry-level role.", False),
    ("Software Engineer, New Grad", "fulltime", "", True),
    ("Recent Graduate - Data Analyst", "fulltime", "", True),
    ("Software Developer Student (Fall 2027)", "fulltime", "", True),
    ("Research Assistant", "fulltime", "", True),
    ("Research Assistant - Machine Learning Lab", "parttime", "", True),
    ("Undergraduate Research Assistant, Economics", "fulltime", "", True),
    ("Research Intern, NLP", "fulltime", "", True),
    ("Senior Research Assistant", "fulltime", "", False),
    ("Research Assistant II", "fulltime", "", False),
    ("Research Assistant I", "fulltime", "", False),
    ("Research Associate", "fulltime", "", False),
    ("Research Assistant", "fulltime", "3+ years of experience required.", False),
    ("Research Scientist", "fulltime", "", False),
    ("Data Analyst Intern", "internship", "", True),
    ("Software Engineering Co-op (Summer 2027)", "fulltime", "", True),
    ("New Grad Software Engineer 2027", "fulltime", "", True),
])
def test_level_gate(title, et, desc, entry):
    got, _ = job_level({"title": title, "employment_type": et, "description": desc}, years_required(f"{title}\n{desc}"))
    assert got is entry


def test_curated_list_counts_as_entry():
    assert job_level({"title": "Software Engineer", "employment_type": "fulltime", "curated_entry": True}, None)[0]
    assert not job_level({"title": "Senior Software Engineer", "employment_type": "fulltime", "curated_entry": True}, None)[0]
    assert not job_level({"title": "Junior Software Engineer", "employment_type": "fulltime", "curated_entry": True}, None)[0]
    assert not job_level({"title": "Software Engineer I", "employment_type": "fulltime", "curated_entry": True}, None)[0]


def test_senior_role_is_ineligible_in_score():
    from app.config import DEFAULT_SETTINGS
    r = score_job({"title": "Senior Data Scientist", "company": "X", "locations": ["Toronto, ON"], "description": "Python SQL",
                   "employment_type": "fulltime"}, load_profile(), DEFAULT_SETTINGS)
    assert r["eligibility"] == "no" and "Senior" in r["eligibility_reasons"][0]


def test_graduate_roles_are_new_grad_but_graduate_degrees_are_not():
    from app.scoring import job_level
    level = lambda t: job_level({"title": t}, None)[0]  # noqa: E731
    for t in ("Machine Learning Engineer Graduate (Search) - 2027 Start", "Graduate Software Engineer", "Data Analyst Graduate", "Graduate Quantitative Trader"):
        assert level(t), t
    for t in ("Software Engineer", "Graduate Admissions Officer", "Senior Graduate Programs Manager", "Junior Data Analyst"):
        assert not level(t), t


def test_a_global_company_is_not_a_worldwide_remote_job():
    from app.geo import remote_scope
    assert remote_scope(["New York City"], "We are a global company. Two remote days a week.") not in ("worldwide", "canada", "north_america")
    assert remote_scope(["Remote"], "Work from anywhere.") == "worldwide"
    assert remote_scope(["Remote - Worldwide"], "") == "worldwide"
    assert remote_scope(["Remote"], "This is a global remote role") == "worldwide"
