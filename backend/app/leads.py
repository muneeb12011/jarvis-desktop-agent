"""
Lead finding from public sources.

The idea: people and companies who are asking for help right now (a job board post, a "who is hiring" comment)
are warmer than a cold list. This module finds those posts, scores them against what the user sells, remembers
them in SQLite, and writes outreach DRAFTS. It never sends anything.

Rules it keeps (and tests check):
  - Only sources that allow it: Hacker News "Who is hiring" through the Algolia API, Remotive's public API,
    RemoteOK's public feed. No scraping of sites behind a login (LinkedIn, Upwork).
  - Every lead keeps its source name and link, as those sources require.
  - The same source+query is not fetched again within 6 hours (Remotive asks for a few calls a day at most).
  - Page fetches (enrichment) respect robots.txt and refuse private or local addresses.
  - Emails are only kept when they are written in the public post or page. Nothing is guessed.
  - Drafts always end with a plain opt-out line. Bulk sending does not exist here.
"""

from __future__ import annotations

import csv
import html
import ipaddress
import re
import socket
import sqlite3
import time
import urllib.robotparser
from collections.abc import Callable
from contextlib import closing
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import quote_plus, urljoin, urlparse

import requests

from . import config

DB_PATH: Path = config.DATA_DIR / "leads.db"
USER_AGENT = "JarvisLeads/1.0 (personal assistant; contact: the person who runs it)"
CACHE_SECONDS = 6 * 3600
STATUSES = ("new", "interesting", "drafted", "approved", "contacted", "won", "skip")

HttpGet = Callable[[str], Any]  # url -> parsed JSON or text


def default_get(url: str, *, text: bool = False) -> Any:
    resp = requests.get(url, headers={"User-Agent": USER_AGENT}, timeout=20)
    resp.raise_for_status()
    return resp.text if text else resp.json()


# ------------------------------------------------------------------ storage


