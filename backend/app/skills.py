"""
Skills: tasks Zuvo has learned to do, that it then repeats in seconds without asking the AI model.

Two ways to teach one:

  SHOW ME ONCE   "Zuvo, watch me" - you do the task yourself while Zuvo records WHAT you clicked (the
                 button's name and type from UI Automation, not just a pixel), what you typed and which keys you
                 pressed. Ctrl+Alt+R stops. (recorder.py does the listening; compile_demo() turns it into steps.)
  INSTANT REPLAY After Zuvo finishes a task, "save that as a skill". The successful actions of that run are kept
                 (its mistakes and look-arounds are dropped) and become the same kind of steps.

Either way the model is asked ONCE to name the skill and spot what changes between runs ("the client's name",
"the amount"); those become parameters. From then on "do the invoice skill for Ali, 5000" replays the steps
directly: no model call per click, so a 20-step task takes seconds and costs nothing.

Replay finds each control again by its name, type and AutomationId inside the right app (not by its old screen
position), waits for it to appear, and falls back to reading the screen's text when the app exposes no controls.
When a step can't be done, it stops there and says exactly which step and why, so the agent (or you) can finish.

Safety:
  - Running a skill goes through the normal approval gate: every tool step's own approval rule is checked with
    the real values, and the skill asks once, listing them. "Always ask" actions still always ask.
  - Nothing typed into a password box is ever recorded. That step becomes "you type it": the replay pauses there.
  - Password managers and private apps are not recorded at all, nor is Zuvo's own window.
  - Steps are stored as plain JSON in DATA_DIR/skills.db and shown in Settings > Skills, where they can be deleted.
"""

from __future__ import annotations

import json
import logging
import re
import sqlite3
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from difflib import SequenceMatcher
from pathlib import Path
from typing import Any

from . import config, security

logger = logging.getLogger(__name__)

DB_PATH: Path = config.DATA_DIR / "skills.db"
MAX_SKILLS = 200
MAX_STEPS = 300
FIND_TIMEOUT = 8.0  # seconds to wait for a control to appear (a dialog opening, a page loading)
OPEN_TIMEOUT = 20.0
STEP_KINDS = ("open", "click", "type", "keys", "scroll", "drag", "wait", "tool", "secret")
_NAME_RE = re.compile(r"[^\w\- ]+", re.UNICODE)
_PARAM_RE = re.compile(r"\{([a-z][a-z0-9_]{0,30})\}")

# Tools that are about thinking or bookkeeping, not doing: never replayed.
_NOT_STEPS = {
    "screenshot",
    "update_plan",
    "enable_tools",
    "about_me",
    "save_skill",
    "save_last_task_as_skill",
    "start_recording",
    "stop_recording",
    "list_skills",
    "delete_skill",
    "start_background_job",
    "start_team",
    "remember",
    "remember_about",
    "take_note",
    "update_profile",
    "undo_last",
    "undo_last_request",
}
# Tools that do something without being marked as changing anything.
_ACTION_TOOLS = {"open_url", "play_youtube", "focus_window", "open_path", "media_control", "wait"}
# Windows shells you click to launch apps: replaced by one "open <app>" step.
SHELL_APPS = {"searchhost.exe", "startmenuexperiencehost.exe", "shellexperiencehost.exe", "searchapp.exe"}
SHELL_CLASSES = {
    "Shell_TrayWnd",
    "Shell_SecondaryTrayWnd",
    "NotifyIconOverflowWindow",
    "TopLevelWindowForOverflowXamlIsland",
}
UWP_HOSTS = {"applicationframehost.exe", "wwahost.exe"}


class SkillError(Exception):
    pass


# ------------------------------------------------------------------ storage

_SCHEMA = """CREATE TABLE IF NOT EXISTS skills (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL UNIQUE COLLATE NOCASE,
    description TEXT NOT NULL DEFAULT '',
    params TEXT NOT NULL DEFAULT '[]',
    steps TEXT NOT NULL DEFAULT '[]',
    source TEXT NOT NULL DEFAULT 'demo',
    goal TEXT NOT NULL DEFAULT '',
    created REAL NOT NULL,
    updated REAL NOT NULL,
    runs INTEGER NOT NULL DEFAULT 0,
    fails INTEGER NOT NULL DEFAULT 0,
    last_run REAL,
    last_error TEXT NOT NULL DEFAULT '',
    seconds REAL NOT NULL DEFAULT 0
)"""
_db_lock = threading.Lock()


def _conn() -> sqlite3.Connection:
    c = sqlite3.connect(DB_PATH, timeout=5)
    c.row_factory = sqlite3.Row
    c.execute(_SCHEMA)
    return c


@dataclass
class Skill:
    id: int
    name: str
    description: str
    params: list[dict]
    steps: list[dict]
    source: str = "demo"
    goal: str = ""
    runs: int = 0
    fails: int = 0
    last_run: float | None = None
    last_error: str = ""
    seconds: float = 0.0
    created: float = 0.0

    def public(self) -> dict:
        return {
            "id": self.id,
            "name": self.name,
            "description": self.description,
            "params": self.params,
            "source": self.source,
            "steps": [describe_step(s) for s in self.steps],
            "runs": self.runs,
            "fails": self.fails,
            "last_error": self.last_error,
            "seconds": round(self.seconds, 1),
            "when": time.strftime("%d %b", time.localtime(self.created)) if self.created else "",
        }


