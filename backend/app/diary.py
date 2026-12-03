"""
Zuvo's diary (DIARY.md): what happened on each day, kept for good, so "what did I do yesterday?", "what did you do
for me on 2 November?" or "when did I last pay K-Electric?" have an answer months later.

Most of what Zuvo records is only kept for 30 days (the activity timeline, the audit log of runs, the alert store).
Before that history is pruned, one small diary entry per day is written from it, in code (no AI, nothing leaves
the PC):

  - what you asked Zuvo, and what it did (finished / stopped / failed), from the run log and the task journal
  - the apps and windows you spent the day in (activity timeline: active time, top apps, top files/pages)
  - sales: invoices, quotations and receipts made that day, payments received
  - office work: bank statements reconciled, payroll runs, WhatsApp replies sent
  - alerts that reached you, reminders and notes you made

Entries live in memory.db (table diary, one row per day, a few KB each: years of them fit easily). Today's entry is
built live when asked. At start-up every missing day of the last 30 is filled in, and a background thread writes
yesterday's entry soon after midnight.
"""

from __future__ import annotations

import calendar
import datetime as dt
import json
import logging
import re
import sqlite3
import threading
import time
from collections import defaultdict
from pathlib import Path

from . import config

logger = logging.getLogger(__name__)
BACKFILL_DAYS = 30
_lock = threading.RLock()
_started = False

_SCHEMA = """CREATE TABLE IF NOT EXISTS diary (
    day TEXT PRIMARY KEY,
    text TEXT NOT NULL,
    facts TEXT NOT NULL,
    made REAL NOT NULL
)"""


# ------------------------------------------------------------------ storage

def _mem_path() -> Path:
    return Path(getattr(config, "MEMORY_DB_PATH", Path(config.DATA_DIR) / "memory.db"))


def _conn() -> sqlite3.Connection:
    p = _mem_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    c = sqlite3.connect(p, timeout=10)
    c.execute(_SCHEMA)
    return c


def _ro(path: Path) -> sqlite3.Connection | None:
    if not Path(path).is_file():
        return None
    try:
        return sqlite3.connect(f"file:{Path(path).as_posix()}?mode=ro", uri=True, timeout=5)
    except sqlite3.Error:
        return None


def stored(day: str) -> dict | None:
    c = _conn()
    try:
        r = c.execute("SELECT day, text, facts, made FROM diary WHERE day = ?", (day,)).fetchone()
    finally:
        c.close()
    if not r:
        return None
    return {"day": r[0], "text": r[1], "facts": json.loads(r[2] or "{}"), "made": r[3]}


def _store(day: str, text: str, facts: dict) -> None:
    c = _conn()
    try:
        c.execute("INSERT OR REPLACE INTO diary (day, text, facts, made) VALUES (?, ?, ?, ?)",
                  (day, text, json.dumps(facts, ensure_ascii=False, default=str), time.time()))
        c.commit()
    finally:
        c.close()


def clear() -> int:
    c = _conn()
    try:
        n = c.execute("DELETE FROM diary").rowcount
        c.commit()
        return n
    finally:
        c.close()


def days_kept() -> list[str]:
    c = _conn()
    try:
        return [r[0] for r in c.execute("SELECT day FROM diary ORDER BY day")]
    finally:
        c.close()


# ------------------------------------------------------------------ gathering one day (code only)

def _bounds(day: dt.date) -> tuple[float, float]:
    s = dt.datetime.combine(day, dt.time())
    return s.timestamp(), (s + dt.timedelta(days=1)).timestamp()


def _hm(ts: float) -> str:
    return dt.datetime.fromtimestamp(ts).strftime("%I:%M %p").lstrip("0")


