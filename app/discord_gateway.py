"""Mac only: receive button clicks over Discord's gateway (no public URL needed).

If an Interactions Endpoint URL is set in the Discord Developer Portal (the Vercel version), Discord sends clicks
there instead and this listener simply sees none. Runs in a daemon thread with its own event loop.
"""
from __future__ import annotations

import asyncio
import logging
import threading

import httpx

from . import discord_bot

log = logging.getLogger("jobradar.discord")
_thread: threading.Thread | None = None
state = {"status": "off", "error": None, "user": None}


def _respond(interaction_id: str, token: str, body: dict) -> None:
    r = httpx.post(f"{discord_bot.API}/interactions/{interaction_id}/{token}/callback", json=body, timeout=10)
    if r.status_code >= 400:
        log.warning("interaction callback failed: %s", r.status_code)


def _handle(raw: dict) -> None:
    from . import db
    from .settings_store import get_settings
    with db.session_scope() as s:
        body = discord_bot.handle_interaction(s, get_settings(s), raw)
    _respond(raw["id"], raw["token"], body)


def _run(tok: str) -> None:
    import discord

    class Client(discord.Client):
        async def on_ready(self):
            state.update(status="connected", user=str(self.user), error=None)

        async def on_interaction(self, it: discord.Interaction):
            if it.type != discord.InteractionType.component:
                return
            raw = {"id": str(it.id), "token": it.token, "type": discord_bot.COMPONENT, "data": dict(it.data or {}),
                   "user": {"id": str(it.user.id)},
                   "message": {"content": it.message.content if it.message else ""}}
            await asyncio.get_running_loop().run_in_executor(None, _handle, raw)

    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    client = Client(intents=discord.Intents.none())
    try:
        state["status"] = "connecting"
        loop.run_until_complete(client.start(tok))
    except Exception as e:  # noqa: BLE001
        state.update(status="error", error=str(e)[:200])
    finally:
        loop.close()


def start(settings: dict) -> dict:
    global _thread
    tok = discord_bot.token()
    if not tok or not settings.get("discord", {}).get("gateway_on_mac", True):
        state["status"] = "off"
        return state
    if _thread and _thread.is_alive():
        return state
    _thread = threading.Thread(target=_run, args=(tok,), daemon=True, name="discord-gateway")
    _thread.start()
    return state
