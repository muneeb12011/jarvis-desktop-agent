"""
HTTP API for the HUD's Intelligence section (Settings > Intelligence). Local only, behind the Zuvo token like every
other /api route; the phone keeps its own channel. Everything here is something the user clicked, so it needs no
approval card, but it can only reach what the dashboard shows: connections, watches, alert settings and events.
Event text is outside content: it is returned for display (the HUD sets it as text, never as HTML).
"""

from __future__ import annotations

import asyncio
from typing import Any

from fastapi import APIRouter, Header, HTTPException, Request

from . import alerts, connectors, correlate, events, monitor, watches
from .security import is_token_valid

router = APIRouter(prefix="/api/intel")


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


def _bad(e: Exception) -> HTTPException:
    return HTTPException(400, str(e)[:300])


def _overview(limit: int = 40, important: bool = False) -> dict[str, Any]:
    mon = monitor.MONITOR
    status = mon.status() if mon else {"running": False, "sources": [], "counts": events.counts(), "stats": {}}
    conns = [
        {k: c[k] for k in ("id", "name", "connected", "enabled", "status", "error", "sources", "can_revoke")}
        for c in connectors.public_list()
        if c["connected"] or c["sources"]
    ]
    evs = events.recent(limit, "", events.HIGH if important else events.LOW)
    return {
        "monitor": status,
        "connections": conns,
        "watches": [watches.public(w) for w in watches.all_watches()],
        "alerts": alerts.load(),
        "events": [e.public() for e in evs],
        "suggestions": correlate.suggestions(20),
    }


@router.get("/overview")
async def overview(limit: int = 40, important: bool = False, x_jarvis_token: str | None = Header(default=None)):
    _auth(x_jarvis_token)
    return await asyncio.to_thread(_overview, max(1, min(200, limit)), important)


@router.post("/alerts")
async def save_alerts(request: Request, x_jarvis_token: str | None = Header(default=None)):
    _auth(x_jarvis_token)
    try:
        return {"ok": True, "alerts": alerts.update(await _body(request))}
    except (ValueError, TypeError) as e:
        raise _bad(e) from None


@router.post("/rules")
async def add_rule(request: Request, x_jarvis_token: str | None = Header(default=None)):
    _auth(x_jarvis_token)
    try:
        return {"ok": True, "rule": alerts.add_rule(await _body(request))}
    except (ValueError, TypeError) as e:
        raise _bad(e) from None


@router.post("/rules/{rule_id}/remove")
async def remove_rule(rule_id: str, x_jarvis_token: str | None = Header(default=None)):
    _auth(x_jarvis_token)
    return {"ok": alerts.remove_rule(rule_id)}


@router.post("/snooze")
async def snooze(request: Request, x_jarvis_token: str | None = Header(default=None)):
    _auth(x_jarvis_token)
    b = await _body(request)
    try:
        until = alerts.snooze(str(b.get("source") or "*"), float(b.get("minutes", 60)))
    except (ValueError, TypeError) as e:
        raise _bad(e) from None
    return {"ok": True, "until": until}


@router.post("/events/{event_id}/dismiss")
async def dismiss(event_id: str, x_jarvis_token: str | None = Header(default=None)):
    _auth(x_jarvis_token)
    return {"ok": await asyncio.to_thread(events.dismiss, event_id)}


@router.post("/suggestions/decide")
async def decide_suggestion(request: Request, x_jarvis_token: str | None = Header(default=None)):
    """Approve (run once) or reject one suggestion. Lockdown and your tool policy can still refuse it."""
    _auth(x_jarvis_token)
    b = await _body(request)
    return await asyncio.to_thread(correlate.decide, str(b.get("event_id", ""))[:40], str(b.get("id", ""))[:20],
                                   b.get("approve") is True, "you (PC)")


@router.post("/sources/check")
async def check_now(request: Request, x_jarvis_token: str | None = Header(default=None)):
    """Check one source on the next round (a few seconds), without waiting for its interval."""
    _auth(x_jarvis_token)
    key = str((await _body(request)).get("key", ""))
    known = {d.key for d in monitor.MONITOR.sources()} if monitor.MONITOR else set()
    if key not in known:
        raise HTTPException(404, "Unknown source")
    events.save_source_state(key, next_run=0.0)
    return {"ok": True}


@router.post("/sources/interval")
async def set_interval(request: Request, x_jarvis_token: str | None = Header(default=None)):
    _auth(x_jarvis_token)
    b = await _body(request)
    mon = monitor.MONITOR
    if not mon:
        raise HTTPException(503, "The monitor isn't running")
    try:
        value = mon.set_interval(str(b.get("key", "")), float(b.get("minutes", 0)) * 60)
    except KeyError:
        raise HTTPException(404, "Unknown source") from None
    except (ValueError, TypeError) as e:
        raise _bad(e) from None
    return {"ok": True, "interval": value}


