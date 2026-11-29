"""
HTTP API for the HUD's Feeds page: the knowledge store (knowstore.py), research (research.py) and the daily
briefing (briefing.py). Local only, behind the Zuvo token like every other /api route. Everything here is
something the user clicked. Fact text came from outside: it is returned for display (the HUD sets it as text,
never as HTML).
"""

from __future__ import annotations

import asyncio

from fastapi import APIRouter, Header, HTTPException, Request

from . import briefing, discover, knowstore, research
from .security import is_token_valid

router = APIRouter(prefix="/api/knowledge")
NOTIFY = None  # main.py sets this (research notices)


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


def _overview(q: str, topic: str, limit: int, view: str = "", offset: int = 0) -> dict:
    if view == "foryou" and not q.strip():
        items = knowstore.ranked(limit, offset)
    else:
        items = knowstore.search(q, limit=limit) if q.strip() else knowstore.latest(limit, topic=topic)
    picks = {f["id"]: f["why"] for f in knowstore.for_you(items, 5)}
    for f in items:
        if f["id"] in picks:
            f["for_you"] = picks[f["id"]]
    return {
        "counts": knowstore.counts(),
        "topics": knowstore.topics(),
        "items": items,
        "conflicts": knowstore.conflicts(20),
        "reports": knowstore.reports(15),
        "researching": research.running(),
        "research_left": max(0, research.DAILY_LIMIT - research.started_today()),
        "briefing": briefing.today(),
        "briefing_settings": briefing.settings(),
        "discover": discover.status(),
    }


@router.get("/overview")
async def overview(q: str = "", topic: str = "", limit: int = 60, view: str = "", offset: int = 0,
                   x_jarvis_token: str | None = Header(default=None)):
    _auth(x_jarvis_token)
    return await asyncio.to_thread(_overview, q[:200], topic[:80], max(1, min(limit, 200)), view[:20], max(0, min(offset, 2000)))


@router.post("/discover")
async def discover_now(request: Request, x_jarvis_token: str | None = Header(default=None)):
    """Fetch fresh posts for your interests now; {"more": true} gets the next page (Load more)."""
    _auth(x_jarvis_token)
    body = await _body(request)
    return await asyncio.to_thread(discover.fetch, None, bool(body.get("more")))


@router.get("/facts/{fact_id}/history")
async def fact_history(fact_id: str, x_jarvis_token: str | None = Header(default=None)):
    _auth(x_jarvis_token)
    return {"versions": await asyncio.to_thread(knowstore.history, fact_id[:40])}


@router.post("/facts/{fact_id}/keep")
async def keep_fact(fact_id: str, x_jarvis_token: str | None = Header(default=None)):
    _auth(x_jarvis_token)
    try:
        return await asyncio.to_thread(knowstore.resolve, fact_id[:40])
    except ValueError as e:
        raise HTTPException(400, str(e)) from None


@router.post("/facts/{fact_id}/useful")
async def useful_fact(fact_id: str, request: Request, x_jarvis_token: str | None = Header(default=None)):
    _auth(x_jarvis_token)
    body = await _body(request)
    return {"ok": await asyncio.to_thread(knowstore.feedback, fact_id[:40], bool(body.get("useful", True)))}


@router.post("/facts/{fact_id}/dismiss")
async def dismiss_fact(fact_id: str, x_jarvis_token: str | None = Header(default=None)):
    _auth(x_jarvis_token)
    return {"ok": await asyncio.to_thread(knowstore.dismiss, fact_id[:40])}


@router.post("/research")
async def start_research(request: Request, x_jarvis_token: str | None = Header(default=None)):
    _auth(x_jarvis_token)
    body = await _body(request)
    res = await asyncio.to_thread(research.start, str(body.get("topic", ""))[:200], NOTIFY)
    if res.get("error"):
        raise HTTPException(400, res["error"])
    return res


@router.post("/briefing/now")
async def briefing_now(x_jarvis_token: str | None = Header(default=None)):
    _auth(x_jarvis_token)
    b = await asyncio.to_thread(briefing.make_and_save)
    return {"briefing": b}


@router.post("/briefing/settings")
async def briefing_settings(request: Request, x_jarvis_token: str | None = Header(default=None)):
    _auth(x_jarvis_token)
    body = await _body(request)
    try:
        s = briefing.save_settings(
            on=bool(body["on"]) if "on" in body else None,
            at=str(body["time"]) if "time" in body else None,
            speak=bool(body["speak"]) if "speak" in body else None,
        )
    except ValueError as e:
        raise HTTPException(400, str(e)) from None
    return {"ok": True, "settings": s}