def _row(r: sqlite3.Row) -> Skill:
    return Skill(
        r["id"],
        r["name"],
        r["description"],
        json.loads(r["params"] or "[]"),
        json.loads(r["steps"] or "[]"),
        r["source"],
        r["goal"],
        r["runs"],
        r["fails"],
        r["last_run"],
        r["last_error"],
        r["seconds"],
        r["created"],
    )


def clean_name(name: str) -> str:
    n = " ".join(_NAME_RE.sub(" ", name or "").split()).strip().lower()
    return n[:60]


def all_skills() -> list[Skill]:
    with _db_lock, _conn() as c:
        return [_row(r) for r in c.execute("SELECT * FROM skills ORDER BY COALESCE(last_run, created) DESC")]


def find(name_or_id: str | int) -> Skill | None:
    if isinstance(name_or_id, int) or (isinstance(name_or_id, str) and name_or_id.strip().isdigit()):
        with _db_lock, _conn() as c:
            r = c.execute("SELECT * FROM skills WHERE id = ?", (int(name_or_id),)).fetchone()
        return _row(r) if r else None
    want = clean_name(str(name_or_id))
    if not want:
        return None
    skills = all_skills()
    for s in skills:
        if s.name == want:
            return s
    best, score = None, 0.0
    for s in skills:
        sc = SequenceMatcher(None, want, s.name).ratio()
        if want in s.name or s.name in want:
            sc = max(sc, 0.85)
        if sc > score:
            best, score = s, sc
    return best if score >= 0.72 else None


def _check_steps(steps: list[dict]) -> list[dict]:
    if not isinstance(steps, list) or not steps:
        raise SkillError("A skill needs at least one step.")
    if len(steps) > MAX_STEPS:
        raise SkillError(f"That is more than {MAX_STEPS} steps; record a shorter task.")
    out = []
    for s in steps:
        if not isinstance(s, dict) or s.get("kind") not in STEP_KINDS:
            raise SkillError(f"Unknown step: {s!r:.80}")
        if s["kind"] == "type" and security.redact(str(s.get("text", ""))) != str(s.get("text", "")):
            s = {"kind": "secret"}  # typed something that looks like a password or key: never stored
        if s["kind"] == "tool":
            blob = json.dumps(s.get("args", {}), default=str)
            if security.redact(blob) != blob:
                raise SkillError("One step carries what looks like a password or key; skills never store those.")
        out.append(s)
    return out


def _check_params(params: list[dict]) -> list[dict]:
    out, seen = [], set()
    for p in params or []:
        if not isinstance(p, dict):
            continue
        n = re.sub(r"[^a-z0-9_]", "_", str(p.get("name", "")).strip().lower())[:30].strip("_")
        if not n or not n[0].isalpha() or n in seen:
            continue
        seen.add(n)
        out.append({"name": n, "example": str(p.get("example", ""))[:200], "about": str(p.get("about", ""))[:120]})
    return out[:8]


def save(
    name: str,
    steps: list[dict],
    description: str = "",
    params: list[dict] | None = None,
    source: str = "demo",
    goal: str = "",
    replace: bool = True,
) -> Skill:
    n = clean_name(name)
    if not n:
        raise SkillError("Give the skill a name, like 'weekly report'.")
    steps = _check_steps(steps)
    params = _check_params(params or [])
    now = time.time()
    with _db_lock, _conn() as c:
        existing = c.execute("SELECT id FROM skills WHERE name = ?", (n,)).fetchone()
        if existing and not replace:
            raise SkillError(f"There is already a skill called '{n}'.")
        if not existing and c.execute("SELECT COUNT(*) FROM skills").fetchone()[0] >= MAX_SKILLS:
            raise SkillError(f"You have {MAX_SKILLS} skills already; delete some first.")
        values = (description[:300], json.dumps(params), json.dumps(steps), source, goal[:300], now)
        if existing:
            c.execute(
                "UPDATE skills SET description=?, params=?, steps=?, source=?, goal=?, updated=?, fails=0, "
                "last_error='' WHERE id=?",
                (*values, existing["id"]),
            )
            sid = existing["id"]
        else:
            cur = c.execute(
                "INSERT INTO skills (description, params, steps, source, goal, updated, name, created) "
                "VALUES (?,?,?,?,?,?,?,?)",
                (*values, n, now),
            )
            sid = cur.lastrowid
    skill = find(int(sid))
    assert skill is not None
    return skill


def delete(name_or_id: str | int) -> bool:
    s = find(name_or_id)
    if not s:
        return False
    with _db_lock, _conn() as c:
        c.execute("DELETE FROM skills WHERE id = ?", (s.id,))
    return True


def rename(name_or_id: str | int, new_name: str) -> Skill | None:
    s = find(name_or_id)
    n = clean_name(new_name)
    if not s or not n:
        return None
    with _db_lock, _conn() as c:
        if c.execute("SELECT 1 FROM skills WHERE name = ? AND id != ?", (n, s.id)).fetchone():
            raise SkillError(f"There is already a skill called '{n}'.")
        c.execute("UPDATE skills SET name = ?, updated = ? WHERE id = ?", (n, time.time(), s.id))
    return find(s.id)


def _mark_run(skill_id: int, ok: bool, error: str, seconds: float) -> None:
    with _db_lock, _conn() as c:
        c.execute(
            "UPDATE skills SET runs = runs + 1, fails = fails + ?, last_run = ?, last_error = ?, "
            "seconds = CASE WHEN ? THEN ? ELSE seconds END WHERE id = ?",
            (0 if ok else 1, time.time(), "" if ok else error[:300], ok, seconds, skill_id),
        )


