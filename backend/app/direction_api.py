"""HTTP API for the Direction page and the first-run step (direction.py). Local only, behind the Zuvo token."""

from __future__ import annotations

import asyncio

from fastapi import APIRouter, Header, HTTPException, Request

from . import direction
from .security import is_token_valid

router = APIRouter(prefix="/api/direction")


def _auth(token: str | None) -> None:
    if not is_token_valid(token):
        raise HTTPException(status_code=401, detail="Invalid token")


async def _body(request: Request) -> dict:
    try:
        data = await request.json()
    except ValueError:
        raise HTTPException(400, "Expected JSON") from None
    if not isinstance(data, dict):
        raise HTTPException(400, "Expected a JSON object")
    return data


@router.get("")
async def get_state(x_jarvis_token: str | None = Header(default=None)):
    _auth(x_jarvis_token)
    return await asyncio.to_thread(direction.state)


@router.post("/suggest")
async def suggest(request: Request, x_jarvis_token: str | None = Header(default=None)):
    _auth(x_jarvis_token)
    body = await _body(request)
    answers = body.get("answers")
    if not isinstance(answers, dict):
        raise HTTPException(400, "answers missing")
    return await asyncio.to_thread(direction.suggest, answers)


@router.post("/choose")
async def choose(request: Request, x_jarvis_token: str | None = Header(default=None)):
    _auth(x_jarvis_token)
    body = await _body(request)
    try:
        chosen = await asyncio.to_thread(direction.choose, int(body.get("index", -1)))
    except (ValueError, TypeError) as e:
        raise HTTPException(400, str(e)) from None
    return {"chosen": chosen, "progress": direction.progress()}


@router.post("/task")
async def task(request: Request, x_jarvis_token: str | None = Header(default=None)):
    _auth(x_jarvis_token)
    body = await _body(request)
    try:
        return await asyncio.to_thread(direction.set_task, int(body.get("week", 0)), int(body.get("task", -1)), bool(body.get("done")))
    except (ValueError, TypeError) as e:
        raise HTTPException(400, str(e)) from None


@router.get("/lessons")
async def lessons(force: bool = False, x_jarvis_token: str | None = Header(default=None)):
    """Free lessons from the internet for the next step (found by Zuvo; cached per step)."""
    _auth(x_jarvis_token)
    return {"lessons": await asyncio.to_thread(direction.find_lessons, force), "progress": direction.progress()}


@router.post("/next-stage")
async def next_stage(x_jarvis_token: str | None = Header(default=None)):
    _auth(x_jarvis_token)
    try:
        chosen = await asyncio.to_thread(direction.next_stage)
    except ValueError as e:
        raise HTTPException(400, str(e)) from None
    return {"chosen": chosen, "progress": direction.progress()}
