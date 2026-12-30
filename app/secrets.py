"""API keys. Never logged, never returned by the API (only set / not set).

Where they live:
- Mac (local): macOS Keychain, service "job-radar".
- Cloud or shared (JR_MASTER_KEY set): table secret_values, Fernet-encrypted with JR_MASTER_KEY.
Environment variables with the upper-case name (e.g. ANTHROPIC_API_KEY) are also honoured, read-only.
"""
from __future__ import annotations

import os

from cryptography.fernet import Fernet

from . import runtime

SERVICE = "job-radar"

# name -> (label, group, where to get it, is_url_like)
CATALOG: dict[str, dict] = {
    "anthropic_api_key": {"label": "Anthropic API key", "group": "AI",
                          "help": "Turns on AI explanations, rewrites, cover letters and prep. Separate from Claude Pro/Max.",
                          "link": "https://console.anthropic.com/settings/keys", "placeholder": "sk-ant-…"},
    "openai_api_key": {"label": "OpenAI API key", "group": "AI", "help": "Lets Resume Studio use GPT models.",
                       "link": "https://platform.openai.com/api-keys", "placeholder": "sk-…"},
    "gemini_api_key": {"label": "Google Gemini API key", "group": "AI", "help": "Lets Resume Studio use Gemini models.",
                       "link": "https://aistudio.google.com/apikey", "placeholder": "AIza…"},
    "openrouter_api_key": {"label": "OpenRouter API key (optional)", "group": "AI",
                           "help": "One key for open models (DeepSeek, Kimi, GLM, Qwen, gpt-oss) in Resume Studio. Pay-as-you-go credits.",
                           "link": "https://openrouter.ai/settings/keys", "placeholder": "sk-or-…"},
    "theirstack_api_key": {"label": "TheirStack API key", "group": "Job data", "help": "Paid job-search API (budgeted).",
                           "link": "https://app.theirstack.com/settings/api-key", "placeholder": "eyJ…"},
    "adzuna_app_id": {"label": "Adzuna app ID (free)", "group": "Job data",
                      "help": "Adds Adzuna's Canadian search, which gathers postings from thousands of sites. Sign up, then copy the Application ID.",
                      "link": "https://developer.adzuna.com/signup", "placeholder": "8 characters"},
    "adzuna_app_key": {"label": "Adzuna app key (free)", "group": "Job data", "help": "The Application Key from the same Adzuna page.",
                       "link": "https://developer.adzuna.com/admin/access_details", "placeholder": "32 characters"},
    "github_token": {"label": "GitHub token (optional)", "group": "Job data",
                     "help": "Read-only, public repos. Only raises rate limits for the GitHub job lists.",
                     "link": "https://github.com/settings/personal-access-tokens/new", "placeholder": "github_pat_…"},
    "gmail_address": {"label": "Gmail address", "group": "Email", "help": "The mailbox your application emails arrive in.", "link": "", "placeholder": "you@gmail.com"},
    "gmail_app_password": {"label": "Gmail app password", "group": "Email",
                           "help": "Lets Job Radar read job emails every morning, and send a networking letter when you press Send. Google gives you 16 letters to paste here (it needs 2-Step Verification). "
                                   "An app password can open the whole mailbox; Job Radar reads it without changing anything and never sends by itself. Delete it at Google at any time to cut the access.",
                           "link": "https://myaccount.google.com/apppasswords", "placeholder": "16 letters"},
    "hunter_api_key": {"label": "Hunter key", "group": "Networking",
                       "help": "Finds a work email from a LinkedIn link you paste, or by name and company. The free plan has 50 lookups a month; "
                               "one is used only when an address is found.",
                       "link": "https://hunter.io/api-keys", "placeholder": "40 letters and numbers"},
    "firecrawl_api_key": {"label": "Firecrawl key", "group": "Networking",
                          "help": "Finds people by company, position and city on the Network page, then their work email. It uses your Firecrawl credits, only when you press a button.",
                          "link": "https://www.firecrawl.dev/app/api-keys", "placeholder": "fc-…"},
    "discord_bot_token": {"label": "Discord bot token", "group": "Discord bot",
                          "help": "Developer Portal → your app → Bot → Reset Token. Needed for Save/Dismiss buttons.",
                          "link": "https://discord.com/developers/applications", "placeholder": "MTE…"},
    "discord_public_key": {"label": "Discord app public key", "group": "Discord bot",
                           "help": "Developer Portal → General Information → Public Key. Needed only for the hosted (Vercel) version.",
                           "link": "https://discord.com/developers/applications", "placeholder": "64 hex characters"},
    "discord_webhook": {"label": "Discord webhook URL", "group": "Discord",
                        "help": "In your Discord server: channel → Edit Channel → Integrations → Webhooks → New Webhook → Copy Webhook URL. All alerts go there.",
                        "link": "https://support.discord.com/hc/en-us/articles/228383668", "placeholder": "https://discord.com/api/webhooks/…"},
    "discord_webhook_top-picks": {"label": "Webhook #top-picks", "group": "Discord webhooks (fallback, no buttons)",
                                  "help": "Channel → Edit → Integrations → Webhooks → Copy URL.", "link": "", "placeholder": "https://discord.com/api/webhooks/…"},
    "discord_webhook_urgent": {"label": "Webhook #urgent", "group": "Discord webhooks (fallback, no buttons)", "help": "", "link": "", "placeholder": "https://discord.com/api/webhooks/…"},
    "discord_webhook_reminders": {"label": "Webhook #reminders", "group": "Discord webhooks (fallback, no buttons)", "help": "", "link": "", "placeholder": "https://discord.com/api/webhooks/…"},
    "discord_webhook_weekly-digest": {"label": "Webhook #weekly-digest", "group": "Discord webhooks (fallback, no buttons)", "help": "", "link": "", "placeholder": "https://discord.com/api/webhooks/…"},
    "discord_webhook_system": {"label": "Webhook #system", "group": "Discord webhooks (fallback, no buttons)", "help": "", "link": "", "placeholder": "https://discord.com/api/webhooks/…"},
}
KNOWN = {k: v["label"] for k, v in CATALOG.items()}
INTERNAL = {"data_encryption_key"}