def public_list() -> list[dict]:
    return [s.public() for s in all_skills()]


def prompt_block() -> str:
    """The skills the model may call with run_skill. Short: names, what they do, what they need."""
    try:
        skills = all_skills()[:25]
    except Exception:
        return ""
    if not skills:
        return (
            "SKILLS\n- The user can teach you a task by doing it once: on 'watch me' / 'let me show you' call "
            "start_recording. After a task you did, 'save that as a skill' -> save_last_task_as_skill."
        )
    lines = [
        "SKILLS (tasks the user taught you; run_skill replays one in seconds without you clicking step by step. "
        "When a request matches one, call run_skill with its name and params instead of doing it yourself. "
        "If it stops partway, finish the remaining steps yourself.)"
    ]
    for s in skills:
        ps = ", ".join(p["name"] for p in s.params)
        lines.append(f"- {s.name}{f' (needs: {ps})' if ps else ''}: {s.description or s.goal or 'no description'}")
    lines.append("- 'watch me' -> start_recording. 'save that as a skill' -> save_last_task_as_skill.")
    return "\n".join(lines)


# ------------------------------------------------------------------ describing steps


def _app_label(app: str) -> str:
    try:
        from . import activity

        return activity.friendly(app or "")
    except Exception:
        return app or "the app"


def describe_step(s: dict) -> str:
    k = s.get("kind")
    if k == "open":
        return f"Open {_app_label(s.get('app', ''))}"
    if k == "click":
        what = f"'{s['name']}'" if s.get("name") else "a spot"
        kind = f" {s['ctype'].lower()}" if s.get("ctype") and s.get("name") else ""
        verb = "Double-click" if s.get("double") else ("Right-click" if s.get("button") == "right" else "Click")
        return f"{verb} {what}{kind} in {_app_label(s.get('app', ''))}"
    if k == "type":
        t = str(s.get("text", ""))
        return f'Type "{t[:60]}{"..." if len(t) > 60 else ""}"'
    if k == "keys":
        return "Press " + "+".join(s.get("keys", []))
    if k == "scroll":
        return f"Scroll {'down' if int(s.get('amount', 0)) < 0 else 'up'}"
    if k == "drag":
        return "Drag"
    if k == "wait":
        return f"Wait {s.get('seconds', 1)}s"
    if k == "tool":
        args = ", ".join(f"{a}={str(v)[:40]}" for a, v in (s.get("args") or {}).items())
        return f"{s.get('tool')}({args})"
    if k == "secret":
        return "You type your password (never recorded)"
    return str(k)


# ------------------------------------------------------------------ parameters


def params_in(skill: Skill) -> list[str]:
    return [p["name"] for p in skill.params]


def fill(value: Any, values: dict[str, str]) -> Any:
    """Put parameter values into a step's text. Only {known_param} is replaced; other braces stay as typed."""
    if isinstance(value, str):
        return _PARAM_RE.sub(lambda m: str(values[m.group(1)]) if m.group(1) in values else m.group(0), value)
    if isinstance(value, list):
        return [fill(v, values) for v in value]
    if isinstance(value, dict):
        return {k: fill(v, values) for k, v in value.items()}
    return value


def resolve_params(skill: Skill, given: dict | None) -> dict[str, str]:
    given = {str(k).lower(): ("" if v is None else str(v)) for k, v in (given or {}).items()}
    values: dict[str, str] = {}
    missing = []
    for p in skill.params:
        if given.get(p["name"], "") != "":
            values[p["name"]] = given[p["name"]]
        elif p.get("example"):
            values[p["name"]] = p["example"]  # the value used when it was taught
        else:
            missing.append(p["name"])
    if missing:
        raise SkillError(f"The skill '{skill.name}' needs: {', '.join(missing)}.")
    return values


def templatize(steps: list[dict], params: list[dict]) -> list[dict]:
    """Replace each parameter's example value in typed text and tool arguments with {name}."""
    pairs = sorted(
        ((p["name"], p["example"]) for p in params if len(p.get("example", "")) >= 2), key=lambda x: -len(x[1])
    )
    if not pairs:
        return steps

    def sub(text: str) -> str:
        for name, ex in pairs:
            text = re.sub(re.escape(ex), "{" + name + "}", text, flags=re.I)
        return text

    out = []
    for s in steps:
        s = dict(s)
        if s.get("kind") == "type":
            s["text"] = sub(str(s.get("text", "")))
        elif s.get("kind") == "tool":
            s["args"] = {k: sub(v) if isinstance(v, str) else v for k, v in (s.get("args") or {}).items()}
        out.append(s)
    return out


_GENERALIZE_SYSTEM = """You name a recorded computer task and find its parameters.
You get the steps someone did. Reply with ONLY a JSON object:
{"name": "2-4 lowercase words", "description": "one short sentence of what it does",
 "params": [{"name": "snake_case", "example": "the exact value typed in the steps", "about": "what it is"}]}
A parameter is a value that would change next time (a person's name, an email, an amount, a date, a search term,
a file name). Copy "example" EXACTLY from a typed text or argument in the steps. Fixed words like menu names,
greetings or the app's own fields are NOT parameters. At most 5 parameters. No parameters is fine."""