def _conn() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH, timeout=10)
    conn.row_factory = sqlite3.Row
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS profile (key TEXT PRIMARY KEY, value TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS leads (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            fingerprint TEXT UNIQUE NOT NULL,
            source TEXT NOT NULL, title TEXT, company TEXT, url TEXT, location TEXT,
            posted TEXT, summary TEXT, email TEXT, score INTEGER DEFAULT 0, why TEXT,
            status TEXT DEFAULT 'new', draft TEXT, created REAL, notes TEXT
        );
        CREATE TABLE IF NOT EXISTS fetches (key TEXT PRIMARY KEY, at REAL NOT NULL);
        """
    )
    return conn


@dataclass
class Profile:
    offer: str = ""  # what they sell, in their words
    keywords: list[str] = field(default_factory=list)  # words that signal a good fit
    avoid: list[str] = field(default_factory=list)  # words that signal a bad fit
    audience: str = ""  # who they sell to
    countries: list[str] = field(default_factory=list)  # empty = anywhere (remote)

    @property
    def ready(self) -> bool:
        return bool(self.offer and self.keywords)


def _split(value: str | list[str] | None) -> list[str]:
    if isinstance(value, list):
        return [v.strip() for v in value if v and v.strip()]
    return [v.strip() for v in re.split(r"[,\n;]", value or "") if v.strip()]


def save_profile(
    offer: str,
    keywords: str | list[str],
    avoid: str | list[str] = "",
    audience: str = "",
    countries: str | list[str] = "",
) -> Profile:
    values = {
        "offer": offer.strip(),
        "keywords": ",".join(_split(keywords)),
        "avoid": ",".join(_split(avoid)),
        "audience": audience.strip(),
        "countries": ",".join(_split(countries)),
    }
    with closing(_conn()) as c, c:
        for k, v in values.items():
            c.execute(
                "INSERT INTO profile(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (k, v)
            )
    return load_profile()


def load_profile() -> Profile:
    with closing(_conn()) as c:
        rows = {r["key"]: r["value"] for r in c.execute("SELECT key,value FROM profile")}
    return Profile(
        offer=rows.get("offer", ""),
        keywords=_split(rows.get("keywords", "")),
        avoid=_split(rows.get("avoid", "")),
        audience=rows.get("audience", ""),
        countries=_split(rows.get("countries", "")),
    )


PREF_KEYS = ("goal", "work_mode", "location")


def save_prefs(**values: str) -> dict:
    """Extra lead preferences (goal clients/jobs/both, work_mode, location), kept beside the profile. Empty = unchanged."""
    with closing(_conn()) as c, c:
        for k, v in values.items():
            if k in PREF_KEYS and v is not None and str(v).strip():
                c.execute(
                    "INSERT INTO profile(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                    (k, str(v).strip()[:120]),
                )
    return load_prefs()


def load_prefs() -> dict:
    with closing(_conn()) as c:
        return {r["key"]: r["value"] for r in c.execute("SELECT key,value FROM profile") if r["key"] in PREF_KEYS}


# ------------------------------------------------------------------ text helpers

_TAG = re.compile(r"<[^>]+>")
_EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
_PLACEHOLDER_EMAIL = re.compile(r"@(example|domain|email|yourcompany)\.", re.I)


def clean_html(raw: str) -> str:
    text = re.sub(r"<(?:p|br|li|div)[^>]*>", "\n", raw or "", flags=re.I)
    text = html.unescape(_TAG.sub(" ", text))
    return re.sub(r"[ \t]+", " ", re.sub(r"\n\s*\n+", "\n", text)).strip()


def find_email(text: str) -> str:
    for m in _EMAIL.findall(text or ""):
        if not _PLACEHOLDER_EMAIL.search(m):
            return m.lower()
    return ""


def _days_old(posted: str) -> float | None:
    m = re.match(r"(\d{4})-(\d{2})-(\d{2})", posted or "")
    if not m:
        return None
    try:
        t = time.mktime((int(m[1]), int(m[2]), int(m[3]), 12, 0, 0, 0, 0, -1))
    except (ValueError, OverflowError):
        return None
    return max(0.0, (time.time() - t) / 86400)


# ------------------------------------------------------------------ scoring


def score(profile: Profile, title: str, text: str, location: str, posted: str) -> tuple[int, str]:
    """0-100, and a one-line reason a person can check."""
    t_low, body = (title or "").lower(), (text or "").lower()
    points, why = 0, []
    hits_title = [k for k in profile.keywords if k.lower() in t_low]
    hits_body = [k for k in profile.keywords if k.lower() in body and k not in hits_title]
    points += 18 * len(hits_title) + 8 * len(hits_body)
    if hits_title or hits_body:
        why.append("mentions " + ", ".join((hits_title + hits_body)[:4]))
    if re.search(
        r"\b(contract|freelance|part[- ]time|project[- ]based|consultant|short[- ]term)\b", t_low + " " + body
    ):
        points += 12
        why.append("contract-friendly")
    bad = [a for a in profile.avoid if a.lower() in t_low + " " + body]
    if bad:
        points -= 25 * len(bad)
        why.append("avoid: " + ", ".join(bad[:3]))
    loc = (location or "").lower()
    if profile.countries:
        if any(c.lower() in loc for c in profile.countries):
            points += 10
            why.append("in your countries")
        elif "worldwide" in loc or "anywhere" in loc or "remote" in loc or not loc:
            points += 4
        else:
            points -= 12
            why.append("location may not fit")
    age = _days_old(posted)
    if age is not None:
        if age <= 3:
            points += 10
            why.append("posted this week")
        elif age <= 14:
            points += 5
        elif age > 60:
            points -= 10
    return max(0, min(100, points)), "; ".join(why) or "weak match"


# ------------------------------------------------------------------ sources


def _hn_comments(get: HttpGet, keyword: str) -> list[dict]:
    stories = get("https://hn.algolia.com/api/v1/search_by_date?tags=story,author_whoishiring&hitsPerPage=6")
    story = next((s for s in stories.get("hits", []) if "who is hiring" in (s.get("title") or "").lower()), None)
    if not story:
        return []
    sid = story["objectID"]
    data = get(
        f"https://hn.algolia.com/api/v1/search?tags=comment,story_{sid}&query={quote_plus(keyword)}&hitsPerPage=40"
    )
    out = []
    for h in data.get("hits", []):
        text = clean_html(h.get("comment_text") or "")
        if not text:
            continue
        head = text.split("\n", 1)[0]
        company = head.split("|", 1)[0].strip()[:80]
        out.append(
            {
                "source": "Hacker News: Who is hiring",
                "title": head[:160],
                "company": company,
                "url": f"https://news.ycombinator.com/item?id={h.get('objectID')}",
                "location": "",
                "posted": (h.get("created_at") or "")[:10],
                "text": text,
            }
        )
    return out


def _remotive(get: HttpGet, keyword: str) -> list[dict]:
    data = get(f"https://remotive.com/api/remote-jobs?search={quote_plus(keyword)}&limit=40")
    return [
        {
            "source": "Remotive",
            "title": j.get("title", ""),
            "company": j.get("company_name", ""),
            "url": j.get("url", ""),
            "location": j.get("candidate_required_location", ""),
            "posted": (j.get("publication_date") or "")[:10],
            "text": clean_html(j.get("description", "")),
        }
        for j in data.get("jobs", [])
    ]


def _remoteok(get: HttpGet, keyword: str) -> list[dict]:
    data = get("https://remoteok.com/api")
    kw = keyword.lower()
    out = []
    for j in data if isinstance(data, list) else []:
        if not isinstance(j, dict) or "position" not in j:
            continue  # the first element is a legal notice
        blob = " ".join([j.get("position", ""), " ".join(j.get("tags") or []), j.get("description", "")]).lower()
        if kw and kw not in blob:
            continue
        out.append(
            {
                "source": "RemoteOK",
                "title": j.get("position", ""),
                "company": j.get("company", ""),
                "url": j.get("url", ""),
                "location": j.get("location", "") or "Remote",
                "posted": (j.get("date") or "")[:10],
                "text": clean_html(j.get("description", "")),
            }
        )
    return out


SOURCES: dict[str, Callable[[HttpGet, str], list[dict]]] = {
    "hn": _hn_comments,
    "remotive": _remotive,
    "remoteok": _remoteok,
}


def _fingerprint(item: dict) -> str:
    url = (item.get("url") or "").split("#")[0].rstrip("/").lower()
    if url:
        return f"url:{url}"
    return f"co:{(item.get('company') or '').lower()}|{(item.get('title') or '').lower()[:80]}"


def find(
    queries: list[str] | None = None,
    sources: list[str] | None = None,
    get: HttpGet | None = None,
    limit: int = 15,
    force: bool = False,
    widen: bool = True,
) -> dict:
    """Fetch, score and store. Returns what happened and the best new leads.

    When the saved keywords find fewer than 3 new leads, it searches the next few saved keywords too (`widen`), and
    the result carries `suggest`: other searches to try. Scores also count remote/on-site/location against the
    saved preferences and what the user kept or skipped before (fit.board_adjust)."""
    from . import fit as fit_mod

    profile = load_profile()
    if not profile.ready:
        return {"ok": False, "need_profile": True, "leads": [], "notes": []}
    get = get or default_get
    asked = list(queries or [])
    queries = queries or profile.keywords[:3]
    want = fit_mod.load_want()
    learned = fit_mod.learn()
    names = [s for s in (sources or list(SOURCES)) if s in SOURCES]
    notes: list[str] = []
    added = 0
    fresh_ids: list[int] = []
    now = time.time()
    with closing(_conn()) as c:
        for name in names:
            for q in queries:
                key = f"{name}:{q.lower()}"
                row = c.execute("SELECT at FROM fetches WHERE key=?", (key,)).fetchone()
                if row and now - row["at"] < CACHE_SECONDS and not force:
                    notes.append(f"{name} '{q}': used saved results (fetched under 6 hours ago)")
                    continue
                try:
                    items = SOURCES[name](get, q)
                except Exception as e:
                    notes.append(f"{name} '{q}': couldn't fetch ({type(e).__name__})")
                    continue
                c.execute(
                    "INSERT INTO fetches(key,at) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET at=excluded.at", (key, now)
                )
                for it in items:
                    sc, why = score(profile, it["title"], it["text"], it["location"], it["posted"])
                    delta, more = fit_mod.board_adjust(want, learned, f"{it['title']} {it['text']}", it["location"])
                    if delta or more:
                        sc, why = max(0, min(100, sc + delta)), "; ".join(x for x in (why, more) if x)
                    if sc < 20:
                        continue
                    fp = _fingerprint(it)
                    try:
                        cur = c.execute(
                            "INSERT INTO leads(fingerprint,source,title,company,url,location,posted,summary,email,score,why,created)"
                            " VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                            (
                                fp,
                                it["source"],
                                it["title"][:200],
                                it["company"][:120],
                                it["url"],
                                it["location"][:120],
                                it["posted"],
                                it["text"][:1500],
                                find_email(it["text"]),
                                sc,
                                why,
                                now,
                            ),
                        )
                        added += 1
                        fresh_ids.append(cur.lastrowid)
                    except sqlite3.IntegrityError:
                        c.execute(
                            "UPDATE leads SET score=MAX(score,?), why=CASE WHEN score<? THEN ? ELSE why END WHERE fingerprint=?",
                            (sc, sc, why, fp),
                        )
        c.commit()
    if widen and not asked and added < 3 and len(profile.keywords) > 3:
        more_q = profile.keywords[3:6]
        extra = find(more_q, sources, get, limit, force, widen=False)
        if extra.get("ok"):
            added += extra["added"]
            notes.append(f"few new leads, so I also searched: {', '.join(more_q)}")
            notes += extra["notes"]
    best = list_leads(limit=limit, min_score=20, status="new")
    out = {"ok": True, "added": added, "leads": best, "notes": notes}
    if added < 3:
        out["suggest"] = fit_mod.suggest_queries(want, tried=list(queries))
    return out


# ------------------------------------------------------------------ reading and changing leads


def _row(r: sqlite3.Row, full: bool = False) -> dict:
    d = {
        k: r[k]
        for k in ("id", "title", "company", "source", "url", "location", "posted", "score", "why", "status", "email")
    }
    if full:
        d["summary"] = r["summary"]
        d["draft"] = r["draft"]
        d["notes"] = r["notes"]
    return d


def list_leads(
    limit: int = 20, min_score: int = 0, status: str | None = None, max_age_days: float | None = None, latest: bool = False
) -> list[dict]:
    """Best first, or newest first with `latest`. `max_age_days` drops posts older than that (undated ones stay)."""
    q, args = "SELECT * FROM leads WHERE score>=?", [min_score]
    if status:
        q += " AND status=?"
        args.append(status)
    q += " ORDER BY posted DESC, score DESC LIMIT ?" if latest else " ORDER BY score DESC, created DESC LIMIT ?"
    args.append(1000 if max_age_days is not None else max(1, min(200, limit)))
    with closing(_conn()) as c:
        rows = [_row(r) for r in c.execute(q, args)]
    if max_age_days is not None:
        rows = [r for r in rows if (_days_old(r["posted"]) or 0) <= max_age_days][: max(1, min(200, limit))]
    return rows


def get_lead(lead_id: int) -> dict | None:
    with closing(_conn()) as c:
        r = c.execute("SELECT * FROM leads WHERE id=?", (lead_id,)).fetchone()
    return _row(r, full=True) if r else None


def set_status(lead_id: int, status: str, note: str = "") -> bool:
    if status not in STATUSES:
        raise ValueError(f"status must be one of: {', '.join(STATUSES)}")
    with closing(_conn()) as c, c:
        cur = c.execute(
            "UPDATE leads SET status=?, notes=CASE WHEN ?='' THEN notes ELSE ? END WHERE id=?",
            (status, note, note, lead_id),
        )
        changed = cur.rowcount > 0
    if changed:
        try:  # a reply ("won") counts for the CV / portfolio that was sent to this lead (appkit learns from it)
            from . import appkit

            appkit.on_lead_status(lead_id, status)
        except Exception:
            __import__("logging").getLogger(__name__).debug("appkit outcome not recorded", exc_info=True)
    return changed


def add_manual(
    title: str, company: str, url: str, note: str = "", source: str = "added by you", email: str = ""
) -> int:
    """For leads the agent or the user found elsewhere (a web search, a referral)."""
    profile = load_profile()
    text = f"{title}\n{note}"
    sc, why = score(profile, title, text, "", "") if profile.ready else (50, "added by hand")
    with closing(_conn()) as c, c:
        item = {"url": url, "company": company, "title": title}
        try:
            cur = c.execute(
                "INSERT INTO leads(fingerprint,source,title,company,url,location,posted,summary,email,score,why,created)"
                " VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    _fingerprint(item),
                    source,
                    title[:200],
                    company[:120],
                    url,
                    "",
                    "",
                    note[:1500],
                    email or find_email(note),
                    max(sc, 40),
                    why,
                    time.time(),
                ),
            )
            return int(cur.lastrowid)
        except sqlite3.IntegrityError:
            row = c.execute("SELECT id FROM leads WHERE fingerprint=?", (_fingerprint(item),)).fetchone()
            return int(row["id"])


def export_csv(path: Path | None = None, min_score: int = 0) -> Path:
    from . import save_places

    path = path or (save_places.get("exports") / f"leads-{time.strftime('%Y%m%d-%H%M')}.csv")
    path.parent.mkdir(parents=True, exist_ok=True)
    with closing(_conn()) as c, open(path, "w", newline="", encoding="utf-8-sig") as f:
        w = csv.writer(f)
        w.writerow(
            [
                "id",
                "score",
                "status",
                "company",
                "title",
                "source",
                "link",
                "location",
                "posted",
                "email",
                "why",
                "notes",
            ]
        )
        for r in c.execute("SELECT * FROM leads WHERE score>=? ORDER BY score DESC", (min_score,)):
            w.writerow(
                [
                    r["id"],
                    r["score"],
                    r["status"],
                    r["company"],
                    r["title"],
                    r["source"],
                    r["url"],
                    r["location"],
                    r["posted"],
                    r["email"],
                    r["why"],
                    r["notes"] or "",
                ]
            )
    return path


# ------------------------------------------------------------------ drafts (never sent)

OPT_OUT = "If this isn't relevant, just say so and I won't write again."


def _best_sentence(profile: Profile, text: str) -> str:
    for s in re.split(r"(?<=[.!?])\s+|\n", text or ""):
        if any(k.lower() in s.lower() for k in profile.keywords) and 20 <= len(s) <= 220:
            return s.strip()
    return ""


def draft(lead_id: int) -> str | None:
    """A starting point built from what the post actually says. The assistant polishes it; the person approves it."""
    lead, profile = get_lead(lead_id), load_profile()
    if not lead:
        return None
    quote = _best_sentence(profile, lead["summary"] or "")
    name = lead["company"] or "your team"
    lines = [f"Hi {name},", ""]
    if quote:
        lines.append(f"I saw your post ({lead['source']}) and the line “{quote}” is exactly what I do.")
    else:
        lines.append(f"I saw your post “{lead['title']}” on {lead['source']}.")
    lines.append(f"I {profile.offer.strip().rstrip('.')}." if profile.offer else "I can help with this.")
    lines += ["", "If it helps, I can send a short plan for how I'd approach it, no obligation.", "", OPT_OUT]
    text = "\n".join(lines)
    with closing(_conn()) as c, c:
        c.execute(
            "UPDATE leads SET draft=?, status=CASE WHEN status IN ('new','interesting') THEN 'drafted' ELSE status END WHERE id=?",
            (text, lead_id),
        )
    return text


# ------------------------------------------------------------------ enrichment from public pages


def public_url(url: str) -> bool:
    """http(s) only, and the host must resolve to public addresses (a post could point at localhost or the LAN)."""
    p = urlparse(url)
    if p.scheme not in ("http", "https") or not p.hostname:
        return False
    try:
        infos = socket.getaddrinfo(p.hostname, p.port or (443 if p.scheme == "https" else 80))
    except OSError:
        return False
    for info in infos:
        ip = ipaddress.ip_address(info[4][0])
        if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved or ip.is_multicast:
            return False
    return True


def robots_allowed(url: str, fetch: Callable[[str], str] | None = None) -> bool:
    p = urlparse(url)
    robots = f"{p.scheme}://{p.netloc}/robots.txt"
    rp = urllib.robotparser.RobotFileParser()
    try:
        body = (fetch or (lambda u: default_get(u, text=True)))(robots)
    except Exception:
        return True  # no robots.txt: allowed
    rp.parse(body.splitlines())
    return rp.can_fetch(USER_AGENT, url)


def enrich(lead_id: int, fetch: Callable[[str], str] | None = None, check_public: bool = True) -> dict:
    """Look at the lead's own public page for a contact email or contact link. Politely, and only if allowed."""
    lead = get_lead(lead_id)
    if not lead or not lead["url"]:
        return {"ok": False, "reason": "no such lead or no link"}
    url = lead["url"]
    if check_public and not public_url(url):
        return {"ok": False, "reason": "that address isn't a public website"}
    if not robots_allowed(url, fetch):
        return {"ok": False, "reason": "the site's robots.txt asks automated tools not to read that page"}
    try:
        page = (fetch or (lambda u: default_get(u, text=True)))(url)
    except Exception as e:
        return {"ok": False, "reason": f"couldn't read it ({type(e).__name__})"}
    mailto = re.findall(r"mailto:([^\"'?>\s]+)", page)
    email = next((m for m in mailto if not _PLACEHOLDER_EMAIL.search(m)), "") or find_email(clean_html(page))
    contact = re.search(r"href=[\"']([^\"']*contact[^\"']*)[\"']", page, flags=re.I)
    contact_url = urljoin(url, contact.group(1)) if contact else ""
    if email and not lead["email"]:
        with closing(_conn()) as c, c:
            c.execute("UPDATE leads SET email=? WHERE id=?", (email.lower(), lead_id))
    return {"ok": True, "email": email.lower(), "contact_page": contact_url}
