"""Models that can tailor a resume, and one adapter per provider.

Model ids were checked against each provider's own model list with the user's keys (OpenAI /v1/models,
Gemini /v1beta/models) and OpenRouter's public /api/v1/models on 2026-12-18. Prices are list prices per 1M tokens
(input, output) from OpenRouter's catalogue, which passes provider prices through; the real cost of every run is
computed from the token counts the provider returns.
Whatever model writes, quick_tailor.check() still removes anything not backed by the user's facts."""
from __future__ import annotations

import json
import time

import httpx

from . import chatgpt, secrets

KEY = {"anthropic": "anthropic_api_key", "openai": "openai_api_key", "gemini": "gemini_api_key", "openrouter": "openrouter_api_key"}
KEY_LABEL = {"anthropic": "Anthropic key", "openai": "OpenAI key", "gemini": "Gemini key", "openrouter": "OpenRouter key"}
PROVIDER_LABEL = {"anthropic": "Anthropic", "openai": "OpenAI", "gemini": "Google Gemini", "openrouter": "Open models (OpenRouter)", "chatgpt": "Your ChatGPT plan"}

# id = "provider:model"
MODELS: list[dict] = [
    {"id": "anthropic:claude-opus-5-6", "label": "Claude Opus 5.6", "price": (4.0, 20.0), "note": "Newest Opus, most expensive"},
    {"id": "anthropic:claude-sonnet-5-6", "label": "Claude Sonnet 5.6", "price": (2.0, 10.0), "note": "Newest Sonnet, about half of Opus"},
    {"id": "anthropic:claude-opus-5-5", "label": "Claude Opus 5.5", "price": (4.0, 20.0), "note": "Best writing, most expensive"},
    {"id": "anthropic:claude-sonnet-5-5", "label": "Claude Sonnet 5.5", "price": (2.0, 10.0), "note": "About half of Opus"},
    {"id": "anthropic:claude-haiku-5-5", "label": "Claude Haiku 5.5", "price": (0.10, 0.50), "note": "Very cheap"},
    {"id": "openai:gpt-6.3-astra", "label": "GPT-6.3 Astra", "price": (8.0, 40.0), "note": "Slightly better than Sol in our test, about 2.5x the cost"},
    {"id": "openai:gpt-6.2-sol", "label": "GPT-6.2 Sol", "price": (2.0, 10.0), "note": "Default: close to Astra for 40% of the cost"},
    {"id": "openai:gpt-6.1-terra", "label": "GPT-6.1 Terra", "price": (1.0, 5.0), "note": ""},
    {"id": "openai:gpt-6-luna", "label": "GPT-6 Luna", "price": (0.10, 0.50), "note": "Very cheap"},
    {"id": "gemini:gemini-3.8-flash", "label": "Gemini 3.8 Flash", "price": (0.83, 4.12), "note": ""},
    {"id": "gemini:gemini-3.5-flash-lite", "label": "Gemini 3.5 Flash-Lite", "price": (0.30, 2.50), "note": "Cheap"},
    {"id": "openrouter:deepseek/deepseek-v4-pro", "label": "DeepSeek V4 Pro (open)", "price": (0.88, 1.51), "note": "Open weights"},
    {"id": "openrouter:deepseek/deepseek-v4.1-flash", "label": "DeepSeek V4.1 Flash (open)", "price": (0.05, 0.48), "note": "Open weights, very cheap"},
    {"id": "openrouter:moonshotai/kimi-k2.6", "label": "Kimi K2.6 (open)", "price": (0.65, 3.41), "note": "Open weights"},
    {"id": "openrouter:z-ai/glm-5.2", "label": "GLM-5.2 (open)", "price": (0.62, 2.42), "note": "Open weights"},
    {"id": "openrouter:qwen/qwen4-35b-a3b", "label": "Qwen4 35B (open)", "price": (0.06, 0.36), "note": "Open weights, very cheap"},
    {"id": "openrouter:openai/gpt-oss-120b", "label": "gpt-oss-120b (open)", "price": (0.09, 0.36), "note": "Open weights, very cheap"},
]
# The same OpenAI models on the owner's own ChatGPT plan (app/chatgpt.py): no key, and nothing to pay per answer.
MODELS += [{**m, "id": "chatgpt:" + m["id"].split(":")[1], "price": (0.0, 0.0), "note": "Uses your ChatGPT plan"} for m in MODELS if m["id"].startswith("openai:")]
BY_ID = {m["id"]: m for m in MODELS}
DEFAULT = "openai:gpt-6.2-sol"  # close to Astra in the blind comparison with the stricter prompt, at 40% of the cost, 2026-12-24
TYPICAL = (15000, 4000)  # tokens in/out of one tailoring run (measured on Opus, 2026-12-18)
# Writing a resume with less thinking first: 24 seconds instead of 37, and a tie in a blind comparison on 4 postings (2026-12-28).
# The prompt already makes the model fill in a worksheet before it writes. Only models that were compared are listed.
QUICK = {"openai:gpt-6.2-sol", "chatgpt:gpt-6.2-sol"}
FAST = {"openai:gpt-6.2-sol": 2}  # OpenAI's Fast mode: the same model, sooner, at this many times the price


