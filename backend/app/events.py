"""
The intelligence event store: everything Zuvo hears from outside (a GitHub notification, a new feed item, a page
that changed, a webhook) becomes one normalized Event in `events.db` in the data folder.

    Event: id, source ("github:notifications"), type ("issue.opened"), ts (UTC epoch, when it happened),
           received, ref (the service's own id), url, title, content, priority (0 low .. 3 urgent),
           provenance ({"kind": "integration", "trust": "untrusted", ...}), status, attempts, expires

Rules this module keeps (tests check them):
- The same thing is stored once. The dedupe key is source + the service's own id, or source + type + a hash of
  the text when the service gives no id, so a re-poll or a webhook redelivery is ignored, not re-processed.
- Timestamps are normalized to UTC epoch seconds (ISO 8601 with or without zone, RFC 2822 mail dates, epoch s/ms).
  An unreadable or far-future time becomes the time it arrived, and the event says so in meta.
- Only known sources may add events (register_source), and source names have a fixed shape.
- Content from outside is untrusted data, always: it is stored capped and stripped of control characters, its
  provenance says untrusted, and nothing here ever hands it to the model as an instruction.
- Processing: new -> processing -> done, or failed (retried later with exponential backoff + jitter) -> dead after
  MAX_ATTEMPTS. An event still "processing" when Zuvo stopped goes back to "new" on the next start (recover()).
- Events expire (default 7 days): an expired event is never processed. History is kept 30 days, then deleted.

Also here: monitor state per source (cursor, next run, failures, pause) and a lease so only one monitor runs,
plus webhook signature checks (GitHub-style HMAC, Slack v0) for later webhook receivers.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import hmac
import json
import logging
import os
import random
import re
import sqlite3
import threading
import time
import uuid
from dataclasses import asdict, dataclass, field
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Any

from . import config

logger = logging.getLogger(__name__)

NEW, PROCESSING, DONE, FAILED, DEAD, EXPIRED, DISMISSED = (
    "new", "processing", "done", "failed", "dead", "expired", "dismissed"
)
LOW, NORMAL, HIGH, URGENT = 0, 1, 2, 3
MAX_ATTEMPTS = 5
DEFAULT_TTL = 7 * 86400.0
RETENTION = 30 * 86400.0
MAX_CONTENT = 8000
MAX_TITLE = 300
FUTURE_SLACK = 86400.0  # a clock a day ahead is tolerated; more than that is not believed

_SOURCE_RX = re.compile(r"^[a-z][a-z0-9_-]{0,39}(:[A-Za-z0-9_.\-/]{1,80})?$")
_CTRL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f​-‏‪-‮⁦-⁩]")

_lock = threading.RLock()
_conn: sqlite3.Connection | None = None
_conn_path: Path | None = None
_path_override: Path | None = None
_known: set[str] = {"rss", "web", "webhook", "test"}  # connection ids are added by the monitor


@dataclass
class Event:
    id: str
    source: str
    type: str
    ts: float
    received: float
    ref: str = ""
    url: str = ""
    title: str = ""
    content: str = ""
    priority: int = NORMAL
    provenance: dict = field(default_factory=dict)
    status: str = NEW
    dedupe: str = ""
    expires: float = 0.0
    attempts: int = 0
    next_try: float = 0.0
    error: str = ""
    meta: dict = field(default_factory=dict)

    def public(self) -> dict:
        d = asdict(self)
        d.pop("dedupe", None)
        return d


# ---------------------------------------------------------------- storage


def use_path(path: Path | None) -> None:
    """Tests point the store at a throwaway file. None = the data folder."""
    global _path_override
    with _lock:
        _path_override = path
        _close()


def _path() -> Path:
    return _path_override or (config.DATA_DIR / "events.db")


def _close() -> None:
    global _conn, _conn_path
    if _conn is not None:
        try:
            _conn.close()
        except sqlite3.Error:
            pass
    _conn, _conn_path = None, None


def _db() -> sqlite3.Connection:
    global _conn, _conn_path
    path = _path()
    if _conn is not None and _conn_path == path:
        return _conn
    _close()
    path.parent.mkdir(parents=True, exist_ok=True)
    c = sqlite3.connect(path, timeout=10, check_same_thread=False, isolation_level=None)
    c.row_factory = sqlite3.Row
    c.execute("PRAGMA journal_mode=WAL")
    c.execute("PRAGMA synchronous=NORMAL")
    c.executescript(
        """
        CREATE TABLE IF NOT EXISTS events(
            id TEXT PRIMARY KEY, source TEXT NOT NULL, type TEXT NOT NULL, ts REAL NOT NULL, received REAL NOT NULL,
            ref TEXT, url TEXT, title TEXT, content TEXT, priority INTEGER NOT NULL DEFAULT 1, provenance TEXT,
            status TEXT NOT NULL, dedupe TEXT NOT NULL UNIQUE, expires REAL NOT NULL, attempts INTEGER NOT NULL DEFAULT 0,
            next_try REAL NOT NULL DEFAULT 0, error TEXT, meta TEXT
        );
        CREATE INDEX IF NOT EXISTS events_status ON events(status, next_try);
        CREATE INDEX IF NOT EXISTS events_ts ON events(ts);
        CREATE INDEX IF NOT EXISTS events_source ON events(source, ts);
        CREATE TABLE IF NOT EXISTS sources(
            key TEXT PRIMARY KEY, cursor TEXT, next_run REAL NOT NULL DEFAULT 0, failures INTEGER NOT NULL DEFAULT 0,
            last_ok REAL, last_error TEXT, interval REAL, paused TEXT, polls INTEGER NOT NULL DEFAULT 0
        );
        CREATE TABLE IF NOT EXISTS lease(name TEXT PRIMARY KEY, owner TEXT NOT NULL, until REAL NOT NULL);
        """
    )
    _conn, _conn_path = c, path
    return c


def register_source(name: str) -> None:
    """Allow events from a source family (a connection id, "rss", "web"...)."""
    base = name.split(":", 1)[0]
    if not _SOURCE_RX.match(base):
        raise ValueError(f"bad source name {name!r}")
    _known.add(base)


def valid_source(source: str) -> bool:
    return bool(_SOURCE_RX.match(source or "")) and source.split(":", 1)[0] in _known


# ---------------------------------------------------------------- normalization


def parse_ts(value: Any, now: float | None = None) -> tuple[float, bool]:
    """(UTC epoch seconds, guessed). guessed=True when the value couldn't be read or wasn't believable."""
    now = time.time() if now is None else now
    ts: float | None = None
    try:
        if isinstance(value, bool) or value is None or value == "":
            ts = None
        elif isinstance(value, int | float):
            ts = float(value) / (1000.0 if value > 1e11 else 1.0)
        elif isinstance(value, dt.datetime):
            ts = (value if value.tzinfo else value.replace(tzinfo=dt.UTC)).timestamp()
        else:
            text = str(value).strip()
            if re.fullmatch(r"\d{9,13}(\.\d+)?", text):
                return parse_ts(float(text), now)
            try:
                d = dt.datetime.fromisoformat(text.replace("Z", "+00:00"))
            except ValueError:
                d = parsedate_to_datetime(text)
            ts = (d if d.tzinfo else d.replace(tzinfo=dt.UTC)).timestamp()
    except (TypeError, ValueError, OverflowError, IndexError):
        ts = None
    if ts is None or ts <= 0 or ts > now + FUTURE_SLACK:
        return now, True
    return ts, False


def clean_text(text: Any, limit: int) -> str:
    s = _CTRL.sub("", str(text or ""))
    s = re.sub(r"[ \t]+\n", "\n", s).strip()
    return s[:limit]


def dedupe_key(source: str, type_: str, external_id: str = "", title: str = "", content: str = "") -> str:
    if external_id:
        basis = f"{source}|id|{external_id}"
    else:
        body = re.sub(r"\s+", " ", f"{title}\n{content}").strip().lower()
        basis = f"{source}|{type_}|{hashlib.sha256(body.encode()).hexdigest()}"
    return hashlib.sha256(basis.encode()).hexdigest()


def normalize(
    source: str,
    type: str,  # noqa: A002  (the field is called type everywhere else)
    *,
    title: str = "",
    content: str = "",
    ref: str = "",
    url: str = "",
    ts: Any = None,
    external_id: str = "",
    priority: int = NORMAL,
    ttl: float | None = None,
    meta: dict | None = None,
    via: str = "poll",
    now: float | None = None,
) -> Event:
    """Build one Event from whatever a source gave. Raises ValueError for an unknown or malformed source."""
    now = time.time() if now is None else now
    if not valid_source(source):
        raise ValueError(f"events from {source!r} aren't allowed")
    type_ = re.sub(r"[^a-z0-9_.\-]", "", str(type or "").lower())[:60] or "update"
    when, guessed = parse_ts(ts, now)
    title_c = clean_text(title, MAX_TITLE)
    content_c = clean_text(content, MAX_CONTENT)
    ext = str(external_id or "")[:200]
    meta = dict(meta or {})
    if guessed:
        meta["ts_guessed"] = True
    if url and not re.match(r"^https?://", str(url), re.I):
        url = ""  # no javascript:, file: or data: links from outside
    try:
        prio = max(LOW, min(URGENT, int(priority)))
    except (TypeError, ValueError):
        prio = NORMAL
    return Event(
        id=uuid.uuid4().hex,
        source=source,
        type=type_,
        ts=when,
        received=now,
        ref=str(ref or ext)[:200],
        url=str(url)[:1000],
        title=title_c,
        content=content_c,
        priority=prio,
        provenance={"kind": "integration", "trust": "untrusted", "source": source, "via": via},
        dedupe=dedupe_key(source, type_, ext, title_c, content_c),
        expires=now + (DEFAULT_TTL if ttl is None else max(60.0, float(ttl))),
        meta=meta,
    )


def _row(r: sqlite3.Row) -> Event:
    return Event(
        id=r["id"], source=r["source"], type=r["type"], ts=r["ts"], received=r["received"], ref=r["ref"] or "",
        url=r["url"] or "", title=r["title"] or "", content=r["content"] or "", priority=r["priority"],
        provenance=json.loads(r["provenance"] or "{}"), status=r["status"], dedupe=r["dedupe"], expires=r["expires"],
        attempts=r["attempts"], next_try=r["next_try"], error=r["error"] or "", meta=json.loads(r["meta"] or "{}"),
    )


def add(ev: Event) -> bool:
    """Store an event. False when it is a duplicate of one already stored (nothing changes then)."""
    with _lock:
        cur = _db().execute(
            "INSERT OR IGNORE INTO events(id,source,type,ts,received,ref,url,title,content,priority,provenance,status,"
            "dedupe,expires,attempts,next_try,error,meta) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (ev.id, ev.source, ev.type, ev.ts, ev.received, ev.ref, ev.url, ev.title, ev.content, ev.priority,
             json.dumps(ev.provenance), ev.status, ev.dedupe, ev.expires, ev.attempts, ev.next_try, ev.error,
             json.dumps(ev.meta, default=str)),
        )
        return cur.rowcount == 1


def add_many(evs: list[Event]) -> list[bool]:
    """Store several events in one transaction (one disk sync instead of one per event). Same answers as add()."""
    if not evs:
        return []
    out = []
    with _lock:
        db = _db()
        db.execute("BEGIN")
        try:
            for ev in evs:
                cur = db.execute(
                    "INSERT OR IGNORE INTO events(id,source,type,ts,received,ref,url,title,content,priority,provenance,"
                    "status,dedupe,expires,attempts,next_try,error,meta) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (ev.id, ev.source, ev.type, ev.ts, ev.received, ev.ref, ev.url, ev.title, ev.content, ev.priority,
                     json.dumps(ev.provenance), ev.status, ev.dedupe, ev.expires, ev.attempts, ev.next_try, ev.error,
                     json.dumps(ev.meta, default=str)),
                )
                out.append(cur.rowcount == 1)
            db.execute("COMMIT")
        except BaseException:
            db.execute("ROLLBACK")
            raise
    return out


def update_meta(event_id: str, meta: dict) -> bool:
    """Merge keys into an event's meta without touching its status (suggestions, a diagnosis found later)."""
    with _lock:
        old = _db().execute("SELECT meta FROM events WHERE id=?", (event_id,)).fetchone()
        if not old:
            return False
        merged = {**json.loads(old["meta"] or "{}"), **meta}
        _db().execute("UPDATE events SET meta=? WHERE id=?", (json.dumps(merged, default=str), event_id))
        return True