def generalize(brain, steps: list[dict], goal: str = "", name: str = "") -> dict:
    """One model call: a name, a description and the parameters. Falls back to plain defaults offline."""
    texts = [describe_step(s) for s in steps][:60]
    fallback = {"name": clean_name(name) or clean_name(goal)[:40] or "my task", "description": goal[:200], "params": []}
    if brain is None:
        return fallback
    ask = (
        (f"The user's request was: {goal[:300]}\n" if goal else "")
        + "Steps:\n"
        + "\n".join(f"{i}. {t}" for i, t in enumerate(texts, 1))
    )
    try:
        turn = brain.complete(_GENERALIZE_SYSTEM, [{"role": "user", "text": ask}], [])
        raw = (turn.text or "").strip()
        m = re.search(r"\{.*\}", raw, re.S)
        data = json.loads(m.group(0)) if m else {}
    except Exception:
        logger.debug("couldn't generalize a skill", exc_info=True)
        return fallback
    blob = "\n".join(
        str(s.get("text", "")) if s.get("kind") == "type" else json.dumps(s.get("args", {}), default=str)
        for s in steps
        if s.get("kind") in ("type", "tool")
    ).lower()
    params = [
        p for p in _check_params(data.get("params") or []) if p["example"] and p["example"].lower() in blob
    ]  # a value the model invented, not one actually typed, is dropped
    return {
        "name": clean_name(name) or clean_name(str(data.get("name", ""))) or fallback["name"],
        "description": str(data.get("description", "") or goal)[:200],
        "params": params,
    }


# ------------------------------------------------------------------ SHOW ME ONCE: demo events -> steps


def _rel(x: int, y: int, rect) -> list[float] | None:
    """Where a point is in a window, as fractions (grounding owns the maths; outside the window is not clamped)."""
    from . import grounding

    return grounding.physical_to_window(x, y, rect)


def _abs(rel, rect) -> tuple[int, int]:
    from . import grounding

    return grounding.window_to_physical(rel, rect)


def _too_big(el_rect, win_rect) -> bool:
    """A 'control' covering a big part of the window (a web page, an editor pane) says nothing about WHAT was
    clicked inside it: such clicks are kept as a position in the window instead."""
    if not el_rect or not win_rect:
        return False
    ew, eh = el_rect[2] - el_rect[0], el_rect[3] - el_rect[1]
    ww, wh = win_rect[2] - win_rect[0], win_rect[3] - win_rect[1]
    return ww > 0 and wh > 0 and ew * eh > 0.25 * ww * wh


def _is_shell(win: dict) -> bool:
    return (win.get("app", "").lower() in SHELL_APPS) or (win.get("cls", "") in SHELL_CLASSES)


def compile_demo(events: list[dict]) -> list[dict]:
    """Turn what the recorder heard into replayable steps.

    - Clicks on the taskbar / Start menu, and typing into Start search, become one 'open <app>' step for the
      app that came up next.
    - Characters typed in a row become one 'type' step (Backspace edits it, as it did on screen).
    - Moving to another app inserts an 'open' (focus, or launch if it is not running) step.
    """
    steps: list[dict] = []
    buf: list[str] = []
    current_app = ""
    last_t: float | None = None

    def flush():
        if buf:
            steps.append({"kind": "type", "text": "".join(buf)})
            buf.clear()

    for ev in events:
        win = ev.get("win") or {}
        app = (win.get("app") or "").lower()
        if _is_shell(win):
            flush()
            continue
        t = float(ev.get("t", 0))
        if app and app != current_app:
            flush()
            steps.append({"kind": "open", "app": app, "exe": win.get("exe", ""), "title": win.get("title", "")[:120]})
            current_app = app
        elif last_t is not None and t - last_t > 2.5 and ev.get("type") in ("char", "key") and not buf:
            steps.append({"kind": "wait", "seconds": round(min(3.0, t - last_t), 1)})
        last_t = t
        kind = ev.get("type")
        if kind == "char":
            if ev.get("secret"):
                flush()
                if not steps or steps[-1].get("kind") != "secret":
                    steps.append({"kind": "secret"})
                continue
            buf.append(str(ev.get("ch", "")))
        elif kind == "key":
            keys = [str(k) for k in ev.get("keys", [])]
            if keys == ["backspace"] and buf:
                buf.pop()
                continue
            if steps and steps[-1].get("kind") == "secret" and keys == ["enter"] and not buf:
                steps.append({"kind": "keys", "keys": keys})
                continue
            flush()
            if keys:
                steps.append({"kind": "keys", "keys": keys})
        elif kind == "click":
            flush()
            el = ev.get("el") or {}
            if _too_big(el.get("rect"), win.get("rect")):
                el = {}
            step = {
                "kind": "click",
                "app": app,
                "title": win.get("title", "")[:120],
                "name": el.get("name", ""),
                "ctype": el.get("ctype", ""),
                "aid": el.get("aid", ""),
                "rel": _rel(int(ev.get("x", 0)), int(ev.get("y", 0)), win.get("rect")),
                "button": ev.get("button", "left"),
                "double": bool(ev.get("double")),
            }
            if el.get("rect"):
                step["el_rel"] = _rel(*_center(el["rect"]), win.get("rect"))
            steps.append(step)
        elif kind == "scroll":
            flush()
            amount = int(ev.get("dy", 0))
            if steps and steps[-1].get("kind") == "scroll" and (steps[-1]["amount"] < 0) == (amount < 0):
                steps[-1]["amount"] += amount
            elif amount:
                steps.append(
                    {"kind": "scroll", "amount": amount, "rel": _rel(ev.get("x", 0), ev.get("y", 0), win.get("rect"))}
                )
    flush()
    # An 'open' straight followed by another 'open' (passing through an app without doing anything) is noise.
    out: list[dict] = []
    for s in steps:
        if out and out[-1]["kind"] == "open" and s["kind"] == "open":
            out[-1] = s
            continue
        out.append(s)
    while out and out[-1]["kind"] in ("open", "wait"):
        out.pop()
    return out