class ModelError(ValueError):
    pass


class PlanPaused(ModelError):
    """The ChatGPT plan can't answer for now (limit reached, signed out): the next job would fail the same way."""


def split(model_id: str) -> tuple[str, str]:
    if model_id not in BY_ID:
        raise ModelError("Unknown model")
    p, m = model_id.split(":", 1)
    return p, m


def price(model_id: str) -> tuple[float, float]:
    return BY_ID.get(model_id, {}).get("price", (5.0, 25.0))


def cost(model_id: str, tin: int, tout: int, fast: bool = False) -> float:
    pi, po = price(model_id)
    return (tin / 1e6 * pi + tout / 1e6 * po) * (FAST.get(model_id, 1) if fast else 1)


def usable(settings: dict) -> str:
    """The model chosen in Resume Studio, or the best one there is a key for when the chosen one has none."""
    want = settings.get("tailor_model") or DEFAULT
    if chatgpt.only():
        return plan_model(want)
    if want in BY_ID and ready(split(want)[0]):
        return want
    if want.startswith("chatgpt:"):  # this copy isn't signed in (the website): the same model with the key
        twin = "openai:" + want.split(":", 1)[1]
        if twin in BY_ID and ready("openai"):
            return twin
    have = {p for p in PROVIDER_LABEL if ready(p)}
    return next((m for m in ("anthropic:claude-sonnet-5-6", *BY_ID) if m.split(":")[0] in have), want)


def ready(provider: str) -> bool:
    """Can this account use this provider here and now?"""
    return chatgpt.signed_in() if provider == "chatgpt" else bool(secrets.get(KEY[provider]))


def plan_model(want: str = DEFAULT) -> str:
    """The wanted model on the ChatGPT plan, or the closest one the plan has."""
    mine = [m for m in BY_ID if m.startswith("chatgpt:")]
    has = chatgpt.models()
    order = ["chatgpt:" + want.split(":", 1)[-1], "chatgpt:" + DEFAULT.split(":", 1)[1], *mine]
    return next((m for m in order if m in mine and (not has or split(m)[1] in has)), order[1])


def catalog() -> list[dict]:
    have = {p: ready(p) for p in PROVIDER_LABEL}
    plan = chatgpt.models() if have["chatgpt"] else []
    shown = MODELS if chatgpt.allowed() or chatgpt.only() else [m for m in MODELS if not m["id"].startswith("chatgpt:")]
    return [{**{k: v for k, v in m.items() if k != "price"}, "provider": m["id"].split(":")[0],
             "provider_label": PROVIDER_LABEL[m["id"].split(":")[0]], "available": have[m["id"].split(":")[0]] and (not plan or not m["id"].startswith("chatgpt:") or split(m["id"])[1] in plan),
             "typical_cost": round(cost(m["id"], *TYPICAL), 4)} for m in shown]


