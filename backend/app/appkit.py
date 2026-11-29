"""
What you apply with: your CVs/resumes and portfolio links, and which one to send for a post.

Why it exists (the PC log, 2026-11-29): Zuvo didn't know which CV files you have or your portfolio link, so job
and client posts were answered without them, uploads failed, and one draft even said "Sent my CV over" when
nothing was sent. This keeps the few facts it needs and learns from how they do; it adds no new rules for the
model to follow.

    kit (DATA_DIR/appkit.json):  [{id, kind: cv|portfolio, label, path | url, text (first few KB, for matching),
                                   added, uses, wins, leads: [lead ids it was used for]}]

choose(post) decides from the post itself and from your own history:
- What to send. A job post or "send your CV" asks for a CV. A client who needs work done, or "show your work /
  portfolio / samples", wants the portfolio. A job post that also asks for work samples gets both.
- Which CV, when you have several: the one whose words match the post best, plus how each did before. When a lead
  it was used for becomes "won" (they replied or hired you) it gets a point, and each use adds a try. The score is
  (wins + 1) / (uses + 2), so a CV that keeps getting replies is picked more, all by itself.
- discover() finds files named cv/resume/portfolio in Documents, Downloads and Desktop, so you don't have to
  type paths. Only file names are looked at until a file is added; nothing is uploaded anywhere from here.
"""

from __future__ import annotations

import json
import logging
import re
import threading
import time
import uuid
from pathlib import Path

from . import config

logger = logging.getLogger(__name__)

KINDS = ("cv", "portfolio")
DOC_EXT = (".pdf", ".docx", ".doc", ".odt", ".rtf")
MAX_ITEMS = 12
TEXT_CHARS = 6000
_NAME = re.compile(r"(^|[^a-z])(cv|resume|résumé|curriculum)([^a-z]|$)", re.I)
_PORT_NAME = re.compile(r"portfolio", re.I)
_ASKS_CV = re.compile(r"\b(cv|c\.v\.|resume|résumé|curriculum vitae|send (us )?your (details|profile)|apply (now|here|via|at|through)|easy apply)\b", re.I)
_ASKS_WORK = re.compile(
    r"\b(portfolio|work samples?|samples? of (your )?work|previous (work|projects)|past (work|projects)|"
    r"show (me |us )?(your|some) work|github|behance|dribbble|case stud(y|ies)|live (links?|demos?)|examples? of)\b", re.I)
_lock = threading.RLock()
_path_override: Path | None = None


def use_path(path: Path | None) -> None:
    global _path_override
    _path_override = path


def _path() -> Path:
    return _path_override or (config.DATA_DIR / "appkit.json")


