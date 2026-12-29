"""Signing in with ChatGPT, on the Mac app only (rules in app/chatgpt.py)."""
from __future__ import annotations

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import RedirectResponse
from pydantic import BaseModel

from . import chatgpt, db
from .models import AuditLog
from .routes_extra import owner_only

router = APIRouter()


def _log(kind: str, **detail) -> None:
    with db.session_scope() as s:
        s.add(AuditLog(kind=kind, detail=detail))


@router.get("/api/chatgpt")
def show():
    owner_only()
    return chatgpt.status()


class StartIn(BaseModel):
    other: bool = False  # a different ChatGPT account than last time


@router.post("/api/chatgpt/start")
def start(body: StartIn, request: Request):
    owner_only()
    try:
        return {"url": chatgpt.start(request.scope["server"][1], body.other)}
    except chatgpt.SignInError as e:
        raise HTTPException(409, "You can only sign in with ChatGPT in Job Radar on your Mac.") from e


@router.get(chatgpt.CALLBACK)
def callback(request: Request):
    """OpenAI sends the browser here. The page gets one fixed word, never text or a code from the address."""
    owner_only()
    try:
        chatgpt.finish(dict(request.query_params))
        chatgpt.set_only(True)  # signing in is how the owner stops paying for API keys; the switch is on the same card
        _log("chatgpt_signed_in")
        word = "ok"
    except chatgpt.SignInError as e:
        word = e.code
    return RedirectResponse(f"/?chatgpt={word}#settings", status_code=303, headers={"Referrer-Policy": "no-referrer", "Cache-Control": "no-store"})


@router.post("/api/chatgpt/signout")
def sign_out():
    owner_only()
    if not chatgpt.allowed():
        raise HTTPException(409, "Sign out in Job Radar on your Mac.")
    ended = chatgpt.sign_out()
    _log("chatgpt_signed_out", confirmed=ended)
    return {**chatgpt.status(), "ended": ended}


class OnlyIn(BaseModel):
    on: bool


@router.put("/api/chatgpt/only")
def set_only(body: OnlyIn):
    owner_only()
    chatgpt.set_only(body.on)
    _log("chatgpt_only", on=body.on)
    return chatgpt.status()