def call(model_id: str, system: str, library: str, user: str, schema: dict, max_tokens: int = 16000, *, quick: bool = False, fast: bool = False) -> tuple[dict, int, int, float]:
    """Returns (parsed JSON, tokens in, tokens out incl. reasoning, seconds). `quick`: think less first. `fast`: pay for Fast mode.
    Both are ignored for models they weren't checked with."""
    provider, model = split(model_id)
    key = "" if provider == "chatgpt" else secrets.get(KEY[provider])
    if key is None and chatgpt.only():
        raise ModelError("Your API keys are switched off for AI. Pick a ChatGPT model, or change it under Settings → API keys.")
    if not key and provider != "chatgpt":
        raise ModelError(f"Add your {KEY_LABEL[provider]} in Settings → API keys to use {BY_ID[model_id]['label']}.")
    t0 = time.time()
    fn = {"anthropic": _anthropic, "openai": _openai, "gemini": _gemini, "openrouter": _openrouter, "chatgpt": _chatgpt}[provider]
    kw = {**({"reasoning": {"effort": "low"}} if quick and model_id in QUICK else {}), **({"service_tier": "fast"} if fast and model_id in FAST else {})}
    text, tin, tout = fn(key, model, system, library, user, schema, max_tokens, **({"extra": kw} if kw else {}))
    try:
        data = json.loads(_strip_fence(text))
    except json.JSONDecodeError as e:
        raise ModelError(f"{BY_ID[model_id]['label']} returned an answer that couldn't be read. Try again or pick another model.") from e
    if not isinstance(data, dict):
        raise ModelError(f"{BY_ID[model_id]['label']} returned an answer in the wrong shape.")
    return data, tin, tout, time.time() - t0


def _strip_fence(t: str) -> str:
    t = (t or "").strip()
    if t.startswith("```"):
        t = t.split("\n", 1)[1] if "\n" in t else ""
        t = t.rsplit("```", 1)[0]
    return t.strip()


def _post(url: str, **kw) -> httpx.Response:
    """POST with two retries when the provider is busy or briefly failing (429, 5xx)."""
    for wait in (2, 6, None):
        r = httpx.post(url, **kw)
        if r.status_code not in (429, 500, 502, 503, 504, 529) or wait is None:
            return r
        time.sleep(wait)
    return r


def _http_error(provider: str, r: httpx.Response) -> ModelError:
    try:
        d = r.json()
        msg = (d.get("error") or {}).get("message") if isinstance(d.get("error"), dict) else d.get("error") or d.get("message")
    except Exception:  # noqa: BLE001
        msg = None
    if provider == "openrouter" and r.status_code == 402:
        return ModelError("Your OpenRouter balance is too low for this model. Add credits at openrouter.ai/settings/credits.")
    if r.status_code == 401:  # the provider's own message can quote part of the key, which may be the site owner's
        return ModelError(f"{PROVIDER_LABEL[provider]} didn't accept the API key.")
    if r.status_code in (429, 503, 529):
        return ModelError(f"{PROVIDER_LABEL[provider]} is busy right now (error {r.status_code}). Try again in a minute or pick another model.")
    return ModelError(f"{PROVIDER_LABEL[provider]} error {r.status_code}: {str(msg or r.text)[:200]}")


def _anthropic(key, model, system, library, user, schema, max_tokens):
    import anthropic

    c = anthropic.Anthropic(api_key=key, max_retries=2, timeout=240)
    kw = {}
    if model in ("claude-opus-5-5", "claude-opus-5-6", "claude-sonnet-5-6"):  # a safety refusal is retried on another Claude model
        kw = {"betas": ["server-side-fallback-2026-07-01"], "fallbacks": "default"}
    oc = {"format": {"type": "json_schema", "schema": schema}}
    if model != "claude-haiku-5-5":
        oc["effort"] = "medium"
    try:
        r = c.beta.messages.create(
            model=model, max_tokens=max_tokens,
            system=[{"type": "text", "text": system},
                    {"type": "text", "text": "CANDIDATE FACT LIBRARY:\n" + library, "cache_control": {"type": "ephemeral"}}],
            messages=[{"role": "user", "content": user}], output_config=oc, **kw)
    except anthropic.APIStatusError as e:
        raise ModelError(f"Anthropic error {e.status_code}. Try again in a minute.") from e
    except anthropic.APIConnectionError as e:
        raise ModelError("Couldn't reach Anthropic. Try again.") from e
    if r.stop_reason == "refusal":
        raise ModelError("The AI declined this request. Try a different job description.")
    if r.stop_reason == "max_tokens":
        raise ModelError("The AI answer was cut off. Try again.")
    if r.stop_reason == "schema_enforcement_failed":  # 5.6 models: output is missing or unfinished
        raise ModelError("The AI answer came back incomplete. Try again.")
    u = r.usage
    tin = (u.input_tokens or 0) + (getattr(u, "cache_creation_input_tokens", 0) or 0) + (getattr(u, "cache_read_input_tokens", 0) or 0)
    return next((b.text for b in r.content if b.type == "text"), ""), tin, u.output_tokens or 0


