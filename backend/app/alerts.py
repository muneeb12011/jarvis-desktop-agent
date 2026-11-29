"""
Intelligence alerts (Phase 5): which events deserve to interrupt you, and how.

Every new event the monitor stores passes through :meth:`Alerter.handle`. The decision is plain code (no model call)
and is saved on the event (meta["alert"]) so the dashboard can show why something did or didn't alert:

    muted      a rule says ignore events like this
    snoozed    you snoozed its source (or everything) for a while
    below      not important enough (priority under your threshold and no rule asks for it)
    duplicate  the same thing alerted within the last hour (same source, type and title)
    limit      more than max_per_hour alerts this hour; it waits in the dashboard
    quiet      quiet hours: held, then summed up in one message when quiet hours end
    sent       shown in the HUD (and pushed to paired phones through the existing phone channel)

Rules, first match wins:  {"source": "github:*", "type": "workflow.*", "keywords": "deploy, prod",
                           "action": "alert" | "mute", "priority": 0-3 (optional, overrides the event's)}
Patterns are shell-style (* and ?). Urgent events (3) still get through quiet hours unless you switch that off.

Settings live in intel_alerts.json in the data folder (nothing secret). Alert text is the event's title, which
outside people may have written: it is shown and pushed as plain text and never given to the model as an order.
"""

from __future__ import annotations

import datetime as dt
import fnmatch
import json
import logging
import os
import re
import tempfile
import threading
import time
import uuid
from collections import deque
from collections.abc import Callable
from typing import Any

from . import config, events

logger = logging.getLogger(__name__)

DEFAULTS: dict[str, Any] = {
    "enabled": True,
    "min_priority": events.HIGH,
    "quiet": {"on": True, "start": "22:00", "end": "07:00"},
    "quiet_allow_urgent": True,
    "speak": False,
    "phone": True,
    "max_per_hour": 6,
    "rules": [],
    "snoozed": {},
}
DUPLICATE_WINDOW = 3600.0
MAX_RULES = 50
_HHMM = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")
_PATTERN = re.compile(r"^[A-Za-z0-9_.:/*?\-]{0,120}$")

_lock = threading.RLock()


def _path():
    return config.DATA_DIR / "intel_alerts.json"


_cache: tuple[tuple, dict] | None = None


def settings() -> dict:
    """The current settings for deciding, read from disk only when the file changed. Do not modify the result."""
    global _cache
    try:
        st = _path().stat()
        key: tuple = (str(_path()), st.st_mtime_ns, st.st_size)
    except OSError:
        key = (str(_path()), None, None)
    cached = _cache
    if cached is not None and cached[0] == key:
        return cached[1]
    data = load()
    _cache = (key, data)
    return data


def load() -> dict:
    try:
        data = json.loads(_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        data = {}
    out = json.loads(json.dumps(DEFAULTS))
    if isinstance(data, dict):
        for k in DEFAULTS:
            if k in data:
                out[k] = data[k]
    return out


def _write(data: dict) -> None:
    path = _path()
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".alerts-")
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=1)
    os.replace(tmp, path)
    global _cache
    _cache = None


def _clean_rule(r: Any) -> dict:
    if not isinstance(r, dict):
        raise ValueError("a rule must be an object")
    source, type_ = str(r.get("source") or "*").strip(), str(r.get("type") or "*").strip()
    if not _PATTERN.match(source) or not _PATTERN.match(type_):
        raise ValueError("source and type may only use letters, digits, . : / - _ * ?")
    action = str(r.get("action") or "alert")
    if action not in ("alert", "mute"):
        raise ValueError("action must be alert or mute")
    out = {"id": str(r.get("id") or uuid.uuid4().hex[:8])[:16], "name": events.clean_text(r.get("name", ""), 60),
           "source": source or "*", "type": type_ or "*", "keywords": events.clean_text(r.get("keywords", ""), 200),
           "action": action}
    if r.get("priority") not in (None, ""):
        out["priority"] = max(events.LOW, min(events.URGENT, int(r["priority"])))
    return out