@router.post("/watches")
async def add_watch(request: Request, x_jarvis_token: str | None = Header(default=None)):
    _auth(x_jarvis_token)
    b = await _body(request)
    try:
        w = await asyncio.to_thread(
            watches.add_watch, str(b.get("kind", "")), str(b.get("url", "")), str(b.get("name", "")),
            float(b.get("minutes") or 0), str(b.get("keywords", "")), str(b.get("contains", "")),
            events.HIGH if b.get("important") else events.NORMAL,
        )
    except (ValueError, TypeError) as e:
        raise _bad(e) from None
    return {"ok": True, "watch": watches.public(w)}


@router.post("/watches/{watch_id}")
async def change_watch(watch_id: int, request: Request, x_jarvis_token: str | None = Header(default=None)):
    _auth(x_jarvis_token)
    b = await _body(request)
    if b.get("remove"):
        return {"ok": await asyncio.to_thread(watches.remove_watch, watch_id)}
    return {"ok": await asyncio.to_thread(watches.set_watch_enabled, watch_id, bool(b.get("enabled", True)))}


@router.post("/connections/{cid}")
async def change_connection(cid: str, request: Request, x_jarvis_token: str | None = Header(default=None)):
    _auth(x_jarvis_token)
    b = await _body(request)
    if b.get("health"):
        return await asyncio.to_thread(connectors.health, cid)
    if "source" in b:
        return await asyncio.to_thread(connectors.set_source_enabled, cid, str(b["source"]), bool(b.get("on")))
    return await asyncio.to_thread(connectors.set_enabled, cid, bool(b.get("enabled", True)))


# ---------------------------------------------------------------- the phone (over its own paired channel)

_PHONE_ALERT_KEYS = ("enabled", "min_priority", "quiet", "quiet_allow_urgent", "phone", "max_per_hour")


def _short(text: Any, n: int) -> str:
    text = str(text or "")
    return text if len(text) <= n else text[: n - 1] + "…"


def phone_view() -> dict:
    """What the phone's Alerts card shows: smaller than the HUD's overview (no settings it can't change)."""
    mon = monitor.MONITOR
    st = mon.status() if mon else {"running": False, "sources": []}
    evs = [{"id": e.id, "source": e.source, "type": e.type, "ts": e.ts, "title": e.title, "content": _short(e.content, 300),
            "url": e.url, "priority": e.priority, "status": e.status, "alert": e.meta.get("alert", "")}
           for e in events.recent(30, "", events.LOW)]
    sugg = correlate.suggestions(10)
    for s in sugg:
        s["diagnosis"] = _short(s.get("diagnosis"), 1500)
    return {
        "type": "intel",
        "running": bool(st.get("running")),
        "sources": [{k: s.get(k) for k in ("key", "name", "last_ok", "last_error", "paused", "failures")}
                    for s in st.get("sources", [])],
        "alerts": alerts.load(),
        "events": evs,
        "suggestions": sugg,
    }


def phone(msg: dict, who: str) -> dict:
    """One request from the paired phone app (mobile.handle, kind "intel"). Runs in a worker thread."""
    op = str(msg.get("op", "list"))
    note = ""
    try:
        if op == "decide":
            r = correlate.decide(str(msg.get("event_id", ""))[:40], str(msg.get("id", ""))[:20],
                                 msg.get("approve") is True, who)
            note = r.get("message", "")
        elif op == "dismiss":
            events.dismiss(str(msg.get("event_id", ""))[:40])
        elif op == "snooze":
            alerts.snooze(str(msg.get("source") or "*")[:120], float(msg.get("minutes", 60)))
        elif op == "alerts":
            changes = msg.get("changes") if isinstance(msg.get("changes"), dict) else {}
            alerts.update({k: v for k, v in changes.items() if k in _PHONE_ALERT_KEYS})
            note = "Saved."
        elif op == "rule_add":
            alerts.add_rule(msg.get("rule") if isinstance(msg.get("rule"), dict) else {})
            note = "Rule added."
        elif op == "rule_remove":
            alerts.remove_rule(str(msg.get("id", ""))[:16])
        elif op == "check":
            key = str(msg.get("key", ""))
            if monitor.MONITOR and key in {d.key for d in monitor.MONITOR.sources()}:
                events.save_source_state(key, next_run=0.0)
                note = "Checking it now."
        elif op != "list":
            return {"type": "intel", "error": "Unknown request."}
    except (ValueError, TypeError) as e:
        return {**phone_view(), "error": str(e)[:300]}
    return {**phone_view(), "message": note}