def get(event_id: str) -> Event | None:
    with _lock:
        r = _db().execute("SELECT * FROM events WHERE id=?", (event_id,)).fetchone()
    return _row(r) if r else None


def recent(limit: int = 50, source: str = "", min_priority: int = LOW, statuses: tuple[str, ...] = ()) -> list[Event]:
    q = "SELECT * FROM events WHERE priority>=?"
    args: list[Any] = [min_priority]
    if source:
        q += " AND (source=? OR source LIKE ?)"
        args += [source, f"{source}:%"]
    if statuses:
        q += f" AND status IN ({','.join('?' * len(statuses))})"
        args += list(statuses)
    q += " ORDER BY ts DESC LIMIT ?"
    args.append(max(1, min(500, int(limit))))
    with _lock:
        return [_row(r) for r in _db().execute(q, args).fetchall()]


def counts() -> dict[str, int]:
    with _lock:
        rows = _db().execute("SELECT status, COUNT(*) n FROM events GROUP BY status").fetchall()
    return {r["status"]: r["n"] for r in rows}


# ---------------------------------------------------------------- processing


def backoff(attempt: int, base: float = 5.0, cap: float = 900.0, rng: random.Random | None = None) -> float:
    """Exponential backoff with jitter: somewhere in [half, all] of base*2^(attempt-1), capped."""
    top = min(cap, base * 2 ** max(0, attempt - 1))
    return (rng or random).uniform(top / 2, top)