def _center(rect) -> tuple[int, int]:
    return (rect[0] + rect[2]) // 2, (rect[1] + rect[3]) // 2


# ------------------------------------------------------------------ INSTANT REPLAY: an agent run -> steps


@dataclass
class _Trace:
    goal: str
    steps: list[dict] = field(default_factory=list)
    started: float = field(default_factory=time.time)


_traces: dict[int, _Trace] = {}
_last_trace: dict[str, Any] = {}
_trace_lock = threading.Lock()


def trace_begin(run_id: int, goal: str) -> None:
    with _trace_lock:
        _traces[run_id] = _Trace(goal)
        while len(_traces) > 8:
            _traces.pop(next(iter(_traces)))


def _window_now() -> dict:
    try:
        from . import winapi

        fg = winapi.foreground()
        if fg:
            return {"app": fg.name.lower(), "exe": fg.exe, "title": fg.title[:120], "rect": fg.rect}
    except Exception:
        pass
    return {}


def trace_step(run_id: int | None, tool: Any, args: dict) -> dict | None:
    try:
        return _trace_step(run_id, tool, args)
    except Exception:  # tracing must never get in the way of the tool itself
        logger.debug("trace_step failed", exc_info=True)
        return None


def _trace_step(run_id: int | None, tool: Any, args: dict) -> dict | None:
    """Called right BEFORE a tool runs in an agent run: what that call would be as a replayable step.

    Must run before the tool, because a numbered control [7] only means something on the screenshot the model
    just saw; afterwards the numbers change. Returns the pending step(s); trace_done() keeps them if the call worked.
    """
    if run_id is None or run_id not in _traces:
        return None
    name = getattr(tool, "name", "")
    if name in _NOT_STEPS or name == "run_skill":
        return {"steps": [], "skip": True} if name != "run_skill" else _skill_as_steps(args)
    try:
        steps = _call_to_steps(tool, args)
    except Exception:
        logger.debug("couldn't trace %s", name, exc_info=True)
        steps = None
    if steps is None:
        return None
    return {"steps": steps}


def _skill_as_steps(args: dict) -> dict | None:
    s = find(str(args.get("name", "")))
    if not s:
        return None
    try:
        values = resolve_params(s, args.get("params") if isinstance(args.get("params"), dict) else {})
    except SkillError:
        return None
    return {"steps": [fill(st, values) for st in s.steps]}


def _call_to_steps(tool: Any, args: dict) -> list[dict] | None:
    name = tool.name
    if name in ("click_element", "click", "type_text"):
        from .tools import screen

        win = _window_now()
        el = None
        x = y = None
        if name == "click":
            frame = screen.STATE.get("frame")
            if frame is None:
                return None
            x, y = frame.to_screen(int(args.get("x", 0)), int(args.get("y", 0)))
            from . import uia

            el = uia.element_at(x, y)
        else:
            raw = args.get("id") if name == "click_element" else args.get("element_id")
            if raw is not None:
                el = next((e for e in screen.STATE.get("elements", []) if e.id == int(raw)), None)
                if el is None:
                    return None
                x, y = el.center
        out: list[dict] = []
        if el is not None and _too_big(el.rect, win.get("rect")):
            el = None  # clicked somewhere inside a page or pane: keep the position, not the pane's name
        if x is not None:
            seen = el is not None and el.control_type in ("SeenText", "SeenIcon")
            out.append(
                {
                    "kind": "click",
                    "app": win.get("app", ""),
                    "title": win.get("title", ""),
                    "name": (el.name if el and el.control_type != "SeenIcon" else ""),
                    "ctype": ("" if seen or not el else el.control_type),
                    "aid": (getattr(el, "aid", "") if el else ""),
                    "seen": bool(seen),
                    "rel": _rel(x, y, win.get("rect")),
                    "button": args.get("button", "left") if name != "type_text" else "left",
                    "double": bool(args.get("double")) if name != "type_text" else False,
                }
            )
        if name == "type_text":
            out.append({"kind": "type", "text": str(args.get("text", ""))})
            if args.get("press_enter"):
                out.append({"kind": "keys", "keys": ["enter"]})
        return out
    if name == "press_keys":
        from . import actuator

        return [{"kind": "keys", "keys": actuator.normalize_keys(args.get("keys", []))}]
    if name == "scroll":
        win = _window_now()
        return [{"kind": "scroll", "amount": int(args.get("amount", 0)) * 120, "rel": None, "app": win.get("app", "")}]
    if name == "wait":
        return [{"kind": "wait", "seconds": round(min(5.0, float(args.get("seconds", 1))), 1)}]
    if name == "drag":
        from .tools import screen

        frame = screen.STATE.get("frame")
        win = _window_now()
        if frame is None or not win.get("rect"):
            return None
        a = frame.to_screen(int(args["x1"]), int(args["y1"]))
        b = frame.to_screen(int(args["x2"]), int(args["y2"]))
        return [{"kind": "drag", "app": win.get("app", ""), "from": _rel(*a, win["rect"]), "to": _rel(*b, win["rect"])}]
    if getattr(tool, "ui_thread", False):
        return None  # some other screen tool we don't know how to repeat: leave it out
    if not (getattr(tool, "mutates", False) or name in _ACTION_TOOLS):
        return []  # a look-up: what it found was for the model, a replay doesn't need it
    return [{"kind": "tool", "tool": name, "args": dict(args)}]