def update(changes: dict) -> dict:
    """Apply settings from the HUD. Unknown keys are ignored; bad values raise ValueError (nothing is saved)."""
    with _lock:
        cur = load()
        for k, v in (changes or {}).items():
            if k == "enabled" or k in ("speak", "phone", "quiet_allow_urgent"):
                cur[k] = bool(v)
            elif k == "min_priority":
                cur[k] = max(events.LOW, min(events.URGENT, int(v)))
            elif k == "max_per_hour":
                cur[k] = max(1, min(60, int(v)))
            elif k == "quiet":
                q = dict(cur["quiet"])
                if not isinstance(v, dict):
                    raise ValueError("quiet must be an object")
                for part in ("start", "end"):
                    if part in v:
                        if not _HHMM.match(str(v[part])):
                            raise ValueError("quiet hours are HH:MM, e.g. 22:00")
                        q[part] = str(v[part])
                if "on" in v:
                    q["on"] = bool(v["on"])
                cur["quiet"] = q
            elif k == "rules":
                if not isinstance(v, list) or len(v) > MAX_RULES:
                    raise ValueError(f"rules must be a list of at most {MAX_RULES}")
                cur["rules"] = [_clean_rule(r) for r in v]
        _write(cur)
        return cur


def add_rule(rule: dict) -> dict:
    with _lock:
        cur = load()
        if len(cur["rules"]) >= MAX_RULES:
            raise ValueError(f"At most {MAX_RULES} rules.")
        r = _clean_rule(rule)
        cur["rules"].append(r)
        _write(cur)
        return r


def remove_rule(rule_id: str) -> bool:
    with _lock:
        cur = load()
        keep = [r for r in cur["rules"] if r.get("id") != rule_id]
        if len(keep) == len(cur["rules"]):
            return False
        cur["rules"] = keep
        _write(cur)
        return True


def snooze(source: str = "*", minutes: float = 60, now: float | None = None) -> float:
    """Hold alerts from sources matching `source` ("*" = everything) for `minutes` (0 = un-snooze)."""
    now = time.time() if now is None else now
    if not _PATTERN.match(source or "*"):
        raise ValueError("bad source pattern")
    with _lock:
        cur = load()
        sn = {k: v for k, v in (cur.get("snoozed") or {}).items() if float(v) > now}
        until = now + max(0.0, min(7 * 1440.0, float(minutes))) * 60
        if minutes and until > now:
            sn[source or "*"] = until
        else:
            sn.pop(source or "*", None)
        cur["snoozed"] = sn
        _write(cur)
        return until if minutes else 0.0


# ---------------------------------------------------------------- deciding


def in_quiet(settings: dict, when: dt.datetime) -> bool:
    q = settings.get("quiet") or {}
    if not q.get("on"):
        return False
    start, end = q.get("start", "22:00"), q.get("end", "07:00")
    hm = when.strftime("%H:%M")
    if start == end:
        return False
    return start <= hm < end if start < end else (hm >= start or hm < end)


def _match(pattern: str, value: str) -> bool:
    return fnmatch.fnmatchcase(value, pattern or "*")


def matching_rule(settings: dict, ev: events.Event) -> dict | None:
    text = f"{ev.title}\n{ev.content}".lower()
    for r in settings.get("rules") or []:
        if not (_match(r.get("source", "*"), ev.source) or _match(r.get("source", "*"), ev.source.split(":", 1)[0])):
            continue
        if not _match(r.get("type", "*"), ev.type):
            continue
        words = [w.strip().lower() for w in re.split(r"[,;]", r.get("keywords") or "") if w.strip()]
        if words and not any(re.search(r"(?<!\w)" + re.escape(w) + r"(?!\w)", text) for w in words):
            continue
        return r
    return None


def _snoozed(settings: dict, source: str, now: float) -> bool:
    for pat, until in (settings.get("snoozed") or {}).items():
        if float(until) > now and (_match(pat, source) or _match(pat, source.split(":", 1)[0])):
            return True
    return False


def _group(ev: events.Event) -> str:
    return f"{ev.source}|{ev.type}|{re.sub(r'[^a-z0-9]+', ' ', ev.title.lower()).strip()}"


def source_label(source: str) -> str:
    base, _, rest = source.partition(":")
    if base == "github":
        return "GitHub " + rest.removeprefix("repo/") if rest.startswith("repo/") else "GitHub"
    return {"rss": "Feed", "web": "Page"}.get(base, base.capitalize())


