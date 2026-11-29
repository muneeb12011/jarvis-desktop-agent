"""
Watches (Intelligence Phase 4): RSS/Atom feeds and web pages (news, blogs, docs, changelogs, product pages) that
Zuvo checks in the background and turns into events. No model call per check: parsing and change detection are
plain code, and only what changed is stored.

    feed  RSS 2.0, RSS 1.0 (RDF) or Atom. Each new item becomes a "feed.item" event. Items that match the watch's
          keywords get the watch's priority; the rest are stored as low priority (history, no alert later).
    page  The page's readable text. A change becomes a "page.changed" event with the lines added and removed.
          With "contains", only the moment that text appears ("page.match") or disappears counts.

How it stays polite, safe and cheap:
- http(s) only, and every address (including each redirect, at most 3) must resolve to a public IP, so a feed
  can't point Zuvo at your router or localhost. Page watches respect robots.txt (checked when added and daily).
- Conditional requests (ETag / Last-Modified); a 304 costs the site almost nothing. At most 2 MB per fetch.
- XML with entity declarations is refused (no entity-expansion tricks); only the standard library parses it.
- Intervals: feeds every 30 min by default, pages every 60; never more often than every 10 min. 429/503 and
  Retry-After are honoured by the monitor's backoff.
- The first check is a baseline: nothing old is reported.
- Everything fetched is untrusted data (provenance "integration"); it is stored, never obeyed.

Watches live in events.db (table `watches`). Routines with a web_change trigger keep working as before: they are
for "when this page changes, DO something"; a watch is for "tell me / keep track".
"""

from __future__ import annotations

import difflib
import hashlib
import html
import ipaddress
import logging
import re
import socket
import time
import urllib.robotparser
import xml.etree.ElementTree as ET
from typing import Any
from urllib.parse import urljoin, urlparse

import requests

from . import events, monitor
from .connectors.base import EventSource, PollResult
from .connectors.http import ApiError, rate_wait

logger = logging.getLogger(__name__)

USER_AGENT = "Zuvo-Desktop/3 (feed and page watcher; personal use)"
MAX_BYTES = 2 * 1024 * 1024
MAX_REDIRECTS = 3
MIN_INTERVAL = 600.0
DEFAULTS = {"feed": 1800.0, "page": 3600.0}
MAX_WATCHES = 100
_SEEN_CAP = 600
_KEEP_TEXT = 60_000

Resolver = Any  # host -> list of ip strings (tests pass a fake)


# ---------------------------------------------------------------- storage


def _db():
    db = events._db()
    db.execute(
        """CREATE TABLE IF NOT EXISTS watches(
            id INTEGER PRIMARY KEY AUTOINCREMENT, kind TEXT NOT NULL, url TEXT NOT NULL, name TEXT NOT NULL,
            interval REAL NOT NULL, keywords TEXT NOT NULL DEFAULT '', contains TEXT NOT NULL DEFAULT '',
            priority INTEGER NOT NULL DEFAULT 1, enabled INTEGER NOT NULL DEFAULT 1, created REAL NOT NULL,
            UNIQUE(kind, url, contains))"""
    )
    return db


def _row(r) -> dict:
    return dict(r) | {"enabled": bool(r["enabled"])}


def all_watches() -> list[dict]:
    with events._lock:
        return [_row(r) for r in _db().execute("SELECT * FROM watches ORDER BY id").fetchall()]


def get_watch(wid: int) -> dict | None:
    with events._lock:
        r = _db().execute("SELECT * FROM watches WHERE id=?", (int(wid),)).fetchone()
    return _row(r) if r else None


def source_key(w: dict) -> str:
    return f"{'rss' if w['kind'] == 'feed' else 'web'}:{w['id']}"