def claim(limit: int = 50, now: float | None = None) -> list[Event]:
    """Take events that are ready (new, or failed and due again) and mark them processing. Expired ones are
    marked expired instead and never returned."""
    now = time.time() if now is None else now
    with _lock:
        db = _db()
        db.execute("BEGIN IMMEDIATE")
        try:
            db.execute(
                "UPDATE events SET status=? WHERE status IN (?,?) AND expires<=?", (EXPIRED, NEW, FAILED, now)
            )
            rows = db.execute(
                "SELECT * FROM events WHERE (status=? OR (status=? AND next_try<=?)) ORDER BY priority DESC, ts ASC LIMIT ?",
                (NEW, FAILED, now, max(1, int(limit))),
            ).fetchall()
            ids = [r["id"] for r in rows]
            if ids:
                db.execute(
                    f"UPDATE events SET status=? WHERE id IN ({','.join('?' * len(ids))})", (PROCESSING, *ids)
                )
            db.execute("COMMIT")
        except Exception:
            db.execute("ROLLBACK")
            raise
    out = [_row(r) for r in rows]
    for ev in out:
        ev.status = PROCESSING
    return out


def finish(event_id: str, status: str = DONE, meta: dict | None = None) -> None:
    with _lock:
        if meta:
            old = _db().execute("SELECT meta FROM events WHERE id=?", (event_id,)).fetchone()
            merged = {**json.loads((old["meta"] if old else None) or "{}"), **meta}
            _db().execute("UPDATE events SET status=?, error='', meta=? WHERE id=?",
                          (status, json.dumps(merged, default=str), event_id))
        else:
            _db().execute("UPDATE events SET status=?, error='' WHERE id=?", (status, event_id))