def _db_mode() -> bool:
    return bool(runtime.master_key())


def _box() -> Fernet:
    return Fernet(runtime.master_key().encode())


def _env_value(name: str) -> str | None:
    return os.environ.get(name.upper().replace("-", "_")) or None


def get(name: str) -> str | None:
    """This account's own key, else the owner's when the owner shares it with them and they agreed to pay (app/shared.py)."""
    v = own(name)
    if v:
        return v
    from . import shared, tenancy
    if shared.lends(name):
        with tenancy.acting_as(tenancy.OWNER):
            return own(name)
    return None


AI_KEYS = {k for k, v in CATALOG.items() if v["group"] == "AI"}


def own(name: str) -> str | None:
    """This account's key, ready to be used. The owner's AI keys can't be while only the ChatGPT plan may be used."""
    if name in AI_KEYS:
        from . import chatgpt
        if chatgpt.keys_off() or (chatgpt.on_backup() and name != "openai_api_key"):
            return None
    return stored(name)


def stored(name: str) -> str | None:
    """The saved key, whether or not it may be used now: to show that it is set, or for a free check."""
    if name == "data_encryption_key" and _db_mode():
        return runtime.master_key()
    from . import tenancy
    owner = tenancy.is_owner()
    v = _env_value(name) if owner else None  # server keys belong to the owner
    if v:
        return v
    if _db_mode():
        from . import db, memo
        from .models import SecretValue
        try:
            enc = memo.get("key", tenancy.key(name))
            if enc is memo.MISSING:
                with db.session_scope() as s:
                    row = s.get(SecretValue, tenancy.key(name))
                    enc = row.value_enc if row else None
                memo.put("key", tenancy.key(name), enc)
            return _box().decrypt(enc.encode()).decode() if enc else None
        except Exception:  # noqa: BLE001
            return None
    if runtime.CLOUD or not owner:
        return None
    try:
        import keyring
        return keyring.get_password(SERVICE, name)
    except Exception:  # noqa: BLE001
        return None