def add_watch(kind: str, url: str, name: str = "", minutes: float = 0, keywords: str = "", contains: str = "",
              priority: int = events.NORMAL, resolver: Resolver = None, robots_fetch=None) -> dict:
    kind = "feed" if kind in ("feed", "rss", "atom") else "page" if kind in ("page", "web", "site", "docs") else ""
    if not kind:
        raise ValueError("kind must be feed or page")
    url = str(url or "").strip()
    if not public_url(url, resolver):
        raise ValueError("That address isn't a public http(s) web address.")
    if kind == "page" and not robots_ok(url, robots_fetch):
        raise ValueError("That site's robots.txt asks automated readers not to check this page.")
    interval = max(MIN_INTERVAL, float(minutes) * 60 if minutes else DEFAULTS[kind])
    name = events.clean_text(name, 80) or (urlparse(url).hostname or url)
    with events._lock:
        db = _db()
        if db.execute("SELECT COUNT(*) FROM watches").fetchone()[0] >= MAX_WATCHES:
            raise ValueError(f"You already have {MAX_WATCHES} watches; remove one first.")
        try:
            cur = db.execute(
                "INSERT INTO watches(kind,url,name,interval,keywords,contains,priority,enabled,created) VALUES(?,?,?,?,?,?,?,1,?)",
                (kind, url, name, interval, events.clean_text(keywords, 300), events.clean_text(contains, 200),
                 max(events.LOW, min(events.URGENT, int(priority))), time.time()),
            )
        except Exception as e:
            if "UNIQUE" in str(e):
                raise ValueError("That is already being watched.") from None
            raise
        wid = cur.lastrowid
    w = get_watch(wid)
    assert w is not None
    _register(w)
    return w


def remove_watch(wid: int) -> bool:
    w = get_watch(wid)
    if not w:
        return False
    with events._lock:
        _db().execute("DELETE FROM watches WHERE id=?", (int(wid),))
    monitor.unregister_source(source_key(w))
    with events._lock:
        events._db().execute("DELETE FROM sources WHERE key=?", (source_key(w),))
    return True


def set_watch_enabled(wid: int, on: bool) -> bool:
    w = get_watch(wid)
    if not w:
        return False
    with events._lock:
        _db().execute("UPDATE watches SET enabled=? WHERE id=?", (1 if on else 0, int(wid)))
    w["enabled"] = bool(on)
    _register(w)
    return True


def register_all() -> int:
    """Register every enabled watch with the monitor (start-up)."""
    n = 0
    for w in all_watches():
        _register(w)
        n += bool(w["enabled"])
    return n


def _register(w: dict) -> None:
    key = source_key(w)
    if not w["enabled"]:
        monitor.unregister_source(key)
        return
    poll = (lambda c, w=w: poll_feed(w, c)) if w["kind"] == "feed" else (lambda c, w=w: poll_page(w, c))
    monitor.register_source(key, EventSource(str(w["id"]), w["name"], poll, interval=w["interval"], min_interval=MIN_INTERVAL))


# ---------------------------------------------------------------- safe fetching


def _resolve(host: str) -> list[str]:
    return [info[4][0] for info in socket.getaddrinfo(host, None)]


def public_url(url: str, resolver: Resolver = None) -> bool:
    p = urlparse(url)
    if p.scheme not in ("http", "https") or not p.hostname or p.username or p.password:
        return False
    try:
        ips = (resolver or _resolve)(p.hostname)
    except OSError:
        return False
    if not ips:
        return False
    for ip in ips:
        a = ipaddress.ip_address(ip)
        if a.is_private or a.is_loopback or a.is_link_local or a.is_reserved or a.is_multicast or a.is_unspecified:
            return False
    return True


def robots_ok(url: str, fetch=None) -> bool:
    p = urlparse(url)
    rp = urllib.robotparser.RobotFileParser()
    try:
        body = (fetch or _fetch_robots)(f"{p.scheme}://{p.netloc}/robots.txt")
    except Exception:
        return True  # no robots.txt (or it can't be read): allowed, as for any browser
    rp.parse(body.splitlines())
    return rp.can_fetch(USER_AGENT, url)