def trace_done(run_id: int | None, pending: dict | None, ok: bool) -> None:
    if run_id is None or not pending or not ok or pending.get("skip"):
        return
    with _trace_lock:
        tr = _traces.get(run_id)
        if tr is not None and len(tr.steps) < MAX_STEPS:
            tr.steps.extend(pending.get("steps", []))


def trace_end(run_id: int, status: str, keep: bool = True) -> list[dict]:
    """The run ended. A completed run that did something becomes 'the last task' you can save as a skill.

    Returns the run's replayable steps (the compiler logs them), kept as the last task or not.
    """
    with _trace_lock:
        tr = _traces.pop(run_id, None)
    if tr is None:
        return []
    steps = list(tr.steps)
    while steps and steps[0].get("kind") == "wait":
        steps.pop(0)
    while steps and steps[-1].get("kind") == "wait":
        steps.pop()
    if not keep or status != "completed" or not steps:
        return steps
    _last_trace.clear()
    _last_trace.update({"goal": tr.goal, "steps": list(steps), "at": time.time()})
    return steps


def last_task() -> dict:
    return dict(_last_trace)


def save_last_task(brain, name: str = "", description: str = "") -> Skill:
    lt = last_task()
    if not lt or not lt.get("steps"):
        raise SkillError(
            "There's no finished task to save yet. Ask me to do something on the PC first, then say 'save that as a skill'."
        )
    steps = lt["steps"]
    info = generalize(brain, steps, lt.get("goal", ""), name)
    skill = save(
        info["name"],
        templatize(steps, info["params"]),
        description or info["description"],
        info["params"],
        source="run",
        goal=lt.get("goal", ""),
    )
    return skill


def save_demo(brain, events: list[dict], name: str = "", goal: str = "") -> Skill:
    steps = compile_demo(events)
    if not any(s["kind"] in ("click", "type", "keys", "scroll") for s in steps):
        raise SkillError(
            "I didn't catch any clicks or typing to learn from. Try again, and press Ctrl+Alt+R when done."
        )
    info = generalize(brain, steps, goal, name)
    return save(info["name"], templatize(steps, info["params"]), info["description"], info["params"], "demo", goal)


# ------------------------------------------------------------------ approval


def approval_reason(skill: Skill, values: dict[str, str]) -> str | None:
    """The reason to ask before running, built from every tool step's own approval rule (with the real values).
    A step that must always ask makes the whole skill always ask."""
    from . import autonomy
    from .tools import load_all

    registry = load_all()
    reasons: list[str] = []
    hard = False
    for st in skill.steps:
        if st.get("kind") != "tool":
            continue
        tool = registry.get(str(st.get("tool")))
        if tool is None:
            continue
        try:
            r = tool.confirmation_reason(fill(st.get("args") or {}, values))
        except Exception:
            r = autonomy.HardConfirm(f"Run {tool.name}?")
        if r:
            hard = hard or isinstance(r, autonomy.HardConfirm)
            reasons.append(f"{describe_step(fill(st, values))}: {r}")
    if not reasons:
        return None
    text = f"The skill '{skill.name}' will: " + "; ".join(reasons[:6])
    return autonomy.HardConfirm(text) if hard else text


# ------------------------------------------------------------------ replay


@dataclass
class Outcome:
    ok: bool
    done: int
    total: int
    text: str
    failed_step: int | None = None  # 1-based
    seconds: float = 0.0


_cancel = threading.Event()


def cancel() -> None:
    """Stop a running replay at the next step (the Stop button / 'stop')."""
    _cancel.set()