class Alerter:
    def __init__(self, deliver: Callable[[dict], Any] | None = None, clock: Callable[[], float] = time.time,
                 local: Callable[[float], dt.datetime] | None = None) -> None:
        self.deliver = deliver  # gets the HUD payload; main.py broadcasts it (the phone channel listens there)
        self.clock = clock
        self.local = local or (lambda t: dt.datetime.fromtimestamp(t))
        self._recent: dict[str, float] = {}  # group -> last alert time
        self._sent: deque[float] = deque(maxlen=200)
        self._maybe_held = True  # events held by quiet hours may be waiting (also after a restart: they're in events.db)
        self.last: deque[dict] = deque(maxlen=50)

    def decide(self, ev: events.Event, now: float | None = None) -> tuple[str, int]:
        """(decision, effective priority) for one event. Pure apart from the duplicate/limit memory."""
        now = self.clock() if now is None else now
        s = settings()
        if not s.get("enabled", True):
            return "off", ev.priority
        rule = matching_rule(s, ev)
        prio = int(rule["priority"]) if rule and "priority" in rule else ev.priority
        if rule and rule["action"] == "mute":
            return "muted", prio
        if _snoozed(s, ev.source, now):
            return "snoozed", prio
        if not rule and prio < int(s.get("min_priority", events.HIGH)):
            return "below", prio
        if rule and rule["action"] == "alert" and "priority" not in rule:
            prio = max(prio, int(s.get("min_priority", events.HIGH)))
        g = _group(ev)
        if now - self._recent.get(g, -1e18) < DUPLICATE_WINDOW:
            return "duplicate", prio
        if in_quiet(s, self.local(now)) and not (prio >= events.URGENT and s.get("quiet_allow_urgent", True)):
            return "quiet", prio
        while self._sent and now - self._sent[0] > 3600:
            self._sent.popleft()
        if len(self._sent) >= int(s.get("max_per_hour", 6)) and prio < events.URGENT:
            return "limit", prio
        return "sent", prio

    def handle(self, ev: events.Event) -> None:
        """The monitor's handler. Never raises for a delivery problem (the event would be retried and re-alert)."""
        now = self.clock()
        decision, prio = self.decide(ev, now)
        if decision == "sent":
            self._recent[_group(ev)] = now
            self._sent.append(now)
            self._send(self.payload(ev, prio))
        elif decision == "quiet":
            self._recent[_group(ev)] = now
            self._maybe_held = True
        events.finish(ev.id, meta={"alert": decision, "alert_priority": prio})
        self.last.append({"id": ev.id, "alert": decision, "at": now})

    def payload(self, ev: events.Event, prio: int) -> dict:
        s = settings()
        text = f"{source_label(ev.source)}: {ev.title}"[:300]
        return {"type": "reminder", "kind": "intel", "text": text, "speak": bool(s.get("speak")),
                "event_id": ev.id, "url": ev.url, "priority": prio, "phone": bool(s.get("phone", True))}

    def _send(self, payload: dict) -> None:
        if not self.deliver:
            return
        try:
            self.deliver(payload)
        except Exception:
            logger.warning("alert delivery failed", exc_info=True)

    def tick(self, now: float | None = None) -> int:
        """Called by the monitor after each round: when quiet hours are over, sum up what was held, once."""
        now = self.clock() if now is None else now
        if not self._maybe_held or in_quiet(settings(), self.local(now)):
            return 0
        self._maybe_held = False
        items = [e for e in events.recent(500, statuses=(events.DONE,)) if e.meta.get("alert") == "quiet"]
        if not items:
            return 0
        items.sort(key=lambda e: -e.priority)
        top = "; ".join(f"{source_label(e.source)}: {e.title}" for e in items[:3])
        more = f" and {len(items) - 3} more" if len(items) > 3 else ""
        self._sent.append(now)
        self._send({"type": "reminder", "kind": "intel", "speak": False, "phone": bool(settings().get("phone", True)),
                    "text": f"While it was quiet: {len(items)} alert{'s' if len(items) != 1 else ''}. {top}{more}"[:500],
                    "event_id": items[0].id, "url": items[0].url, "priority": max(e.priority for e in items)})
        for e in items:
            events.finish(e.id, meta={"alert": "sent_after_quiet"})
        return len(items)


ALERTER: Alerter | None = None