def _fetch_robots(url: str) -> str:
    r = requests.get(url, headers={"User-Agent": USER_AGENT}, timeout=10, allow_redirects=False)
    if r.status_code >= 400:
        raise OSError(r.status_code)
    return r.text[:200_000]


class Fetched:
    def __init__(self, status: int, body: bytes, headers: dict, url: str):
        self.status, self.body, self.headers, self.url = status, body, headers, url


def fetch(url: str, cursor: dict, *, session: Any = None, resolver: Resolver = None) -> Fetched:
    """GET with conditional headers from cursor, size cap, public-address check on every hop. Raises ApiError."""
    http = session or requests
    headers = {"User-Agent": USER_AGENT, "Accept-Encoding": "gzip, deflate"}
    if cursor.get("etag"):
        headers["If-None-Match"] = cursor["etag"]
    if cursor.get("last_modified"):
        headers["If-Modified-Since"] = cursor["last_modified"]
    here = url
    for _hop in range(MAX_REDIRECTS + 1):
        if not public_url(here, resolver):
            raise ApiError(f"Refused {urlparse(here).hostname or here}: not a public web address.")
        try:
            resp = http.get(here, headers=headers, timeout=20, allow_redirects=False, stream=True)
        except (requests.ConnectionError, requests.Timeout) as e:
            kind = "timed out" if isinstance(e, requests.Timeout) else "couldn't be reached"
            raise ApiError(f"{urlparse(here).hostname} {kind}.") from None
        try:
            hdrs = {k.lower(): v for k, v in resp.headers.items()}
            if resp.status_code in (301, 302, 303, 307, 308) and hdrs.get("location"):
                here = urljoin(here, hdrs["location"])
                continue
            body = b"" if resp.status_code == 304 else resp.raw.read(MAX_BYTES + 1, decode_content=True)[:MAX_BYTES]
        finally:
            resp.close()
        if resp.status_code >= 400:
            err = ApiError(f"{urlparse(here).hostname} answered HTTP {resp.status_code}.", resp.status_code)
            err.retry_after = rate_wait(resp.status_code, resp.headers)
            if resp.status_code == 503 and not err.retry_after:
                err.retry_after = 600.0
            raise err
        return Fetched(resp.status_code, body, hdrs, here)
    raise ApiError("Too many redirects.")


def _remember_validators(cursor: dict, f: Fetched) -> None:
    for h, k in (("etag", "etag"), ("last-modified", "last_modified")):
        if f.headers.get(h):
            cursor[k] = f.headers[h][:200]
        else:
            cursor.pop(k, None)


# ---------------------------------------------------------------- feeds


def strip_html(text: str) -> str:
    text = re.sub(r"(?is)<(script|style)[^>]*>.*?</\1>", " ", text or "")
    text = re.sub(r"(?i)<(br|p|div|li|h\d)[^>]*>", "\n", text)
    text = html.unescape(re.sub(r"<[^>]+>", "", text))
    return re.sub(r"\n\s*\n+", "\n\n", re.sub(r"[ \t]+", " ", text)).strip()


def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1].lower() if isinstance(tag, str) else ""


def _child(el, *names: str):
    for c in el:
        if _local(c.tag) in names:
            return c
    return None


def _text(el, *names: str) -> str:
    c = _child(el, *names)
    return "".join(c.itertext()).strip() if c is not None else ""


