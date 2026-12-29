"""Hosted-model calls (Anthropic first). Every call is budget-checked, logged, and never receives sensitive data
(no transcript, permit dates or contacts — only job text and public profile skills)."""
from __future__ import annotations

import json

from . import ai_models, budget, chatgpt, secrets
from .models import LLMCall

EXTRACT_SCHEMA = {
    "type": "object",
    "properties": {
        "skills_required": {"type": "array", "items": {"type": "string"}},
        "skills_preferred": {"type": "array", "items": {"type": "string"}},
        "years_min": {"type": ["integer", "null"]},
        "degree": {"type": ["string", "null"]},
        "graduation_years": {"type": "array", "items": {"type": "integer"}},
        "gpa_min": {"type": ["number", "null"]},
        "citizenship_or_pr_required": {"type": "boolean"},
        "sponsorship_offered": {"type": "boolean"},
        "no_sponsorship_stated": {"type": "boolean"},
        "french_required": {"type": "boolean"},
        "must_return_to_school": {"type": "boolean"},
        "remote_scope": {"type": "string", "enum": ["none", "canada", "north_america", "worldwide", "us_only", "other", "unclear"]},
        "employment_type": {"type": "string", "enum": ["internship", "fulltime", "parttime", "contract", "unknown"]},
        "deadline": {"type": ["string", "null"]},
    },
    "required": ["skills_required", "skills_preferred", "years_min", "degree", "graduation_years", "gpa_min",
                 "citizenship_or_pr_required", "sponsorship_offered", "no_sponsorship_stated", "french_required",
                 "must_return_to_school", "remote_scope", "employment_type", "deadline"],
    "additionalProperties": False,
}

EXPLAIN_SCHEMA = {
    "type": "object",
    "properties": {
        "why_it_matches": {"type": "string"},
        "relevant_skills": {"type": "array", "items": {"type": "string"}},
        "missing_required_skills": {"type": "array", "items": {"type": "string"}},
        "education_fit": {"type": "string"},
        "experience_fit": {"type": "string"},
        "eligibility_concerns": {"type": "array", "items": {"type": "string"}},
        "worth_applying": {"type": "string", "enum": ["yes", "maybe", "no"]},
        "recommendation": {"type": "string"},
    },
    "required": ["why_it_matches", "relevant_skills", "missing_required_skills", "education_fit", "experience_fit",
                 "eligibility_concerns", "worth_applying", "recommendation"],
    "additionalProperties": False,
}

EXTRACT_SYSTEM = ("You extract hiring requirements from a job posting into JSON. Only report what the posting states; "
                  "use null/false/empty when not stated. Skills: short canonical names (e.g. 'python', 'sql', 'docker').")

EXPLAIN_SYSTEM = ("You assess fit between a candidate and a job. Use ONLY facts in the candidate profile and job text. "
                  "Never invent experience. 'why_it_matches', fits and concerns must cite stated facts; put judgement only in "
                  "'recommendation'. Be concise (each string under 45 words).")


def available() -> bool:
    return chatgpt.covers(chatgpt.LIGHT) or bool(secrets.get("anthropic_api_key"))


def _call(s, settings, model: str, system: str, user: str, schema: dict, task: str, max_tokens: int = 1500) -> dict | None:
    if chatgpt.covers(chatgpt.LIGHT):
        return _on_plan(s, system, user, schema, task)
    if why := chatgpt.refuses(settings):  # the limit was just reached: wait, don't use the paid key
        raise chatgpt.PlanLimit(why)
    import anthropic

    est = budget.estimate(model, len(system + user) // 3 + 200, max_tokens)
    budget.check(s, settings, "ai", est, provider="anthropic")  # scheduled tasks: raise -> caller skips
    client = anthropic.Anthropic(api_key=secrets.get("anthropic_api_key"), max_retries=2, timeout=90)
    try:
        resp = client.messages.create(
            model=model, max_tokens=max_tokens,
            system=[{"type": "text", "text": system, "cache_control": {"type": "ephemeral"}}],
            messages=[{"role": "user", "content": user}],
            output_config={"format": {"type": "json_schema", "schema": schema}, "effort": "low"},
        )
    except Exception as e:  # noqa: BLE001
        s.add(LLMCall(provider="anthropic", model=model, task=task, est_cost=est, status=f"error: {type(e).__name__}"))
        return None
    if resp.stop_reason not in ("end_turn", "stop_sequence"):
        s.add(LLMCall(provider="anthropic", model=model, task=task, est_cost=est, status=f"stop:{resp.stop_reason}"))
        return None
    u = resp.usage
    tin = (u.input_tokens or 0) + (getattr(u, "cache_creation_input_tokens", 0) or 0) + (getattr(u, "cache_read_input_tokens", 0) or 0)
    cost = budget.estimate(model, tin, u.output_tokens or 0)
    s.add(LLMCall(provider="anthropic", model=model, task=task, tokens_in=tin, tokens_out=u.output_tokens or 0, est_cost=est, cost=cost))
    budget.record(s, "ai", cost, f"{task}:{model}", "anthropic")
    text = next((b.text for b in resp.content if b.type == "text"), "{}")
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        return None


def _on_plan(s, system: str, user: str, schema: dict, task: str) -> dict | None:
    """The same on your ChatGPT plan, with its lightest model. Costs nothing extra."""
    name = chatgpt.LIGHT.split(":")[1]
    try:
        text, tin, tout = chatgpt.ask(name, system, user, schema, {"effort": "low"})
        data = json.loads(text)
    except chatgpt.PlanLimit:
        raise
    except (ai_models.ModelError, ValueError) as e:
        s.add(LLMCall(provider="openai", model=name, task=task, est_cost=0, status=f"error: {str(e)[:120]}"))
        return None
    s.add(LLMCall(provider="openai", model=name, task=task, tokens_in=tin, tokens_out=tout, est_cost=0, cost=0))
    return data


def extract(s, settings, title: str, company: str, description: str) -> dict | None:
    if not available() or not description or len(description) < 200:
        return None
    user = f"Job title: {title}\nCompany: {company}\n\nPosting:\n{description[:12000]}"
    return _call(s, settings, settings["ai"]["extraction_model"], EXTRACT_SYSTEM, user, EXTRACT_SCHEMA, "extract", 800)


def explain(s, settings, profile_public: str, job_text: str) -> dict | None:
    if not available():
        return None
    user = f"CANDIDATE PROFILE:\n{profile_public}\n\nJOB:\n{job_text[:10000]}"
    return _call(s, settings, settings["ai"]["explanation_model"], EXPLAIN_SYSTEM, user, EXPLAIN_SCHEMA, "explain", 900)


def public_profile(profile: dict) -> str:
    """Only non-sensitive facts: education program/GPA, skills, projects, experience titles. No permit dates."""
    keep = {k: profile.get(k) for k in ("education", "skills", "projects", "experience", "tracks")}
    wa = profile.get("work_authorization") or {}  # in general words only, and only what this person's own profile says
    if (wa.get("pgwp") or {}).get("planned"):
        keep["work_authorization"] = "Eligible to work in Canada; will hold a post-graduation open work permit; needs sponsorship elsewhere."
    keep["experience_level"] = profile.get("experience_years_for_matching")
    return json.dumps(keep, ensure_ascii=False, default=str)[:8000]
