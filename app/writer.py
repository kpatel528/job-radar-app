"""Writing-model adapter (Anthropic SDK; OpenAI Responses API and Gemini generateContent over HTTPS).
Budget-checked before every call. Never send transcript, permit dates or contacts."""
from __future__ import annotations

import json

import httpx

from . import ai_models, budget, chatgpt, secrets
from .models import LLMCall

KEY_NAME = {"anthropic": "anthropic_api_key", "openai": "openai_api_key", "gemini": "gemini_api_key"}


PLAN_ONLY = {"cover_letter", "tailor_rewrite"}  # what the live site also leaves to the Mac once you chose your ChatGPT plan


class WriterUnavailable(Exception):
    pass


def available(provider: str) -> bool:
    return bool(secrets.get(KEY_NAME[provider]))


def generate(s, settings, system: str, user: str, schema: dict, task: str, provider: str | None = None, model: str | None = None,
             max_tokens: int = 3000, confirmed: bool = False) -> dict:
    if provider is None and chatgpt.covers():
        return _on_plan(s, settings, system, user, schema, task)
    if provider is None and (chatgpt.here() or task in PLAN_ONLY) and (why := chatgpt.refuses(settings)):
        raise chatgpt.PlanLimit(why)
    provider = provider or settings["writing"]["provider"]
    model = model or settings["writing"]["model"]
    key = secrets.get(KEY_NAME[provider])
    if not key:
        raise WriterUnavailable(f"{KEY_NAME[provider]} not set")
    est = budget.estimate(model, len(system + user) // 3 + 300, max_tokens)
    budget.check(s, settings, "ai", est, confirmed=confirmed, provider=provider)
    try:
        if provider == "anthropic":
            data, tin, tout = _anthropic(key, model, system, user, schema, max_tokens)
        elif provider == "openai":
            data, tin, tout = _openai(key, model, system, user, schema, max_tokens)
        else:
            data, tin, tout = _gemini(key, model, system, user, schema, max_tokens)
    except Exception as e:  # noqa: BLE001
        s.add(LLMCall(provider=provider, model=model, task=task, est_cost=est, status=f"error: {str(e)[:120]}"))
        raise WriterUnavailable(f"{provider} call failed: {str(e)[:200]}") from e
    cost = budget.estimate(model, tin, tout)
    s.add(LLMCall(provider=provider, model=model, task=task, tokens_in=tin, tokens_out=tout, est_cost=est, cost=cost))
    budget.record(s, "ai", cost, f"{task}:{model}", provider)
    return data


def _on_plan(s, settings, system, user, schema, task) -> dict:
    """The same work on your ChatGPT plan, with the OpenAI model chosen for resumes. Costs nothing extra."""
    model_id = chatgpt.model(settings)
    name = model_id.split(":")[1]
    try:
        text, tin, tout = chatgpt.ask(name, system, user, schema)
        data = json.loads(text)
    except chatgpt.PlanLimit:
        raise
    except (ai_models.ModelError, ValueError) as e:
        s.add(LLMCall(provider="openai", model=name, task=task, est_cost=0, status=f"error: {str(e)[:120]}"))
        raise WriterUnavailable(str(e)[:200]) from e
    s.add(LLMCall(provider="openai", model=name, task=task, tokens_in=tin, tokens_out=tout, est_cost=0, cost=0))
    return data


def _anthropic(key, model, system, user, schema, max_tokens):
    import anthropic

    c = anthropic.Anthropic(api_key=key, max_retries=2, timeout=180)
    r = c.messages.create(model=model, max_tokens=max_tokens,
                          system=[{"type": "text", "text": system, "cache_control": {"type": "ephemeral"}}],
                          messages=[{"role": "user", "content": user}],
                          output_config={"format": {"type": "json_schema", "schema": schema}})
    if r.stop_reason not in ("end_turn", "stop_sequence"):
        raise RuntimeError(f"stop_reason={r.stop_reason}")
    text = next(b.text for b in r.content if b.type == "text")
    u = r.usage
    tin = (u.input_tokens or 0) + (getattr(u, "cache_creation_input_tokens", 0) or 0) + (getattr(u, "cache_read_input_tokens", 0) or 0)
    return json.loads(text), tin, u.output_tokens or 0


def _openai(key, model, system, user, schema, max_tokens):
    r = httpx.post("https://api.openai.com/v1/responses", timeout=180, headers={"Authorization": f"Bearer {key}"},
                   json={"model": model, "instructions": system, "input": user, "max_output_tokens": max_tokens,
                         "text": {"format": {"type": "json_schema", "name": "out", "schema": schema, "strict": True}}})
    r.raise_for_status()
    d = r.json()
    text = "".join(c.get("text", "") for o in d.get("output", []) if o.get("type") == "message" for c in o.get("content", []))
    u = d.get("usage", {})
    return json.loads(text), u.get("input_tokens", 0), u.get("output_tokens", 0)


def _gemini(key, model, system, user, schema, max_tokens):
    r = httpx.post(f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent", timeout=180,
                   headers={"x-goog-api-key": key},
                   json={"systemInstruction": {"parts": [{"text": system}]},
                         "contents": [{"role": "user", "parts": [{"text": user + "\n\nReturn JSON matching this schema:\n" + json.dumps(schema)}]}],
                         "generationConfig": {"responseMimeType": "application/json", "maxOutputTokens": max_tokens}})
    r.raise_for_status()
    d = r.json()
    text = "".join(p.get("text", "") for p in d["candidates"][0]["content"]["parts"])
    u = d.get("usageMetadata", {})
    return json.loads(text), u.get("promptTokenCount", 0), u.get("candidatesTokenCount", 0) + u.get("thoughtsTokenCount", 0)