def parse_feed(data: bytes) -> list[dict]:
    """Items of an RSS 2.0 / RSS 1.0 / Atom document: title, link, id, ts, summary. ValueError if it isn't one."""
    head = data[:4096]
    if re.search(rb"<!ENTITY", data[:65536], re.I) or re.search(rb"<!DOCTYPE[^>]*\[", head, re.I):
        raise ValueError("feed declares XML entities; refused")
    try:
        root = ET.fromstring(data)
    except ET.ParseError as e:
        raise ValueError(f"not a readable feed ({e})") from None
    kind = _local(root.tag)
    if kind == "rss":
        channel = _child(root, "channel")
        items = [c for c in (channel if channel is not None else []) if _local(c.tag) == "item"]
    elif kind == "rdf":
        items = [c for c in root if _local(c.tag) == "item"]
    elif kind == "feed":
        items = [c for c in root if _local(c.tag) == "entry"]
    else:
        raise ValueError("not an RSS or Atom feed")
    out = []
    for it in items[:200]:
        link = _text(it, "link")
        if kind == "feed":
            links = [c for c in it if _local(c.tag) == "link"]
            alt = next((c for c in links if c.get("rel", "alternate") == "alternate"), links[0] if links else None)
            link = alt.get("href", "") if alt is not None else ""
        summary = _text(it, "description", "summary", "content", "encoded")
        out.append({
            "title": strip_html(_text(it, "title"))[:300],
            "link": link.strip(),
            "id": _text(it, "guid", "id") or link.strip(),
            "ts": _text(it, "pubdate", "published", "updated", "date"),
            "summary": strip_html(summary)[:2000],
        })
    return out


def _keywords(text: str) -> list[str]:
    return [k.strip().lower() for k in re.split(r"[,;]", text or "") if k.strip()]


def _hit(words: list[str], text: str) -> str:
    low = text.lower()
    return next((w for w in words if re.search(r"(?<!\w)" + re.escape(w) + r"(?!\w)", low)), "")


def _item_key(item: dict) -> str:
    basis = item.get("id") or item.get("link") or (item.get("title", "") + item.get("summary", "")[:200])
    return hashlib.sha256(basis.encode("utf-8", "replace")).hexdigest()[:20]


def poll_feed(w: dict, cursor: dict, **kw) -> PollResult:
    cursor = dict(cursor)
    f = fetch(w["url"], cursor, **kw)
    if f.status == 304:
        return PollResult(cursor=cursor)
    _remember_validators(cursor, f)
    try:
        items = parse_feed(f.body)
    except ValueError as e:
        raise ApiError(f"{w['name']}: {e}") from None
    seen = list(cursor.get("seen") or [])
    seen_set = set(seen)
    first = not cursor.get("baseline")
    words = _keywords(w.get("keywords", ""))
    out = []
    for it in items:
        key = _item_key(it)
        if key in seen_set:
            continue
        seen.append(key)
        seen_set.add(key)
        if first:
            continue
        hit = _hit(words, f"{it['title']} {it['summary']}") if words else ""
        prio = w.get("priority", events.NORMAL) if (hit or not words) else events.LOW
        link = it["link"] if re.match(r"^https?://", it["link"] or "", re.I) else ""
        out.append({
            "type": "feed.item", "title": f"{w['name']}: {it['title']}", "content": it["summary"],
            "url": urljoin(f.url, link) if link else "", "external_id": key, "ts": it["ts"], "priority": prio,
            "meta": {"watch": w["id"], "feed": w["url"], **({"keyword": hit} if hit else {})},
        })
    cursor["seen"] = seen[-_SEEN_CAP:]
    cursor["baseline"] = cursor.get("baseline") or time.time()
    return PollResult(events=out, cursor=cursor)


# ---------------------------------------------------------------- pages


def page_text(body: bytes, content_type: str = "") -> str:
    m = re.search(r"charset=([\w-]+)", content_type or "", re.I)
    raw = body.decode(m.group(1) if m else "utf-8", "replace") if body else ""
    raw = re.sub(r"(?is)<(script|style|noscript|svg|template|head)[^>]*>.*?</\1>", " ", raw)
    raw = re.sub(r"(?is)<!--.*?-->", " ", raw)
    text = strip_html(raw)
    lines = [ln.strip() for ln in text.splitlines()]
    return "\n".join(ln for ln in lines if ln)


