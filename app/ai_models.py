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

from . import secrets

KEY = {"anthropic": "anthropic_api_key", "openai": "openai_api_key", "gemini": "gemini_api_key", "openrouter": "openrouter_api_key"}
KEY_LABEL = {"anthropic": "Anthropic key", "openai": "OpenAI key", "gemini": "Gemini key", "openrouter": "OpenRouter key"}
PROVIDER_LABEL = {"anthropic": "Anthropic", "openai": "OpenAI", "gemini": "Google Gemini", "openrouter": "Open models (OpenRouter)"}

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
BY_ID = {m["id"]: m for m in MODELS}
DEFAULT = "openai:gpt-6.2-sol"  # close to Astra in the blind comparison with the stricter prompt, at 40% of the cost, 2026-12-24
TYPICAL = (15000, 4000)  # tokens in/out of one tailoring run (measured on Opus, 2026-12-18)
# Writing a resume with less thinking first: 24 seconds instead of 37, and a tie in a blind comparison on 4 postings (2026-12-28).
# The prompt already makes the model fill in a worksheet before it writes. Only models that were compared are listed.
QUICK = {"openai:gpt-6.2-sol"}
FAST = {"openai:gpt-6.2-sol": 2}  # OpenAI's Fast mode: the same model, sooner, at this many times the price


class ModelError(ValueError):
    pass


def split(model_id: str) -> tuple[str, str]:
    if model_id not in BY_ID:
        raise ModelError("Unknown model")
    p, m = model_id.split(":", 1)
    return p, m


def on_plan(model_id: str) -> bool:
    """Paid by the owner's ChatGPT plan, so it costs nothing extra (app/chatgpt.py)."""
    from . import chatgpt
    return chatgpt.covers(model_id)


def price(model_id: str) -> tuple[float, float]:
    """What a request costs now: nothing on the ChatGPT plan, else the list price."""
    return (0.0, 0.0) if on_plan(model_id) else list_price(model_id)


def list_price(model_id: str) -> tuple[float, float]:
    return BY_ID.get(model_id, {}).get("price", (5.0, 25.0))


def cost(model_id: str, tin: int, tout: int, fast: bool = False) -> float:
    pi, po = price(model_id)
    return (tin / 1e6 * pi + tout / 1e6 * po) * (FAST.get(model_id, 1) if fast else 1)


def usable(settings: dict) -> str:
    """The model chosen in Resume Studio, or the best one there is a key for when the chosen one has none."""
    from . import chatgpt
    want = settings.get("tailor_model") or DEFAULT
    if chatgpt.keys_off(settings) or chatgpt.on_backup():  # only your ChatGPT plan: never another company's paid model instead
        return chatgpt.model(settings)
    if want in BY_ID and (on_plan(want) or secrets.get(KEY[split(want)[0]])):
        return want
    have = {p for p, k in KEY.items() if secrets.get(k)}
    return next((m for m in ("anthropic:claude-sonnet-5-6", *BY_ID) if m.split(":")[0] in have), want)


def catalog() -> list[dict]:
    from . import chatgpt
    plan, off = chatgpt.covers(), chatgpt.keys_off()
    have = {p: bool(secrets.get(k)) or (plan and p == "openai") for p, k in KEY.items()}
    return [{**{k: v for k, v in m.items() if k != "price"}, "provider": m["id"].split(":")[0],
             "provider_label": PROVIDER_LABEL[m["id"].split(":")[0]], "available": have[m["id"].split(":")[0]],
             "plan": plan and m["id"].startswith("openai:"),
             "why": ("only on your Mac" if m["id"].startswith("openai:") else "paid key, switched off") if off else "",
             "typical_cost": 0.0 if plan and m["id"].startswith("openai:") else round(sum(n / 1e6 * p for n, p in zip(TYPICAL, m["price"], strict=True)), 4)} for m in MODELS]


def call(model_id: str, system: str, library: str, user: str, schema: dict, max_tokens: int = 16000, *, quick: bool = False, fast: bool = False, plan: bool = False) -> tuple[dict, int, int, float]:
    """Returns (parsed JSON, tokens in, tokens out incl. reasoning, seconds). `quick`: think less first. `fast`: pay for Fast mode.
    Both are ignored for models they weren't checked with. `plan`: counted as paid by the ChatGPT plan, so never use a key."""
    from . import chatgpt
    provider, model = split(model_id)
    t0 = time.time()
    if provider == "openai" and on_plan(model_id):
        text, tin, tout = chatgpt.ask(model, system + "\n\nCANDIDATE FACT LIBRARY:\n" + library, user, schema,
                                      {"effort": "low"} if quick and model_id in QUICK else None)
        return _parsed(model_id, text), tin, tout, time.time() - t0
    if provider == "openai" and (why := chatgpt.refuses()):
        raise chatgpt.PlanLimit(why)
    if provider != "openai" and chatgpt.keys_off():
        raise ModelError("You chose to use only your ChatGPT plan, so pick one of OpenAI's models.")
    if plan:  # a request running beside this one just reached the limit
        raise chatgpt.PlanLimit("You've just reached your ChatGPT limit. Try again to use your API key.")
    key = secrets.get(KEY[provider])
    if not key:
        raise ModelError(f"Add your {KEY_LABEL[provider]} in Settings → API keys to use {BY_ID[model_id]['label']}.")
    fn = {"anthropic": _anthropic, "openai": _openai, "gemini": _gemini, "openrouter": _openrouter}[provider]
    kw = {**({"reasoning": {"effort": "low"}} if quick and model_id in QUICK else {}), **({"service_tier": "fast"} if fast and model_id in FAST else {})}
    text, tin, tout = fn(key, model, system, library, user, schema, max_tokens, **({"extra": kw} if kw else {}))
    return _parsed(model_id, text), tin, tout, time.time() - t0


def _parsed(model_id: str, text: str) -> dict:
    try:
        data = json.loads(_strip_fence(text))
    except json.JSONDecodeError as e:
        raise ModelError(f"{BY_ID[model_id]['label']} returned an answer that couldn't be read. Try again or pick another model.") from e
    if not isinstance(data, dict):
        raise ModelError(f"{BY_ID[model_id]['label']} returned an answer in the wrong shape.")
    return data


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