def fail(event_id: str, error: str, now: float | None = None, rng: random.Random | None = None) -> str:
    """A handler failed. Retry later (backoff with jitter) or give up after MAX_ATTEMPTS. Returns the new status."""
    now = time.time() if now is None else now
    with _lock:
        r = _db().execute("SELECT attempts FROM events WHERE id=?", (event_id,)).fetchone()
        if not r:
            return ""
        attempts = r["attempts"] + 1
        status = DEAD if attempts >= MAX_ATTEMPTS else FAILED
        nxt = now + backoff(attempts, rng=rng) if status == FAILED else 0.0
        _db().execute(
            "UPDATE events SET status=?, attempts=?, next_try=?, error=? WHERE id=?",
            (status, attempts, nxt, str(error)[:500], event_id),
        )
    return status


def dismiss(event_id: str) -> bool:
    with _lock:
        return _db().execute("UPDATE events SET status=? WHERE id=?", (DISMISSED, event_id)).rowcount == 1


def recover() -> int:
    """After a restart: events that were mid-processing go back to the queue."""
    with _lock:
        return _db().execute("UPDATE events SET status=? WHERE status=?", (NEW, PROCESSING)).rowcount


def prune(now: float | None = None, retention: float = RETENTION) -> int:
    now = time.time() if now is None else now
    with _lock:
        db = _db()
        db.execute("UPDATE events SET status=? WHERE status IN (?,?) AND expires<=?", (EXPIRED, NEW, FAILED, now))
        return db.execute("DELETE FROM events WHERE received<?", (now - retention,)).rowcount