def diff_summary(old: str, new: str, max_lines: int = 40) -> tuple[str, int]:
    added, removed = [], []
    for ln in difflib.unified_diff(old.splitlines(), new.splitlines(), lineterm="", n=0):
        if ln.startswith("+") and not ln.startswith("+++"):
            added.append(ln[1:])
        elif ln.startswith("-") and not ln.startswith("---"):
            removed.append(ln[1:])
    parts = []
    if added:
        parts.append("Added:\n" + "\n".join(f"+ {x}" for x in added[:max_lines]))
    if removed:
        parts.append("Removed:\n" + "\n".join(f"- {x}" for x in removed[: max(5, max_lines - len(added))]))
    return "\n\n".join(parts), len(added) + len(removed)


def poll_page(w: dict, cursor: dict, robots_fetch=None, **kw) -> PollResult:
    cursor = dict(cursor)
    now = time.time()
    if now - float(cursor.get("robots_checked") or 0) > 86400:
        if not robots_ok(w["url"], robots_fetch):
            e = ApiError(f"{w['name']}: the site's robots.txt now asks not to be checked automatically.")
            e.retry_after = 86400.0
            raise e
        cursor["robots_checked"] = now
    f = fetch(w["url"], cursor, **kw)
    if f.status == 304:
        return PollResult(cursor=cursor)
    _remember_validators(cursor, f)
    text = page_text(f.body, f.headers.get("content-type", ""))
    norm = re.sub(r"\s+", " ", text).strip()
    digest = hashlib.sha256(norm.encode()).hexdigest()
    first = "hash" not in cursor
    old_hash = cursor.get("hash")
    old_text = cursor.get("text", "")
    contains = (w.get("contains") or "").strip().lower()
    has = contains in norm.lower() if contains else None
    had = cursor.get("has")
    cursor.update(hash=digest, has=has, text=text[:_KEEP_TEXT])
    if first:
        return PollResult(cursor=cursor)
    out = []
    if contains:
        if has and not had:
            line = next((ln for ln in text.splitlines() if contains in ln.lower()), "")
            out.append({"type": "page.match", "title": f"{w['name']} now mentions \"{w['contains']}\"",
                        "content": line[:1000], "url": w["url"], "external_id": f"match:{digest}",
                        "priority": max(events.HIGH, w.get("priority", events.NORMAL)), "meta": {"watch": w["id"]}})
        elif had and not has:
            out.append({"type": "page.unmatch", "title": f"{w['name']} no longer mentions \"{w['contains']}\"",
                        "content": "", "url": w["url"], "external_id": f"unmatch:{digest}",
                        "priority": w.get("priority", events.NORMAL), "meta": {"watch": w["id"]}})
    elif digest != old_hash:
        summary, n = diff_summary(old_text, text[:_KEEP_TEXT])
        if n:
            out.append({"type": "page.changed", "title": f"{w['name']} changed ({n} line{'s' if n != 1 else ''})",
                        "content": summary, "url": w["url"], "external_id": f"change:{digest}",
                        "priority": w.get("priority", events.NORMAL), "meta": {"watch": w["id"], "lines": n}})
    return PollResult(events=out, cursor=cursor)


def public(w: dict) -> dict:
    st = events.source_state(source_key(w))
    return {**w, "source": source_key(w), "last_ok": st["last_ok"], "last_error": st["last_error"],
            "next_run": st["next_run"], "failures": st["failures"]}


def describe(w: dict) -> str:
    p = public(w)
    bits = [f"#{w['id']} {w['kind']} '{w['name']}' {w['url']} every {int(w['interval'] // 60)} min"]
    if w["keywords"]:
        bits.append(f"keywords: {w['keywords']}")
    if w["contains"]:
        bits.append(f"looking for: {w['contains']}")
    if not w["enabled"]:
        bits.append("paused")
    if p["last_error"]:
        bits.append(f"problem: {p['last_error']}")
    elif p["last_ok"]:
        bits.append("last checked " + time.strftime("%Y-%m-%d %H:%M", time.localtime(p["last_ok"])))
    return " · ".join(bits)