class Player:
    """Plays steps on the real desktop. Every OS call goes through a small seam so tests can drive it."""

    def __init__(self, desk: Any | None = None, run_tool: Callable[[str, dict], Any] | None = None):
        self.desk = desk or Desktop()
        self.run_tool = run_tool or _run_registry_tool

    def play(self, skill: Skill, values: dict[str, str], start: int = 1) -> Outcome:
        _cancel.clear()
        t0 = time.monotonic()
        steps = [fill(s, values) for s in skill.steps]
        total = len(steps)
        start = max(1, min(int(start or 1), total))
        app = ""
        for s in steps[: start - 1]:  # resuming: the app the skipped steps were in is still the one to use
            if s.get("app"):
                app = s["app"]
        for i in range(start - 1, total):
            if _cancel.is_set():
                return Outcome(False, i, total, f"Stopped at step {i + 1} of {total} because you said stop.", i + 1)
            st = steps[i]
            try:
                err = self._step(st, app)
            except Exception as e:  # noqa: BLE001 - a step crashing must report, not kill the agent
                from .actuator import UserAbort

                if isinstance(e, UserAbort):
                    raise
                logger.exception("skill step failed")
                err = f"{type(e).__name__}: {e}"
            if st.get("app"):
                app = st["app"]
            if err:
                left = [f"{n}. {describe_step(s)}" for n, s in enumerate(steps[i:], i + 1)][:12]
                text = (
                    f"Skill '{skill.name}' stopped at step {i + 1} of {total} ({describe_step(st)}): {err}\n"
                    f"Steps {1}-{i} were done. Still to do:\n" + "\n".join(left)
                )
                if st.get("kind") == "secret":
                    text += (
                        f"\nWhen they've typed it, continue with run_skill(name='{skill.name}', start_step={i + 2})."
                    )
                secs = time.monotonic() - t0
                _mark_run(skill.id, False, err, secs)
                return Outcome(False, i, total, text, i + 1, secs)
        secs = time.monotonic() - t0
        _mark_run(skill.id, True, "", secs)
        return Outcome(True, total, total, f"Ran the skill '{skill.name}': {total} steps in {secs:.1f}s.", None, secs)

    # each returns an error string, or "" when the step worked
    def _step(self, st: dict, app: str) -> str:
        k = st["kind"]
        d = self.desk
        if k == "open":
            return d.open_app(st.get("app", ""), st.get("exe", ""), st.get("title", ""))
        if k == "secret":
            return "this is where the password goes, and I never record passwords. Please type it yourself."
        if k == "wait":
            d.sleep(max(0.1, min(float(st.get("seconds", 1)), 15)))
            return ""
        if k == "tool":
            res = self.run_tool(str(st.get("tool")), dict(st.get("args") or {}))
            if not getattr(res, "ok", True):
                return str(getattr(res, "text", "the tool failed"))[:300]
            return ""
        target_app = st.get("app") or app
        if target_app and k in ("click", "scroll", "drag"):
            err = d.ensure_front(target_app, st.get("title", ""))
            if err:
                return err
        if k == "click":
            point = d.find_target(st, FIND_TIMEOUT)
            if point is None:
                label = f"'{st['name']}'" if st.get("name") else "the spot it clicked"
                return f"I couldn't find {label} on screen"
            d.click(*point, button=st.get("button", "left"), double=bool(st.get("double")))
            d.sleep(0.25)
            return ""
        if k == "type":
            d.type_text(str(st.get("text", "")))
            return ""
        if k == "keys":
            d.keys([str(x) for x in st.get("keys", [])])
            d.sleep(0.15)
            return ""
        if k == "scroll":
            d.scroll(int(st.get("amount", 0)), st.get("rel"))
            return ""
        if k == "drag":
            return d.drag(st.get("from"), st.get("to"))
        return f"unknown step {k}"


def _run_registry_tool(name: str, args: dict) -> Any:
    """A tool step: the real tool, with an undo snapshot like any agent call."""
    from . import undo
    from .tools import ToolResult, load_all

    tool = load_all().get(name)
    if tool is None:
        return ToolResult(f"the tool {name} isn't available now", ok=False)
    pending = undo.before(tool.name, tool.source, args, tool.mutates)
    res = tool.run(args)
    try:
        undo.commit(pending, current_run(), args, res.ok, res.text, res.undo)
    except Exception:
        logger.debug("undo journal failed for a skill step", exc_info=True)
    return res


_run_ctx = threading.local()


def current_run() -> int | None:
    return getattr(_run_ctx, "run_id", None)


def set_current_run(run_id: int | None) -> None:
    _run_ctx.run_id = run_id


def _score(cand: Any, st: dict, rect) -> float:
    """How well an on-screen control matches the recorded one (higher is better, 0 = not it)."""
    want = (st.get("name") or "").strip().lower()
    name = (getattr(cand, "name", "") or "").strip().lower()
    score = 0.0
    aid = st.get("aid") or ""
    if aid and getattr(cand, "aid", "") == aid:
        score += 5
    if want:
        if name == want:
            score += 4
        else:
            r = SequenceMatcher(None, want, name).ratio() if name else 0
            if r >= 0.8:
                score += 2.5 * r
            elif not (aid and getattr(cand, "aid", "") == aid):
                return 0.0
    elif not aid:
        return 0.0
    if st.get("ctype") and getattr(cand, "control_type", "") == st["ctype"]:
        score += 1
    want_rel = st.get("el_rel") or st.get("rel")
    if want_rel and rect:
        got = _rel(*cand.center, rect)
        if got:
            dist = abs(got[0] - want_rel[0]) + abs(got[1] - want_rel[1])
            score += max(0.0, 1.0 - dist)  # nearer the recorded place breaks ties between same-named controls
    return score


