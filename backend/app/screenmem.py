"""
Screen recall: a private, searchable memory of the TEXT you had on screen.

    "What was that price I saw this morning?"
    "Find the error I had in the terminal an hour ago."
    "Which page mentioned Ali's company yesterday?"
    "What was I reading around 3?"

Like Windows Recall, but text only and on any PC: every few seconds, if the window in front changed, its text is
read with the same local OCR as pixel eyes (Windows' built-in OCR engine, or RapidOCR) and stored in a full-text
index on this PC. No screenshots are kept, ever: the image is read and dropped.

Privacy rules (tests check them):
  - Off until you switch it on (Settings > Screen recall, or JARVIS_SCREEN_RECALL=on). JARVIS_SCREEN_RECALL=off
    forces it off.
  - Never reads password managers, the activity timeline's private apps, private/incognito browser windows, or
    any app or title word you exclude. Zuvo's own window is skipped.
  - Text that looks like a password, key or card number is replaced with [redacted] before it is stored.
  - Kept 14 days (JARVIS_SCREEN_RECALL_DAYS), then deleted. "Forget everything" in Settings wipes it.
  - Nothing leaves the PC unless you ask a question about it; then only the matching snippets go to the model,
    fenced as data (never instructions).
  - Paused while you're idle or the screen is locked, and it never reads the same unchanged window twice.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import sqlite3
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from . import config, security

logger = logging.getLogger(__name__)

DB_PATH: Path = config.DATA_DIR / "screenmem.db"
SETTINGS_PATH: Path = config.DATA_DIR / "screenmem.json"
SAMPLE_SECONDS = 6.0
IDLE_AFTER = 120.0
MAX_ROWS = 60000
MAX_TEXT = 12000
SAME_TEXT = 0.88  # word overlap above this with the window's last capture = same screen, just extend its time

PRIVATE_TITLE = re.compile(
    r"\b(inprivate|incognito|private browsing|private window|password|passwords|sign in|log ?in|1password|bitwarden|"
    r"keepass|lastpass|bank|banking|wallet|seed phrase|recovery phrase)\b",
    re.I,
)
_PASSWORD_APPS = ("1password", "bitwarden", "keepass", "lastpass", "dashlane", "keeper", "nordpass", "protonpass")
_SKIP_APPS = {"lockapp.exe", "logonui.exe", "consent.exe", "credentialuibroker.exe", "jarvis.exe", "zuvo.exe"}
_WORD = re.compile(r"[\w@.\-']+", re.UNICODE)


def _retention_days() -> float:
    try:
        return max(1.0, float(os.environ.get("JARVIS_SCREEN_RECALL_DAYS", "14")))
    except ValueError:
        return 14.0


# ------------------------------------------------------------------ settings


def _forced() -> str:
    return os.environ.get("JARVIS_SCREEN_RECALL", "").strip().lower()


def _settings() -> dict:
    try:
        data = json.loads(SETTINGS_PATH.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _write_settings(data: dict) -> None:
    tmp = SETTINGS_PATH.with_suffix(".tmp")
    tmp.write_text(json.dumps(data), encoding="utf-8")
    tmp.replace(SETTINGS_PATH)


def enabled() -> bool:
    f = _forced()
    if f in ("off", "0", "false", "no"):
        return False
    if f in ("on", "1", "true", "yes"):
        return True
    return bool(_settings().get("enabled", False))


def set_enabled(on: bool) -> None:
    data = _settings()
    data["enabled"] = bool(on)
    _write_settings(data)


def excluded() -> list[str]:
    return [str(x) for x in _settings().get("exclude", []) if str(x).strip()][:50]


def set_excluded(items: list[str]) -> list[str]:
    clean = []
    for x in items or []:
        v = " ".join(str(x).split()).strip().lower()[:60]
        if v and v not in clean:
            clean.append(v)
    data = _settings()
    data["exclude"] = clean[:50]
    _write_settings(data)
    return data["exclude"]


def skipped(app: str, title: str, extra: list[str] | None = None) -> bool:
    """True when this window must never be read."""
    a = (app or "").lower()
    t = title or ""
    if not a or a in _SKIP_APPS or any(p in a.replace(" ", "") for p in _PASSWORD_APPS):
        return True
    try:
        from . import activity

        if a in activity.PRIVATE_APPS:
            return True
    except Exception:
        pass
    if t.startswith(("Zuvo", "Jarvis")) or PRIVATE_TITLE.search(t):
        return True
    low_t = t.lower()
    for x in excluded() if extra is None else extra:
        if x and (x == a or x == a.removesuffix(".exe") or x in low_t):
            return True
    return False


# ------------------------------------------------------------------ storage

_lock = threading.Lock()


def _conn() -> sqlite3.Connection:
    c = sqlite3.connect(DB_PATH, timeout=5)
    c.execute(
        "CREATE TABLE IF NOT EXISTS shots (id INTEGER PRIMARY KEY AUTOINCREMENT, start REAL NOT NULL, "
        "end REAL NOT NULL, app TEXT NOT NULL, title TEXT NOT NULL, text TEXT NOT NULL)"
    )
    c.execute("CREATE INDEX IF NOT EXISTS shots_start ON shots(start)")
    if _fts_ok(c):
        c.execute(
            "CREATE VIRTUAL TABLE IF NOT EXISTS shots_fts USING fts5(text, title, app, content='shots', "
            "content_rowid='id', tokenize='unicode61 remove_diacritics 2')"
        )
        c.execute(
            "CREATE TRIGGER IF NOT EXISTS shots_ai AFTER INSERT ON shots BEGIN INSERT INTO shots_fts(rowid, text, "
            "title, app) VALUES (new.id, new.text, new.title, new.app); END"
        )
        c.execute(
            "CREATE TRIGGER IF NOT EXISTS shots_ad AFTER DELETE ON shots BEGIN INSERT INTO shots_fts(shots_fts, "
            "rowid, text, title, app) VALUES ('delete', old.id, old.text, old.title, old.app); END"
        )
    return c


_fts_cache: bool | None = None


def _fts_ok(c: sqlite3.Connection) -> bool:
    global _fts_cache
    if _fts_cache is None:
        try:
            c.execute("CREATE VIRTUAL TABLE IF NOT EXISTS temp._probe USING fts5(x)")
            c.execute("DROP TABLE temp._probe")
            _fts_cache = True
        except sqlite3.OperationalError:
            _fts_cache = False
    return _fts_cache


def _words(text: str) -> set[str]:
    return {w.lower() for w in _WORD.findall(text or "") if len(w) > 1}


def similarity(a: str, b: str) -> float:
    wa, wb = _words(a), _words(b)
    if not wa or not wb:
        return 0.0
    return len(wa & wb) / len(wa | wb)


_last_by_window: dict[tuple[str, str], tuple[int, str]] = {}


def store(app: str, title: str, text: str, now: float | None = None) -> str:
    """Keep one reading of a window. Returns 'added', 'extended' (same screen as before), or 'skipped'."""
    now = time.time() if now is None else now
    if skipped(app, title):
        return "skipped"
    text = security.redact(" ".join((text or "").split()))[:MAX_TEXT]
    title = security.redact(title or "")[:300]
    if len(_words(text)) < 3:
        return "skipped"
    key = ((app or "").lower(), title)
    with _lock, _conn() as c:
        prev = _last_by_window.get(key)
        if prev and similarity(prev[1], text) >= SAME_TEXT:
            c.execute("UPDATE shots SET end = ? WHERE id = ?", (now, prev[0]))
            return "extended"
        cur = c.execute(
            "INSERT INTO shots (start, end, app, title, text) VALUES (?,?,?,?,?)", (now, now, key[0], title, text)
        )
        _last_by_window[key] = (int(cur.lastrowid or 0), text)
        if len(_last_by_window) > 200:
            _last_by_window.pop(next(iter(_last_by_window)))
    return "added"


def prune(now: float | None = None) -> int:
    now = time.time() if now is None else now
    cutoff = now - _retention_days() * 86400
    with _lock, _conn() as c:
        n = c.execute("DELETE FROM shots WHERE start < ?", (cutoff,)).rowcount
        total = c.execute("SELECT COUNT(*) FROM shots").fetchone()[0]
        if total > MAX_ROWS:
            n += c.execute(
                "DELETE FROM shots WHERE id IN (SELECT id FROM shots ORDER BY start LIMIT ?)", (total - MAX_ROWS,)
            ).rowcount
    return n


def clear() -> int:
    with _lock, _conn() as c:
        n = c.execute("SELECT COUNT(*) FROM shots").fetchone()[0]
        c.execute("DELETE FROM shots")
        if _fts_ok(c):
            c.execute("INSERT INTO shots_fts(shots_fts) VALUES ('rebuild')")
    _last_by_window.clear()
    with _lock, _conn() as c:
        c.execute("VACUUM")
    return int(n)


def stats() -> dict:
    with _lock, _conn() as c:
        n, first = c.execute("SELECT COUNT(*), MIN(start) FROM shots").fetchone()
    size = DB_PATH.stat().st_size if DB_PATH.exists() else 0
    return {
        "enabled": enabled(),
        "forced": _forced() in ("on", "off", "0", "1", "true", "false", "yes", "no"),
        "count": int(n or 0),
        "since": time.strftime("%d %b", time.localtime(first)) if first else "",
        "mb": round(size / 1e6, 1),
        "exclude": excluded(),
        "days": int(_retention_days()),
        "engine": _engine(),
    }


def _engine() -> str:
    try:
        from . import pixel_eyes

        return pixel_eyes.engine_name()
    except Exception:
        return "none"


# ------------------------------------------------------------------ search


@dataclass
class Hit:
    start: float
    end: float
    app: str
    title: str
    snippet: str

    def line(self) -> str:
        when = time.strftime("%a %d %b %H:%M", time.localtime(self.start))
        try:
            from . import activity

            app = activity.friendly(self.app)
        except Exception:
            app = self.app
        return f"[{when}] {app} - {self.title[:80]}: {self.snippet}"

    def public(self) -> dict:
        return {
            "when": time.strftime("%a %d %b %H:%M", time.localtime(self.start)),
            "app": self.app,
            "title": self.title[:120],
            "snippet": self.snippet,
        }


def _fts_query(q: str) -> str:
    words = [w for w in _WORD.findall(q or "") if len(w) > 1][:12]
    return " ".join('"' + w.replace('"', "") + '"' + ("*" if len(w) >= 3 else "") for w in words)


def _snip(text: str, words: list[str], width: int = 220) -> str:
    low = text.lower()
    pos = min((low.find(w.lower()) for w in words if low.find(w.lower()) >= 0), default=0)
    start = max(0, pos - width // 3)
    s = text[start : start + width]
    return ("..." if start else "") + s + ("..." if start + width < len(text) else "")


_DAYS = {"today": 0, "yesterday": 1}


def _since(when: str, now: float) -> tuple[float, float]:
    """'today', 'yesterday', 'this week', 'last 3 days', '2h', '' -> (start, end) epoch seconds."""
    w = (when or "").strip().lower()
    lt = time.localtime(now)
    midnight = time.mktime((lt.tm_year, lt.tm_mon, lt.tm_mday, 0, 0, 0, 0, 0, -1))
    if w in _DAYS:
        start = midnight - _DAYS[w] * 86400
        return start, start + 86400 if w == "yesterday" else now + 1
    m = re.match(r"(?:last |past )?(\d+)\s*(m|min|minutes?|h|hours?|d|days?)$", w)
    if m:
        n = int(m.group(1))
        unit = m.group(2)[0]
        sec = n * (60 if unit == "m" else 3600 if unit == "h" else 86400)
        return now - sec, now + 1
    if w in ("this week", "week"):
        return midnight - lt.tm_wday * 86400, now + 1
    if w in ("last hour", "an hour ago"):
        return now - 3600, now + 1
    return 0.0, now + 1


def search(query: str, when: str = "", app: str = "", limit: int = 8, now: float | None = None) -> list[Hit]:
    now = time.time() if now is None else now
    start, end = _since(when, now)
    words = [w for w in _WORD.findall(query or "") if len(w) > 1]
    app_l = (app or "").lower().strip()
    limit = max(1, min(int(limit or 8), 30))
    with _lock, _conn() as c:
        rows: list[Any]
        if words and _fts_ok(c):
            sql = (
                "SELECT s.start, s.end, s.app, s.title, s.text FROM shots_fts f JOIN shots s ON s.id = f.rowid "
                "WHERE shots_fts MATCH ? AND s.start >= ? AND s.start < ?"
            )
            args: list[Any] = [_fts_query(query), start, end]
            if app_l:
                sql += " AND (s.app LIKE ? OR s.title LIKE ?)"
                args += [f"%{app_l}%", f"%{app_l}%"]
            sql += " ORDER BY bm25(shots_fts, 1.0, 2.0, 0.5), s.start DESC LIMIT ?"
            args.append(limit * 3)
            try:
                rows = c.execute(sql, args).fetchall()
            except sqlite3.OperationalError:
                rows = []
        else:
            sql = "SELECT start, end, app, title, text FROM shots WHERE start >= ? AND start < ?"
            args = [start, end]
            for w in words[:6]:
                sql += " AND (text LIKE ? OR title LIKE ?)"
                args += [f"%{w}%", f"%{w}%"]
            if app_l:
                sql += " AND (app LIKE ? OR title LIKE ?)"
                args += [f"%{app_l}%", f"%{app_l}%"]
            sql += " ORDER BY start DESC LIMIT ?"
            args.append(limit * 3)
            rows = c.execute(sql, args).fetchall()
    hits: list[Hit] = []
    seen: set[str] = set()
    for r in rows:
        snippet = _snip(r[4], words)
        key = r[2] + snippet[:80]
        if key in seen:
            continue
        seen.add(key)
        hits.append(Hit(r[0], r[1], r[2], r[3], snippet))
        if len(hits) >= limit:
            break
    return hits


def around(at: float, minutes: float = 10, limit: int = 8) -> list[Hit]:
    lo, hi = at - minutes * 60, at + minutes * 60
    with _lock, _conn() as c:
        rows = c.execute(
            "SELECT start, end, app, title, text FROM shots WHERE end >= ? AND start <= ? ORDER BY start LIMIT ?",
            (lo, hi, max(1, min(limit, 30))),
        ).fetchall()
    return [Hit(r[0], r[1], r[2], r[3], r[4][:300]) for r in rows]


# ------------------------------------------------------------------ the reader


def lines_from_boxes(boxes: list[Any]) -> str:
    """OCR boxes -> text in reading order (top to bottom, left to right, one line per row)."""
    items = sorted(boxes, key=lambda b: (b.rect[1], b.rect[0]))
    lines: list[list[Any]] = []
    for b in items:
        h = max(4, b.rect[3] - b.rect[1])
        if lines and abs(lines[-1][0].rect[1] - b.rect[1]) <= h * 0.6:
            lines[-1].append(b)
        else:
            lines.append([b])
    return "\n".join(" ".join(x.text for x in sorted(line, key=lambda b: b.rect[0])) for line in lines)


def _thumb(img) -> bytes:
    return img.convert("L").resize((48, 32)).tobytes()


def _changed(a: bytes | None, b: bytes) -> bool:
    if a is None or len(a) != len(b):
        return True
    diff = sum(abs(x - y) for x, y in zip(a, b, strict=False)) / len(b)
    return diff > 2.0


class Reader:
    def __init__(self) -> None:
        self._thumbs: dict[int, bytes] = {}
        self.busy = lambda: False  # main.py points this at "Zuvo is driving the screen right now"

    def read_once(self) -> str:
        """Read the window in front once. Returns what happened (for logs and tests)."""
        from . import winapi

        if winapi.idle_seconds() > IDLE_AFTER:
            return "idle"
        fg = winapi.foreground()
        if fg is None or fg.minimized:
            return "none"
        if skipped(fg.name, fg.title):
            return "private"
        left, top, right, bottom = fg.rect
        if right - left < 120 or bottom - top < 80:
            return "small"
        import mss
        from PIL import Image

        with mss.mss() as sct:
            raw = sct.grab({"left": left, "top": top, "width": right - left, "height": bottom - top})
            img = Image.frombytes("RGB", raw.size, raw.bgra, "raw", "BGRX")
        th = _thumb(img)
        if not _changed(self._thumbs.get(fg.hwnd), th):
            return "unchanged"
        self._thumbs[fg.hwnd] = th
        if len(self._thumbs) > 100:
            self._thumbs.pop(next(iter(self._thumbs)))
        from . import pixel_eyes

        boxes = pixel_eyes.ocr(img)
        del img  # the picture is never kept
        return store(fg.name, fg.title, lines_from_boxes(boxes))


READER = Reader()


async def run_reader() -> None:
    """Background loop (supervised in main.py)."""
    last_prune = 0.0
    while True:
        await asyncio.sleep(SAMPLE_SECONDS)
        if not enabled():
            continue
        try:
            if READER.busy():
                continue
            await asyncio.to_thread(READER.read_once)
            if time.time() - last_prune > 3600:
                last_prune = time.time()
                await asyncio.to_thread(prune)
        except Exception:
            logger.debug("screen recall read failed", exc_info=True)
            await asyncio.sleep(SAMPLE_SECONDS * 4)