# ---------------------------------------------------------------- monitor state per source


def source_state(key: str) -> dict:
    with _lock:
        r = _db().execute("SELECT * FROM sources WHERE key=?", (key,)).fetchone()
    if not r:
        return {"key": key, "cursor": {}, "next_run": 0.0, "failures": 0, "last_ok": None, "last_error": "",
                "interval": None, "paused": "", "polls": 0}
    d = dict(r)
    d["cursor"] = json.loads(d.get("cursor") or "{}")
    d["last_error"] = d.get("last_error") or ""
    d["paused"] = d.get("paused") or ""
    return d


def save_source_state(key: str, **values: Any) -> None:
    st = source_state(key)
    st.update(values)
    with _lock:
        _db().execute(
            "INSERT OR REPLACE INTO sources(key,cursor,next_run,failures,last_ok,last_error,interval,paused,polls) "
            "VALUES(?,?,?,?,?,?,?,?,?)",
            (key, json.dumps(st["cursor"] or {}), st["next_run"], st["failures"], st["last_ok"],
             str(st["last_error"] or "")[:500], st["interval"], st["paused"] or "", st["polls"]),
        )


def all_source_states() -> list[dict]:
    with _lock:
        keys = [r["key"] for r in _db().execute("SELECT key FROM sources ORDER BY key").fetchall()]
    out = []
    for k in keys:
        st = source_state(k)
        st.pop("cursor", None)  # cursors can be long and aren't for display
        out.append(st)
    return out


def forget_source(cid: str) -> None:
    """A connection was disconnected: drop its cursors (its event history stays until retention ends)."""
    with _lock:
        _db().execute("DELETE FROM sources WHERE key=? OR key LIKE ?", (cid, f"{cid}:%"))


# ---------------------------------------------------------------- one monitor at a time


def acquire_lease(name: str, owner: str, ttl: float = 90.0, now: float | None = None) -> bool:
    """True if `owner` holds the lease now. Another owner's lease is respected until it lapses (crash safety)."""
    now = time.time() if now is None else now
    with _lock:
        db = _db()
        db.execute("BEGIN IMMEDIATE")
        try:
            r = db.execute("SELECT owner, until FROM lease WHERE name=?", (name,)).fetchone()
            if r and r["owner"] != owner and r["until"] > now:
                db.execute("COMMIT")
                return False
            db.execute("INSERT OR REPLACE INTO lease(name, owner, until) VALUES(?,?,?)", (name, owner, now + ttl))
            db.execute("COMMIT")
            return True
        except Exception:
            db.execute("ROLLBACK")
            raise


def release_lease(name: str, owner: str) -> None:
    with _lock:
        _db().execute("DELETE FROM lease WHERE name=? AND owner=?", (name, owner))


def lease_owner() -> str:
    return f"{os.getpid()}:{uuid.uuid4().hex[:8]}"


# ---------------------------------------------------------------- webhook signatures


def verify_hmac(secret: str, body: bytes, signature: str, prefix: str = "sha256=", algo: str = "sha256") -> bool:
    """GitHub-style: header = prefix + hex(HMAC(secret, raw body)). Constant-time compare; empty secret = refuse."""
    if not secret or not signature or not signature.startswith(prefix):
        return False
    want = hmac.new(secret.encode(), body, getattr(hashlib, algo)).hexdigest()
    return hmac.compare_digest(want, signature[len(prefix):].strip().lower())


def verify_slack(secret: str, body: bytes, timestamp: str, signature: str, now: float | None = None,
                 window: float = 300.0) -> bool:
    """Slack v0 signing: HMAC-SHA256 of "v0:<timestamp>:<body>", and the timestamp must be fresh (no replays)."""
    now = time.time() if now is None else now
    try:
        if abs(now - float(timestamp)) > window:
            return False
    except (TypeError, ValueError):
        return False
    base = b"v0:" + str(timestamp).encode() + b":" + body
    return verify_hmac(secret, base, signature, prefix="v0=")