def set(name: str, value: str) -> None:  # noqa: A001
    if name not in CATALOG and name not in INTERNAL:
        raise ValueError("Unknown key name")
    value = value.strip()
    if _db_mode():
        from . import db, memo, tenancy
        from .models import SecretValue
        memo.drop("key", tenancy.key(name))
        with db.session_scope() as s:
            row = s.get(SecretValue, tenancy.key(name))
            enc = _box().encrypt(value.encode()).decode()
            if row:
                row.value_enc = enc
            else:
                s.add(SecretValue(name=tenancy.key(name), value_enc=enc))
        return
    if runtime.CLOUD:
        raise RuntimeError("JR_MASTER_KEY is not set on the server, so keys can't be stored. Add it in Vercel → Settings → Environment Variables.")
    import keyring
    keyring.set_password(SERVICE, name, value)


def delete(name: str) -> None:
    if name not in CATALOG:
        raise ValueError("Unknown key name")
    if _db_mode():
        from . import db, memo, tenancy
        from .models import SecretValue
        memo.drop("key", tenancy.key(name))
        with db.session_scope() as s:
            row = s.get(SecretValue, tenancy.key(name))
            if row:
                s.delete(row)
        return
    import keyring
    try:
        keyring.delete_password(SERVICE, name)
    except Exception:  # noqa: BLE001, S110 - nothing to delete
        pass


def status() -> dict[str, bool]:
    """Which keys work for this account: its own, and the owner's if they are shared with it."""
    from . import shared, tenancy
    have = own_status()
    lent = [k for k in shared.SERVICE if not have[k] and shared.lends(k)]
    if lent:
        with tenancy.acting_as(tenancy.OWNER):
            theirs = own_status()
        have |= {k: theirs[k] for k in lent}
    return have


def own_status() -> dict[str, bool]:
    """Which keys are set. One query for all of them (and no decrypting) instead of one round-trip per key."""
    from . import tenancy
    have = {k for k in KNOWN if tenancy.is_owner() and _env_value(k)}
    if _db_mode():
        from . import db, memo
        from .models import SecretValue
        seen = {k: memo.get("key", tenancy.key(k)) for k in KNOWN}
        if memo.MISSING not in seen.values():  # this page has read them all already
            return {k: k in have or bool(seen[k]) for k in KNOWN}
        try:
            with db.session_scope() as s:
                from sqlalchemy import select
                names = {tenancy.key(k): k for k in KNOWN}
                have |= {names[n] for n in s.execute(select(SecretValue.name).where(SecretValue.name.in_(list(names)))).scalars()}
        except Exception:  # noqa: BLE001, S110 - database not ready: report keys as missing
            pass
        return {k: k in have for k in KNOWN}
    return {k: k in have or bool(stored(k)) for k in KNOWN}


def where() -> str:
    if _db_mode():
        return "database (encrypted with JR_MASTER_KEY)"
    return "server environment (missing JR_MASTER_KEY)" if runtime.CLOUD else "macOS Keychain"


def _fernet() -> Fernet:
    key = get("data_encryption_key")
    if not key:
        if runtime.CLOUD:
            raise RuntimeError("JR_MASTER_KEY is not set")
        key = Fernet.generate_key().decode()
        set("data_encryption_key", key)
    return Fernet(key.encode())


def encrypt(text: str) -> str:
    return _fernet().encrypt(text.encode()).decode()


def decrypt(token: str) -> str:
    return _fernet().decrypt(token.encode()).decode()
