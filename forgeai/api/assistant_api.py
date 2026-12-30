"""Guided-selling assistant: conversations are private to their author and tools run with the caller's permissions."""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Path
from pydantic import BaseModel, Field

from forgeai import assistant
from forgeai.api.deps import Principal, require
from forgeai.security import rate_limit

router = APIRouter(prefix="/api/assistant")
ID = Path(..., min_length=1, max_length=32, pattern=r"^[A-Za-z0-9_-]+$")


class Message(BaseModel):
    message: str = Field(min_length=1, max_length=assistant.MAX_MESSAGE)
    conversation_id: str | None = Field(None, max_length=32, pattern=r"^[A-Za-z0-9_-]+$")


class Confirm(BaseModel):
    proposal_id: str = Field(min_length=1, max_length=32, pattern=r"^[A-Za-z0-9_-]+$")


def _limit(p: Principal) -> None:
    allowed, retry = rate_limit(f"assistant:{p.tenant}:{p.actor}", 60, 60)
    if not allowed:
        raise HTTPException(429, f"Too many assistant messages; retry in {retry}s", headers={"Retry-After": str(retry)})


@router.post("/messages")
async def post_message(body: Message, p: Principal = Depends(require("quote:read"))):
    _limit(p)
    if not body.message.strip():
        raise HTTPException(422, "Message is empty")
    try:
        return await assistant.respond(p, body.message, body.conversation_id)
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from exc


@router.get("/conversations")
def list_conversations(p: Principal = Depends(require("quote:read"))):
    return assistant.conversations(p)


@router.get("/conversations/{conversation_id}")
def get_conversation(conversation_id: str = ID, p: Principal = Depends(require("quote:read"))):
    try:
        return assistant.conversation(p, conversation_id)
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from exc


@router.delete("/conversations/{conversation_id}", status_code=204)
def delete_conversation(conversation_id: str = ID, p: Principal = Depends(require("quote:read"))):
    try:
        assistant.delete(p, conversation_id)
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from exc


@router.post("/conversations/{conversation_id}/confirm")
async def confirm(body: Confirm, conversation_id: str = ID, p: Principal = Depends(require("rfq:create"))):
    _limit(p)
    try:
        return await assistant.confirm(p, conversation_id, body.proposal_id)
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from exc
    except PermissionError as exc:
        raise HTTPException(403, str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(502, str(exc)) from exc