def load() -> list[dict]:
    try:
        data = json.loads(_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    return [d for d in data if isinstance(d, dict) and d.get("kind") in KINDS] if isinstance(data, list) else []


def _save(items: list[dict]) -> None:
    p = _path()
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(items[:MAX_ITEMS], ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(p)


def _read_text(path: Path) -> str:
    try:
        from . import docs

        return re.sub(r"\s+", " ", docs.extract(path) or "")[:TEXT_CHARS]
    except Exception:
        logger.info("couldn't read %s for matching", path.name)
        return ""


def _label_for(path: Path, text: str) -> str:
    stem = re.sub(r"[_\-.]+", " ", path.stem).strip()
    return stem[:60] or path.name


def add_file(path: str, label: str = "", kind: str = "cv") -> dict:
    p = Path(str(path).strip().strip('"')).expanduser()
    if not p.is_file():
        raise ValueError(f"I can't find the file {p}")
    if p.suffix.lower() not in DOC_EXT:
        raise ValueError("a CV should be a PDF or Word file")
    kind = kind if kind in KINDS else "cv"
    with _lock:
        items = load()
        for it in items:
            if it.get("path") and Path(it["path"]).resolve() == p.resolve():
                if label:
                    it["label"] = label[:60]
                _save(items)
                return it
        if len(items) >= MAX_ITEMS:
            raise ValueError(f"you already have {MAX_ITEMS} items; remove one first")
        text = _read_text(p)
        it = {"id": uuid.uuid4().hex[:8], "kind": kind, "label": (label or _label_for(p, text))[:60], "path": str(p.resolve()),
              "url": "", "text": text, "added": time.time(), "uses": 0, "wins": 0, "leads": []}
        items.append(it)
        _save(items)
    return it


def add_link(url: str, label: str = "") -> dict:
    url = str(url).strip()
    if not re.match(r"^https?://[^\s/]+\.[^\s]+", url):
        raise ValueError("a portfolio link starts with https://")
    with _lock:
        items = load()
        for it in items:
            if it.get("url") == url:
                return it
        if len(items) >= MAX_ITEMS:
            raise ValueError(f"you already have {MAX_ITEMS} items; remove one first")
        it = {"id": uuid.uuid4().hex[:8], "kind": "portfolio", "label": (label or url.split("//", 1)[1].split("/")[0])[:60],
              "path": "", "url": url, "text": label, "added": time.time(), "uses": 0, "wins": 0, "leads": []}
        items.append(it)
        _save(items)
    return it


def remove(item_id: str) -> bool:
    with _lock:
        items = load()
        keep = [i for i in items if i["id"] != item_id]
        if len(keep) == len(items):
            return False
        _save(keep)
    return True


def discover(roots: list[Path] | None = None) -> list[str]:
    """CV/resume/portfolio files in Documents, Downloads and Desktop (two folders deep), newest first."""
    home = Path.home()
    roots = roots if roots is not None else [home / "Documents", home / "Downloads", home / "Desktop", home / "OneDrive" / "Documents"]
    found: list[tuple[float, str]] = []
    for root in roots:
        if not root.is_dir():
            continue
        for depth_glob in ("*", "*/*"):
            try:
                for p in root.glob(depth_glob):
                    if p.suffix.lower() in DOC_EXT and (_NAME.search(p.stem) or _PORT_NAME.search(p.stem)) and p.is_file():
                        found.append((p.stat().st_mtime, str(p)))
            except OSError:
                continue
    seen: set[str] = set()
    out = []
    for _, s in sorted(found, reverse=True):
        if s.lower() not in seen:
            seen.add(s.lower())
            out.append(s)
    return out[:10]


def allowed_file(path: str) -> dict | None:
    """The kit item for this path, if it is one of your CV files (only those are attached without a hard ask)."""
    try:
        want = Path(str(path).strip().strip('"')).expanduser().resolve()
    except (OSError, ValueError):
        return None
    for it in load():
        if it.get("path"):
            try:
                if Path(it["path"]).resolve() == want:
                    return it
            except OSError:
                continue
    return None


# ------------------------------------------------------------------ choosing


def _words(text: str) -> set[str]:
    from .fit import tokens

    return tokens(text)


def track_record(it: dict) -> float:
    return (it.get("wins", 0) + 1) / (it.get("uses", 0) + 2)


def what_to_send(post: str) -> tuple[str, str]:
    """('cv' | 'portfolio' | 'both', why)."""
    from .fit import intent

    asks_cv, asks_work = bool(_ASKS_CV.search(post or "")), bool(_ASKS_WORK.search(post or ""))
    kind = intent(post or "")
    if asks_cv and asks_work:
        return "both", "the post asks for a CV and for work samples"
    if asks_work:
        return "portfolio", "the post asks to see your work"
    if asks_cv:
        return "cv", "the post asks for a CV"
    if kind == "job":
        return "cv", "it's a job post"
    if kind == "hiring":
        return "portfolio", "it's someone who needs work done: show them what you built"
    return "portfolio", "no clear ask: a portfolio link is the light touch"


def choose(post: str) -> dict:
    """What to send for this post and which of your items, with the reasons."""
    send, why = what_to_send(post)
    items = load()
    cvs = [i for i in items if i["kind"] == "cv"]
    ports = [i for i in items if i["kind"] == "portfolio"]
    out: dict = {"send": send, "why": why, "cv": None, "portfolio": None, "missing": []}
    pw = _words(post)

    def best(cands: list[dict]) -> tuple[dict | None, str]:
        if not cands:
            return None, ""
        scored = []
        for c in cands:
            cw = _words(c.get("text", "") + " " + c.get("label", ""))
            overlap = len(pw & cw) / (len(pw) ** 0.5 + 1) if pw else 0.0
            scored.append((overlap + 1.5 * track_record(c), overlap, c))
        scored.sort(key=lambda x: -x[0])
        top, overlap, c = scored[0]
        reason = []
        if len(cands) > 1:
            if overlap > 0:
                reason.append("matches the post best")
            if c.get("uses"):
                reason.append(f"{c.get('wins', 0)} replies from {c['uses']} uses")
        return c, ", ".join(reason)

    if send in ("cv", "both"):
        c, r = best(cvs)
        out["cv"] = {**{k: c[k] for k in ("id", "label", "path")}, "why": r} if c else None
        if not c:
            out["missing"].append("cv")
    if send in ("portfolio", "both") or (send == "cv" and ports):
        p, r = best(ports)
        out["portfolio"] = {**{k: p[k] for k in ("id", "label", "url", "path")}, "why": r} if p else None
        if not p and send != "cv":
            out["missing"].append("portfolio")
    return out


def record_use(item_id: str, lead_id: int | None = None) -> None:
    with _lock:
        items = load()
        for it in items:
            if it["id"] == item_id:
                it["uses"] = it.get("uses", 0) + 1
                if lead_id:
                    it["leads"] = (it.get("leads", []) + [int(lead_id)])[-200:]
                _save(items)
                return


def on_lead_status(lead_id: int, status: str) -> None:
    """leads.set_status calls this: a lead that became 'won' counts for whatever was sent to it."""
    if status != "won":
        return
    with _lock:
        items = load()
        changed = False
        for it in items:
            if int(lead_id) in it.get("leads", []):
                it["wins"] = it.get("wins", 0) + 1
                it["leads"] = [x for x in it["leads"] if x != int(lead_id)]
                changed = True
        if changed:
            _save(items)


def public() -> list[dict]:
    return [{k: it.get(k) for k in ("id", "kind", "label", "path", "url", "uses", "wins")} for it in load()]


def prompt_block() -> str:
    """One line for the system prompt (names you set, no file text)."""
    items = load()
    if not items:
        return ("APPLYING: you don't know the user's CV or portfolio yet. Before applying to a job or offering work, "
                "call application_kit to find them. Never write that a CV or portfolio was sent or attached unless it was.")
    names = ", ".join(f"{i['kind']} '{i['label']}'" for i in items[:6])
    return (f"APPLYING: the user applies with {names}. For a job or client post call application_kit with the post "
            "text: it says whether to send the CV, the portfolio or both, and which CV. To attach a CV in a site's "
            "upload box: click the site's upload button, then call attach_file with that CV. Never write that a CV "
            "or portfolio was sent or attached unless attach_file succeeded or the link is in the message.")