def _openai(key, model, system, library, user, schema, max_tokens, extra=None):
    r = _post("https://api.openai.com/v1/responses", timeout=240, headers={"Authorization": f"Bearer {key}"},
                   json={"model": model, "instructions": system + "\n\nCANDIDATE FACT LIBRARY:\n" + library, "input": user,
                         "max_output_tokens": max_tokens, "store": False, **(extra or {}),
                         "text": {"format": {"type": "json_schema", "name": "resume_plan", "schema": schema, "strict": True}}})
    if r.status_code >= 400:
        raise _http_error("openai", r)
    d = r.json()
    if d.get("status") == "incomplete":
        raise ModelError(f"OpenAI stopped early ({(d.get('incomplete_details') or {}).get('reason', 'incomplete')}). Try again.")
    parts = [c for o in d.get("output", []) if o.get("type") == "message" for c in o.get("content", [])]
    if any(c.get("type") == "refusal" for c in parts):
        raise ModelError("The AI declined this request. Try a different job description.")
    u = d.get("usage", {})
    return "".join(c.get("text", "") for c in parts), u.get("input_tokens", 0), u.get("output_tokens", 0)


def _chatgpt(_key, model, system, library, user, schema, _max_tokens, extra=None):
    try:
        return chatgpt.respond(model, system + "\n\nCANDIDATE FACT LIBRARY:\n" + library, user, schema, "resume_plan", ((extra or {}).get("reasoning") or {}).get("effort"))
    except chatgpt.PlanError as e:
        raise (PlanPaused if e.pause else ModelError)(str(e)) from e


def _gemini(key, model, system, library, user, schema, max_tokens):
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
    body = {"systemInstruction": {"parts": [{"text": system + "\n\nCANDIDATE FACT LIBRARY:\n" + library}]},
            "contents": [{"role": "user", "parts": [{"text": user}]}],
            "generationConfig": {"responseMimeType": "application/json", "responseJsonSchema": schema, "maxOutputTokens": max_tokens}}
    r = _post(url, timeout=240, headers={"x-goog-api-key": key}, json=body)
    if r.status_code == 400:  # schema feature not accepted: fall back to describing the schema in the prompt
        body["generationConfig"].pop("responseJsonSchema")
        body["contents"][0]["parts"][0]["text"] = user + "\n\nReturn JSON matching this schema:\n" + json.dumps(schema)
        r = _post(url, timeout=240, headers={"x-goog-api-key": key}, json=body)
    if r.status_code >= 400:
        raise _http_error("gemini", r)
    d = r.json()
    cands = d.get("candidates") or []
    if not cands or not (cands[0].get("content") or {}).get("parts"):
        raise ModelError(f"Gemini returned no answer ({(cands[0].get('finishReason') if cands else 'blocked')}). Try again.")
    if cands[0].get("finishReason") == "MAX_TOKENS":
        raise ModelError("The AI answer was cut off. Try again.")
    u = d.get("usageMetadata", {})
    text = "".join(p.get("text", "") for p in cands[0]["content"]["parts"] if not p.get("thought"))
    return text, u.get("promptTokenCount", 0), u.get("candidatesTokenCount", 0) + u.get("thoughtsTokenCount", 0)


def _openrouter(key, model, system, library, user, schema, max_tokens):
    r = _post("https://openrouter.ai/api/v1/chat/completions", timeout=240,
                   headers={"Authorization": f"Bearer {key}", "X-Title": "Job Radar"},
                   json={"model": model, "max_tokens": min(max_tokens, 8000),  # OpenRouter reserves credit for the whole limit
                         "messages": [{"role": "system", "content": system + "\n\nCANDIDATE FACT LIBRARY:\n" + library},
                                      {"role": "user", "content": user}],
                         "response_format": {"type": "json_schema", "json_schema": {"name": "resume_plan", "strict": True, "schema": schema}},
                         "provider": {"require_parameters": True}})
    if r.status_code >= 400:
        raise _http_error("openrouter", r)
    d = r.json()
    if d.get("error"):
        raise ModelError(f"OpenRouter error: {str(d['error'])[:200]}")
    ch = (d.get("choices") or [{}])[0]
    if ch.get("finish_reason") == "length":
        raise ModelError("The AI answer was cut off. Try again.")
    u = d.get("usage", {})
    return (ch.get("message") or {}).get("content") or "", u.get("prompt_tokens", 0), u.get("completion_tokens", 0)
