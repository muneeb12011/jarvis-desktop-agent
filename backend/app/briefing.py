"""
The daily briefing: once a day (08:00 by default, or the first time Zuvo runs after that), one short summary of
what changed: today's reminders, important alerts from the last day, what is new in your sources by topic, where
sources disagree, finished research, and watches that stopped working.

No model call: it is built from the knowledge store (knowstore.py), the events store and reminders, so it is free
and instant. It is kept per day (Feeds page shows it, "brief me" reads it) and delivered as a HUD notice that the
phone also receives. Speaking it is off unless you switch it on.
"""

from __future__ import annotations

import asyncio
import datetime as dt
import json
import logging
import re
import time
from collections.abc import Callable

from . import knowstore

logger = logging.getLogger(__name__)

CHECK_EVERY = 60.0
_TIME = re.compile(r"^([01]\d|2[0-3]):([0-5]\d)$")


def settings() -> dict:
    return {
        "on": knowstore.kv_get("briefing_on", "1") == "1",
        "time": knowstore.kv_get("briefing_time", "08:00"),
        "speak": knowstore.kv_get("briefing_speak", "0") == "1",
    }


def save_settings(on: bool | None = None, at: str | None = None, speak: bool | None = None) -> dict:
    if at is not None:
        at = str(at).strip()
        if not _TIME.match(at):
            raise ValueError("the briefing time is HH:MM, e.g. 08:00")
        knowstore.kv_set("briefing_time", at)
    if on is not None:
        knowstore.kv_set("briefing_on", "1" if on else "0")
    if speak is not None:
        knowstore.kv_set("briefing_speak", "1" if speak else "0")
    return settings()


def _since_last(now: float) -> float:
    with knowstore._lock:
        r = knowstore._db().execute("SELECT made FROM briefings ORDER BY made DESC LIMIT 1").fetchone()
    last = r[0] if r else 0.0
    return max(last, now - 36 * 3600) if last else now - 24 * 3600


def build(now: float | None = None, weather: bool = True) -> dict:
    """Today's briefing as data: {"day", "made", "sections": [{"title", "lines"}], "speech"}."""
    now = time.time() if now is None else now
    since = _since_last(now)
    when = dt.datetime.fromtimestamp(now)
    sections: list[dict] = []
    speech: list[str] = [f"Here's your briefing for {when.strftime('%A %d %B')}."]

    try:
        from . import direction

        step = direction.today_step()
        if step:
            sections.append({"title": "Your direction", "lines": [step]})
            speech.append("Today's step: " + step.split(": ", 1)[-1].split(" (")[0] + ".")
    except Exception:
        logger.debug("briefing direction skipped", exc_info=True)

    if weather:
        try:
            from . import config
            from .tools.web import weather_brief

            if config.HOME_CITY:
                w = weather_brief(config.HOME_CITY)
                if w:
                    sections.append({"title": "Weather", "lines": [f"{w} in {config.HOME_CITY}."]})
        except Exception:
            logger.debug("briefing weather skipped", exc_info=True)

    try:
        from . import memory

        end = dt.datetime.combine(when.date(), dt.time(23, 59)).timestamp()
        today = [r for r in memory.pending_reminders() if r["due_at"] <= end]
        if today:
            lines = [f"{dt.datetime.fromtimestamp(r['due_at']).strftime('%I:%M %p').lstrip('0')}: {r['text']}" for r in today[:6]]
            sections.append({"title": "Today", "lines": lines})
            speech.append(f"You have {len(today)} reminder{'s' if len(today) != 1 else ''} today.")
    except Exception:
        logger.debug("briefing reminders skipped", exc_info=True)

    try:
        from . import events

        important = [e for e in events.recent(100, "", events.HIGH) if e.ts >= since and e.status != "dismissed"]
        if important:
            sections.append({"title": "Important", "lines": [knowstore.clean(e.title, 160) for e in important[:5]]})
            speech.append(f"{len(important)} important alert{'s' if len(important) != 1 else ''} came in.")
    except Exception:
        logger.debug("briefing events skipped", exc_info=True)

    new = [f for f in knowstore.latest(300, since=since) if f["kind"] != "research"]
    picks = knowstore.for_you(new, 3)
    if picks:  # first: what is about the things you care about (learned from what you open and hide)
        sections.insert(0, {"title": "Worth your time", "lines": [
            f"{knowstore.clean(f['text'], 140)} ({f['source_name'] or f['source']}; about {', '.join(f['why'])})" for f in picks]})
        speech.append("Worth your time: " + knowstore.clean(picks[0]["text"], 100) + ".")
    if new:
        by_topic: dict[str, list[dict]] = {}
        for f in new:
            by_topic.setdefault(f["topic"] or f["source_name"] or "Other", []).append(f)
        lines = []
        for topic, fs in sorted(by_topic.items(), key=lambda kv: -len(kv[1]))[:6]:
            tops = "; ".join(knowstore.clean(f["text"], 90) for f in fs[:2])
            lines.append(f"{topic} ({len(fs)} new): {tops}")
        sections.append({"title": "New in your sources", "lines": lines})
        speech.append(f"{len(new)} new things in your sources, most from {sorted(by_topic.items(), key=lambda kv: -len(kv[1]))[0][0]}.")

    conf = knowstore.conflicts(5)
    if conf:
        sections.append({"title": "Sources disagree", "lines": [
            f"{g['subject']}: " + " vs ".join(f"{f['source_name'] or f['source']} says {knowstore.clean(f['text'], 70)}"
                                         for f in g["facts"][:2]) for g in conf]})
        speech.append(f"Sources disagree on {len(conf)} thing{'s' if len(conf) != 1 else ''}; have a look in Feeds.")

    done = [r for r in knowstore.reports(20) if r["status"] == "done" and (r["finished"] or 0) >= since]
    if done:
        sections.append({"title": "Research finished", "lines": [f"{r['topic']}: {knowstore.clean(r['summary'], 160)}" for r in done[:4]]})

    try:
        from . import monitor

        if monitor.MONITOR:
            broken = [s for s in monitor.MONITOR.status().get("sources", []) if s.get("last_error") or s.get("paused")]
            if broken:
                sections.append({"title": "Needs a look", "lines": [
                    f"{s.get('name') or s['key']}: {knowstore.clean(s.get('last_error') or s.get('paused'), 100)}" for s in broken[:4]]})
    except Exception:
        logger.debug("briefing monitor skipped", exc_info=True)

    if len(speech) == 1:
        speech.append("Nothing new since the last one.")
    return {"day": when.strftime("%Y-%m-%d"), "made": now, "sections": sections, "speech": " ".join(speech)}