def _dur(sec: float) -> str:
    m = int(sec // 60)
    h, m = divmod(m, 60)
    return f"{h}h {m:02d}m" if h else f"{m}m"


def _clean(s: str, n: int = 140) -> str:
    return re.sub(r"\s+", " ", str(s or "")).strip()[:n]


def _runs(a: float, b: float) -> list[dict]:
    c = _ro(getattr(config, "LOG_DB_PATH", Path(config.DATA_DIR) / "agent_log.db"))
    if c is None:
        return []
    try:
        rows = c.execute("SELECT id, goal, started_at, ended_at, status FROM runs WHERE started_at >= ? AND started_at < ? "
                         "ORDER BY started_at", (a, b)).fetchall()
        steps = dict(c.execute("SELECT run_id, count(*) FROM actions WHERE created_at >= ? AND created_at < ? "
                               "GROUP BY run_id", (a, b)).fetchall())
    except sqlite3.Error:
        return []
    finally:
        c.close()
    out = []
    for rid, goal, st, _en, status in rows:
        g = _clean(goal, 160)
        if not g:
            continue
        out.append({"at": _hm(st), "ts": st, "goal": g, "status": str(status or ""), "steps": int(steps.get(rid, 0))})
    return out


def _conversation(a: float, b: float) -> list[dict]:
    c = _ro(_mem_path())
    if c is None:
        return []
    try:
        rows = c.execute("SELECT role, content, created_at FROM conversation WHERE created_at >= ? AND created_at < ? "
                         "ORDER BY created_at", (a, b)).fetchall()
    except sqlite3.Error:
        return []
    finally:
        c.close()
    return [{"role": r, "text": _clean(t, 160), "ts": ts} for r, t, ts in rows if _clean(t)]


def _activity(a: float, b: float) -> dict:
    c = _ro(_mem_path())
    if c is None:
        return {}
    try:
        rows = c.execute("SELECT start, end, app, title FROM activity WHERE end > ? AND start < ? ORDER BY start",
                         (a, b)).fetchall()
    except sqlite3.Error:
        return {}
    finally:
        c.close()
    if not rows:
        return {}
    try:
        from .activity import friendly
    except Exception:  # activity needs Windows bits; the names are only cosmetic
        names = {"excel.exe": "Excel", "winword.exe": "Word", "chrome.exe": "Chrome", "code.exe": "VS Code",
                 "outlook.exe": "Outlook", "explorer.exe": "File Explorer", "whatsapp.exe": "WhatsApp"}

        def friendly(app: str) -> str:
            return names.get((app or "").lower()) or (app.rsplit(".", 1)[0] if app else "Unknown")
    per_app: dict[str, float] = defaultdict(float)
    per_title: dict[tuple[str, str], float] = defaultdict(float)
    for s, e, app, title in rows:
        d = max(0.0, min(e, b) - max(s, a))
        per_app[app] += d
        if title:
            per_title[(app, title)] += d
    total = sum(per_app.values())
    apps = []
    for app, d in sorted(per_app.items(), key=lambda x: -x[1])[:6]:
        if d < 120:
            continue
        tops = [_clean(t, 70) for (ap, t), dd in sorted(per_title.items(), key=lambda x: -x[1]) if ap == app and dd >= 60][:3]
        name = {"olk": "Outlook", "ms-teams": "Teams", "whatsapp.root": "WhatsApp"}.get(friendly(app).lower(), friendly(app))
        apps.append({"app": name, "time": _dur(d), "top": tops})
    return {"active": _dur(total), "first": _hm(max(rows[0][0], a)), "last": _hm(min(rows[-1][1], b)), "apps": apps}


def _sales(day: dt.date) -> dict:
    try:
        from .sales import book
    except Exception:
        return {}
    try:
        data = book._load()
    except Exception:
        return {}
    iso = day.isoformat()
    made, paid = [], []
    for d in (data.get("docs") or {}).values():
        if d.get("date") == iso:
            made.append(f"{d.get('kind', 'Doc')} {d.get('number', '')} to {d.get('customer', '')}: {d.get('total', '')}")
        for p in d.get("payments") or []:
            if p.get("date") == iso:
                paid.append(f"{d.get('customer', '')} paid {p.get('amount', '')} on {d.get('number', '')}"
                            + (f" ({_clean(p.get('note'), 40)})" if p.get("note") else ""))
    moved = []
    for deal in (data.get("deals") or {}).values() if isinstance(data.get("deals"), dict) else data.get("deals") or []:
        for h in (deal.get("history") or []) if isinstance(deal, dict) else []:
            if str(h.get("date", ""))[:10] == iso:
                moved.append(f"{deal.get('customer', '')}: {_clean(h.get('text') or h.get('note') or h.get('stage'), 80)}")
    return {k: v for k, v in (("made", made[:15]), ("payments", paid[:15]), ("deals", moved[:8])) if v}


def _office(a: float, b: float) -> dict:
    out: dict[str, list] = {}
    base = Path(config.DATA_DIR) / "smallbiz"
    for sub, key in (("recon", "bank"), ("payroll", "payroll")):
        d = base / sub
        if not d.is_dir():
            continue
        for p in sorted(d.glob("*.json")):
            try:
                if not (a <= p.stat().st_mtime < b + 86400):
                    continue
                r = json.loads(p.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if not (a <= float(r.get("created", 0)) < b):
                continue
            if key == "bank":
                out.setdefault(key, []).append(
                    f"reconciled {Path(str(r.get('origin', ''))).name or 'a statement'} ({r.get('first', '')} to "
                    f"{r.get('last', '')}): in {r.get('money_in', '')}, out {r.get('money_out', '')}, "
                    f"{sum(1 for t in r.get('txns', []) if t.get('match'))} payments matched, "
                    f"{len(r.get('applied') or [])} recorded")
            else:
                out.setdefault(key, []).append(f"payroll {r.get('month', '')} for {r.get('people', '?')} people, net "
                                               f"{r.get('total_net', '')}" + (" (closed)" if r.get("closed") else " (draft)"))
    try:
        sent = json.loads((base / "wa_sent.json").read_text(encoding="utf-8"))
        chats = [s.get("chat", "") for s in sent if isinstance(s, dict) and a <= float(s.get("at", 0)) < b]
        if chats:
            out["whatsapp"] = [f"{len(chats)} WhatsApp repl{'y' if len(chats) == 1 else 'ies'} sent: "
                               + ", ".join(sorted(set(chats))[:10])]
    except (OSError, ValueError):
        pass
    return out


def _alerts(a: float, b: float) -> list[str]:
    try:
        from . import events

        c = events._db()
        rows = c.execute("SELECT source, title, priority FROM events WHERE ts >= ? AND ts < ? AND priority >= ? "
                         "ORDER BY priority DESC, ts LIMIT 12", (a, b, getattr(events, "NORMAL", 1))).fetchall()
    except Exception:
        return []
    return [f"{r[0]}: {_clean(r[1], 100)}" for r in rows if _clean(r[1])]


def _notes(a: float, b: float) -> dict:
    c = _ro(_mem_path())
    if c is None:
        return {}
    out = {}
    try:
        for key, sql, n in (("notes", "SELECT content FROM notes WHERE created_at >= ? AND created_at < ?", 120),
                            ("reminders", "SELECT text FROM reminders WHERE due_at >= ? AND due_at < ?", 100),
                            ("learned", "SELECT content FROM facts WHERE created_at >= ? AND created_at < ?", 120)):
            try:
                got = [_clean(r[0], n) for r in c.execute(sql, (a, b))]
            except sqlite3.Error:  # a table this install doesn't have yet
                continue
            if got:
                out[key] = got[:8]
    finally:
        c.close()
    return out


def _tasks(a: float, b: float) -> list[str]:
    try:
        from . import continuity

        d = continuity._load()
    except Exception:
        return []
    out = []
    for t in d.values():
        if a <= float(t.get("started", 0)) < b and t.get("status") in ("interrupted", "stopped", "failed", "running"):
            out.append(f"'{_clean(t.get('goal'), 100)}' was left {t.get('status')}"
                       + (f" (last note: {_clean(t['notes'][-1]['text'], 80)})" if t.get("notes") else ""))
    return out[:6]


def gather(day: dt.date) -> dict:
    a, b = _bounds(day)
    facts: dict = {"day": day.isoformat()}
    for key, fn in (("runs", lambda: _runs(a, b)), ("activity", lambda: _activity(a, b)), ("sales", lambda: _sales(day)),
                    ("office", lambda: _office(a, b)), ("alerts", lambda: _alerts(a, b)), ("mine", lambda: _notes(a, b)),
                    ("unfinished", lambda: _tasks(a, b))):
        try:
            v = fn()
        except Exception:
            logger.debug("diary: %s failed for %s", key, day, exc_info=True)
            v = None
        if v:
            facts[key] = v
    if "runs" not in facts:  # older installs: no run log, but the chat itself says what was asked
        asked = [m for m in _conversation(a, b) if m["role"] == "user"]
        if asked:
            facts["asked"] = [{"at": _hm(m["ts"]), "text": m["text"]} for m in asked[:25]]
    return facts


_OK = {"completed", "done", "ok", "success", "finished", "answered"}


def render(facts: dict) -> str:
    day = dt.date.fromisoformat(facts["day"])
    lines = [day.strftime("%A %d %B %Y")]
    act = facts.get("activity")
    if act:
        lines.append(f"On the PC: {act['active']} active, {act['first']} to {act['last']}.")
        for ap in act.get("apps", []):
            lines.append(f"  - {ap['app']} {ap['time']}" + (": " + "; ".join(ap["top"]) if ap.get("top") else ""))
    runs = facts.get("runs") or []
    if runs:
        ok = sum(1 for r in runs if r["status"].lower() in _OK)
        lines.append(f"Asked Zuvo {len(runs)} time{'s' if len(runs) != 1 else ''} ({ok} finished):")
        for r in runs[:25]:
            st = "" if r["status"].lower() in _OK else f" [{r['status']}]"
            lines.append(f"  - {r['at']} {r['goal']}{st}")
        if len(runs) > 25:
            lines.append(f"  - and {len(runs) - 25} more")
    elif facts.get("asked"):
        lines.append("Asked Zuvo:")
        lines += [f"  - {m['at']} {m['text']}" for m in facts["asked"]]
    s = facts.get("sales") or {}
    if s.get("made"):
        lines.append("Sales documents: " + "; ".join(s["made"]))
    if s.get("payments"):
        lines.append("Payments received: " + "; ".join(s["payments"]))
    if s.get("deals"):
        lines.append("Deals: " + "; ".join(s["deals"]))
    for key, label in (("bank", "Bank"), ("payroll", "Payroll"), ("whatsapp", "WhatsApp")):
        for x in (facts.get("office") or {}).get(key, []):
            lines.append(f"{label}: {x}")
    m = facts.get("mine") or {}
    if m.get("notes"):
        lines.append("Notes: " + "; ".join(m["notes"]))
    if m.get("reminders"):
        lines.append("Reminders due: " + "; ".join(m["reminders"]))
    if m.get("learned"):
        lines.append("Zuvo learned: " + "; ".join(m["learned"]))
    if facts.get("alerts"):
        lines.append("Alerts: " + "; ".join(facts["alerts"]))
    if facts.get("unfinished"):
        lines.append("Left unfinished: " + "; ".join(facts["unfinished"]))
    if len(lines) == 1:
        lines.append("Nothing recorded (the PC was off, or Zuvo wasn't running).")
    return "\n".join(lines)


def write(day: dt.date, force: bool = False) -> dict | None:
    """Write (or rewrite) the stored entry for a finished day. Today is never stored: it's still going."""
    if day >= dt.date.today():
        return None
    iso = day.isoformat()
    with _lock:
        old = stored(iso)
        if old and not force:
            return old
        facts = gather(day)
        if old and len(json.dumps(old["facts"])) > len(json.dumps(facts)):
            return old  # the sources were pruned since: keep the richer entry
        text = render(facts)
        _store(iso, text, facts)
        return {"day": iso, "text": text, "facts": facts}


def entry(day: dt.date) -> str:
    if day >= dt.date.today():
        return render(gather(day)) + "\n(today so far)"
    e = stored(day.isoformat())
    if e is None and (dt.date.today() - day).days <= BACKFILL_DAYS:
        e = write(day)
    return e["text"] if e else day.strftime("%A %d %B %Y") + "\nNo diary for this day (before the diary started, or the PC was off)."


def backfill(days: int = BACKFILL_DAYS) -> int:
    n = 0
    today = dt.date.today()
    have = set(days_kept())
    for k in range(days, 0, -1):
        d = today - dt.timedelta(days=k)
        if d.isoformat() in have:
            continue
        e = write(d)
        if e and len(e["facts"]) > 1:
            n += 1
    return n


# ------------------------------------------------------------------ "yesterday", "2 Nov", "last month"

_MONTHS = {m.lower(): i for i, m in enumerate(calendar.month_name) if m}
_MONTHS.update({m.lower(): i for i, m in enumerate(calendar.month_abbr) if m})
_MONTHS["sept"] = 9
_WEEK = ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"]
_NUM = {"a": 1, "an": 1, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8,
        "nine": 9, "ten": 10, "couple": 2, "few": 3}


def _month_days(y: int, m: int, cap: dt.date) -> list[dt.date]:
    last = calendar.monthrange(y, m)[1]
    return [d for d in (dt.date(y, m, i) for i in range(1, last + 1)) if d <= cap]


def _year_for(m: int, d: int, today: dt.date) -> int:
    try:
        return today.year if dt.date(today.year, m, d) <= today else today.year - 1
    except ValueError:
        return today.year


def parse_when(when: str, today: dt.date | None = None) -> list[dt.date]:
    """Words to days, oldest first. Understands today/yesterday/day before yesterday, weekday names (last one),
    'N days/weeks/months ago', 'this/last week', 'this/last month', month names, '2 Nov', 'Nov 2', '2/11' (day
    first, as written in Pakistan), '2025-11-02', and 'from X to Y'."""
    today = today or dt.date.today()
    w = re.sub(r"[,.]", " ", (when or "today").strip().lower())
    w = re.sub(r"\b(on|the|in|what|did|i|do|happened|zuvo)\b", " ", w)
    w = re.sub(r"(\d+)(st|nd|rd|th)\b", r"\1", w)
    w = re.sub(r"(\d) of ", r"\1 ", w)
    w = re.sub(r"\s+", " ", w).strip() or "today"
    m = re.match(r"(?:from |between )?(.+?) (?:to|till|until|and|-) (.+)$", w)
    if m and not re.search(r"\bago\b", m.group(1)):
        a, b = parse_when(m.group(1), today), parse_when(m.group(2), today)
        if a and b and a[0] <= b[-1]:
            return [a[0] + dt.timedelta(days=i) for i in range((b[-1] - a[0]).days + 1)][:400]
    if w in ("today", "now", "so far today"):
        return [today]
    if w in ("yesterday", "kal"):
        return [today - dt.timedelta(days=1)]
    if w in ("day before yesterday", "parson"):
        return [today - dt.timedelta(days=2)]
    m = re.match(r"(?:last |previous )?(\d+|a|an|one|two|three|four|five|six|seven|eight|nine|ten|couple|few)"
                 r" (?:of )?(day|week|month|year)s? ago$", w)
    if m:
        n = int(m.group(1)) if m.group(1).isdigit() else _NUM[m.group(1)]
        unit = m.group(2)
        if unit == "day":
            return [today - dt.timedelta(days=n)]
        if unit == "week":
            end = today - dt.timedelta(days=7 * n)
            return [end - dt.timedelta(days=6 - i) for i in range(7)]
        if unit == "month":
            y, mo = today.year, today.month - n
            while mo < 1:
                mo, y = mo + 12, y - 1
            d = min(today.day, calendar.monthrange(y, mo)[1])
            return [dt.date(y, mo, d)]
        return [today.replace(year=today.year - n)] if not (today.month == 2 and today.day == 29) else [dt.date(today.year - n, 2, 28)]
    m = re.match(r"(?:last|past) (\d+) (day|week)s?$", w)
    if m:
        n = int(m.group(1)) * (7 if m.group(2) == "week" else 1)
        return [today - dt.timedelta(days=n - 1 - i) for i in range(min(n, 400))]
    if w in ("this week", "week"):
        start = today - dt.timedelta(days=today.weekday())
        return [start + dt.timedelta(days=i) for i in range((today - start).days + 1)]
    if w in ("last week", "previous week"):
        start = today - dt.timedelta(days=today.weekday() + 7)
        return [start + dt.timedelta(days=i) for i in range(7)]
    if w in ("this month", "month"):
        return _month_days(today.year, today.month, today)
    if w in ("last month", "previous month"):
        y, mo = (today.year, today.month - 1) if today.month > 1 else (today.year - 1, 12)
        return _month_days(y, mo, today)
    m = re.match(r"(?:last )?(" + "|".join(_WEEK) + r")$", w)
    if m:
        delta = (today.weekday() - _WEEK.index(m.group(1))) % 7 or 7
        return [today - dt.timedelta(days=delta)]
    m = re.match(r"(\d{4})-(\d{1,2})-(\d{1,2})$", w)
    if m:
        try:
            return [dt.date(int(m.group(1)), int(m.group(2)), int(m.group(3)))]
        except ValueError:
            return []
    m = re.match(r"(\d{1,2})[/-](\d{1,2})(?:[/-](\d{2,4}))?$", w)
    if m:
        d, mo = int(m.group(1)), int(m.group(2))
        y = int(m.group(3)) if m.group(3) else _year_for(mo, d, today)
        y = y + 2000 if y < 100 else y
        try:
            return [dt.date(y, mo, d)]
        except ValueError:
            return []
    months = "|".join(sorted(_MONTHS, key=len, reverse=True))
    m = re.match(rf"(\d{{1,2}}) ({months})(?: (\d{{4}}))?$", w) or re.match(rf"({months}) (\d{{1,2}})(?: (\d{{4}}))?$", w)
    if m:
        g = m.groups()
        d, mo = (int(g[0]), _MONTHS[g[1]]) if g[0].isdigit() else (int(g[1]), _MONTHS[g[0]])
        y = int(g[2]) if g[2] else _year_for(mo, d, today)
        try:
            return [dt.date(y, mo, d)]
        except ValueError:
            return []
    m = re.match(rf"(?:last )?({months})(?: (\d{{4}}))?$", w)
    if m:
        mo = _MONTHS[m.group(1)]
        y = int(m.group(2)) if m.group(2) else (today.year if mo <= today.month else today.year - 1)
        return _month_days(y, mo, today)
    return []


# ------------------------------------------------------------------ asking

def read(when: str = "yesterday", today: dt.date | None = None) -> str:
    days = parse_when(when, today)
    if not days:
        return (f"I couldn't tell which day '{when}' means. Try 'yesterday', 'Monday', '2 Nov', 'last week', "
                "'last month' or '3 weeks ago'.")
    if len(days) == 1:
        return entry(days[0])
    parts, empty = [], 0
    for d in days:
        t = entry(d)
        if "Nothing recorded" in t or "No diary for this day" in t:
            empty += 1
            continue
        parts.append(_short(t) if len(days) > 8 else t)
    head = f"{days[0].strftime('%d %b %Y')} to {days[-1].strftime('%d %b %Y')}: {len(parts)} day(s) with something recorded"
    head += f", {empty} without." if empty else "."
    return head + ("\n\n" + "\n\n".join(parts) if parts else "")


def _short(text: str) -> str:
    """A long range: keep each day to its headline lines (what was asked, sales, office), not every window."""
    keep = []
    for ln in text.splitlines():
        if ln.startswith("  - ") and len([k for k in keep if k.startswith("  - ")]) >= 6:
            continue
        keep.append(ln)
    return "\n".join(keep[:16])


def search(query: str, limit: int = 12) -> str:
    """Find days by words in them: 'K-Electric', 'payroll', 'Ali Traders', 'invoice INV-0042'."""
    words = [w for w in re.findall(r"[\w-]+", (query or "").lower()) if len(w) > 1]
    if not words:
        return "Say what to look for."
    backfill()
    c = _conn()
    try:
        rows = c.execute("SELECT day, text FROM diary ORDER BY day DESC").fetchall()
    finally:
        c.close()
    today = dt.date.today()
    live = render(gather(today))
    rows = [(today.isoformat(), live)] + rows
    hits = []
    for day, text in rows:
        low = text.lower()
        if all(w in low for w in words):
            lines = [ln.strip() for ln in text.splitlines()[1:] if any(w in ln.lower() for w in words)]
            hits.append(f"{dt.date.fromisoformat(day).strftime('%a %d %b %Y')}: " + " | ".join(lines[:3])[:400])
        if len(hits) >= limit:
            break
    if not hits:
        return f"Nothing in the diary mentions '{query}'" + (f" (it goes back to {rows[-1][0]})." if len(rows) > 1 else ".")
    return f"Days that mention '{query}' (newest first):\n" + "\n".join(hits)


# ------------------------------------------------------------------ keeping it written

def _loop() -> None:
    time.sleep(90)  # let start-up finish first
    while True:
        try:
            n = backfill()
            if n:
                logger.info("diary: wrote %d day(s)", n)
        except Exception:
            logger.exception("diary backfill failed")
        now = dt.datetime.now()
        nxt = dt.datetime.combine(now.date() + dt.timedelta(days=1), dt.time(0, 20))
        time.sleep(max(600.0, min(6 * 3600.0, (nxt - now).total_seconds())))


def start() -> bool:
    """main.py at start-up: a daemon thread that fills in missing days now and writes each day after midnight."""
    global _started
    import os
    import sys

    if _started or "pytest" in sys.modules or os.environ.get("JARVIS_DIARY") == "off":
        return False
    _started = True
    threading.Thread(target=_loop, name="diary", daemon=True).start()
    return True