class Desktop:
    """The real Windows desktop, through Zuvo's existing modules."""

    def sleep(self, s: float) -> None:
        end = time.monotonic() + s
        while not _cancel.is_set():
            left = end - time.monotonic()
            if left <= 0:
                return
            time.sleep(min(0.1, left))

    def _windows(self, app: str) -> list:
        from . import winapi

        return [w for w in winapi.top_windows() if w.name.lower() == app.lower()]

    def _pick(self, wins: list, title: str):
        if not wins:
            return None
        if not title:
            return wins[0]
        return max(wins, key=lambda w: SequenceMatcher(None, title.lower(), w.title.lower()).ratio())

    def open_app(self, app: str, exe: str, title: str) -> str:
        from . import winapi

        fg = winapi.foreground()
        if fg and fg.name.lower() == app.lower():
            return ""
        win = self._pick(self._windows(app), title)
        if win:
            winapi.focus(win.hwnd)
            return ""
        launched = False
        if exe and Path(exe).exists() and app.lower() not in UWP_HOSTS:
            import subprocess

            try:
                subprocess.Popen([exe])  # noqa: S603 - the exe the user themselves had open when teaching
                launched = True
            except OSError:
                launched = False
        if not launched:
            res = _run_registry_tool("open_app", {"name": _app_label(app) if app else Path(exe).stem})
            if not getattr(res, "ok", False):
                return f"I couldn't open {_app_label(app)}"
        deadline = time.monotonic() + OPEN_TIMEOUT
        while time.monotonic() < deadline and not _cancel.is_set():
            win = self._pick(self._windows(app), title)
            if win:
                winapi.focus(win.hwnd)
                self.sleep(0.6)
                return ""
            self.sleep(0.4)
        return f"{_app_label(app)} didn't open within {int(OPEN_TIMEOUT)} seconds"

    def ensure_front(self, app: str, title: str) -> str:
        from . import winapi

        fg = winapi.foreground()
        if fg and fg.name.lower() == app.lower():
            return ""
        win = self._pick(self._windows(app), title)
        if not win:
            return f"{_app_label(app)} isn't open"
        winapi.focus(win.hwnd)
        self.sleep(0.3)
        return ""

    def _rect(self):
        from . import winapi

        fg = winapi.foreground()
        return fg.rect if fg else None

    def find_target(self, st: dict, timeout: float) -> tuple[int, int] | None:
        from . import uia

        rect = self._rect()
        if not st.get("name") and not st.get("aid"):
            rel = st.get("rel")
            if rel and rect:  # an unnamed spot (a canvas, a cell): the same place in the window
                return _abs(rel, rect)
            return None
        started = time.monotonic()
        deadline = started + timeout
        tried_pixels = False
        while not _cancel.is_set():
            rect = self._rect()
            quick = self._at_recorded_spot(st, rect)
            if quick:
                return quick
            if not st.get("seen"):
                scored = [(c, _score(c, st, rect)) for c in uia.interactive_elements(max_elements=250, time_budget=2.0)]
                scored = [x for x in scored if x[1] > 0]
                if scored:
                    return max(scored, key=lambda x: x[1])[0].center
            # Text read from the pixels: every round for a target that was found that way, once (after waiting a
            # while for the control to show up) for one that had a real control when it was taught.
            late = time.monotonic() - started > timeout / 2
            if st.get("name") and (st.get("seen") or (late and not tried_pixels)):
                tried_pixels = True
                hit = self._find_text(st["name"], rect, st.get("rel"))
                if hit:
                    return hit
            if time.monotonic() > deadline:
                return None
            self.sleep(0.5)
        return None

    def _at_recorded_spot(self, st: dict, rect) -> tuple[int, int] | None:
        """Fast path: is the same control still where it was? (Also finds controls that aren't in the usual
        clickable list, like a label or an image.)"""
        from . import uia

        rel = st.get("el_rel") or st.get("rel")
        if not rel or not rect or st.get("seen"):
            return None
        x, y = _abs(rel, rect)
        el = uia.element_at(x, y)
        if el is None:
            return None
        if st.get("aid") and el.aid == st["aid"]:
            return x, y
        want = (st.get("name") or "").strip().lower()
        got = (el.name or "").strip().lower()
        same_name = bool(want and got and (got == want or SequenceMatcher(None, want, got).ratio() >= 0.9))
        if same_name and (not st.get("ctype") or el.control_type == st["ctype"]):
            return x, y
        return None

    def _find_text(self, text: str, rect, rel) -> tuple[int, int] | None:
        """Apps with no accessible controls: read the window's pixels and click the matching words."""
        try:
            from . import capture, pixel_eyes

            frame = capture.grab()
            if frame.full is None or not rect:
                return None
            ox, oy = frame.offset
            crop = frame.full.crop((rect[0] - ox, rect[1] - oy, rect[2] - ox, rect[3] - oy))
            boxes = pixel_eyes.group_words(pixel_eyes.ocr(crop))
        except Exception:
            logger.debug("pixel search failed", exc_info=True)
            return None
        want = text.strip().lower()
        best, best_score = None, 0.0
        for b in boxes:
            r = SequenceMatcher(None, want, b.text.strip().lower()).ratio()
            if r < 0.8:
                continue
            cx, cy = (b.rect[0] + b.rect[2]) // 2 + rect[0], (b.rect[1] + b.rect[3]) // 2 + rect[1]
            if rel:
                got = _rel(cx, cy, rect) or [0, 0]
                r += max(0.0, 0.5 - (abs(got[0] - rel[0]) + abs(got[1] - rel[1])))
            if r > best_score:
                best, best_score = (cx, cy), r
        return best

    def click(self, x: int, y: int, button: str = "left", double: bool = False) -> None:
        from . import actuator

        actuator.click(x, y, button=button, clicks=2 if double else 1)

    def type_text(self, text: str) -> None:
        from . import actuator, cliphistory

        cliphistory.ignore(text)
        actuator.type_text(text)

    def keys(self, keys: list[str]) -> None:
        from . import actuator

        actuator.hotkey(keys)

    def scroll(self, amount: int, rel) -> None:
        from . import actuator

        rect = self._rect()
        if rel and rect:
            x, y = _abs(rel, rect)
            actuator.scroll(amount, x, y)
        else:
            actuator.scroll(amount)

    def drag(self, a, b) -> str:
        from . import actuator

        rect = self._rect()
        if not (a and b and rect):
            return "I don't know where to drag in this window"
        actuator.drag(*_abs(a, rect), *_abs(b, rect))
        return ""


def run(name: str, params: dict | None = None, start_step: int = 1, player: Player | None = None) -> Outcome:
    skill = find(name)
    if not skill:
        names = ", ".join(s.name for s in all_skills()[:10]) or "none yet"
        return Outcome(False, 0, 0, f"I don't have a skill called '{name}'. Skills: {names}.")
    try:
        values = resolve_params(skill, params)
    except SkillError as e:
        return Outcome(False, 0, len(skill.steps), str(e))
    return (player or Player()).play(skill, values, start_step)