def save(b: dict) -> None:
    with knowstore._lock:
        knowstore._db().execute("INSERT OR REPLACE INTO briefings(day, made, data) VALUES (?,?,?)",
                                (b["day"], b["made"], json.dumps(b)[:60000]))


def today(now: float | None = None) -> dict | None:
    day = dt.datetime.fromtimestamp(time.time() if now is None else now).strftime("%Y-%m-%d")
    with knowstore._lock:
        r = knowstore._db().execute("SELECT data FROM briefings WHERE day = ?", (day,)).fetchone()
    try:
        return json.loads(r[0]) if r else None
    except ValueError:
        return None


def as_text(b: dict) -> str:
    out = [b.get("speech", "")]
    for s in b.get("sections", []):
        out.append(f"\n{s['title']}:")
        out.extend(f"- {line}" for line in s["lines"])
    return "\n".join(out).strip()


def due(now: float | None = None) -> bool:
    """True when today's briefing should be made now: on, past the time, not made yet today."""
    now = time.time() if now is None else now
    s = settings()
    if not s["on"]:
        return False
    when = dt.datetime.fromtimestamp(now)
    hh, mm = (int(x) for x in s["time"].split(":"))
    if when.hour * 60 + when.minute < hh * 60 + mm:
        return False
    return today(now) is None


def make_and_save(now: float | None = None) -> dict:
    b = build(now)
    save(b)
    return b


async def run(deliver: Callable[[dict], object], ready: Callable[[], bool] = lambda: True) -> None:
    """Supervised loop (main.py): makes the briefing once a day and hands the HUD notice to `deliver`.
    Waits for the HUD to be open (`ready`) so the briefing isn't made for nobody at 08:00 on a closed PC."""
    await asyncio.sleep(20)
    while True:
        try:
            if ready() and await asyncio.to_thread(due):
                b = await asyncio.to_thread(make_and_save)
                s = settings()
                first = b["speech"]
                res = deliver({"type": "reminder", "kind": "briefing", "text": first, "speak": s["speak"], "phone": True})
                if asyncio.iscoroutine(res):
                    await res
                knowstore._changed("briefing")
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.warning("daily briefing failed", exc_info=True)
        await asyncio.sleep(CHECK_EVERY)
