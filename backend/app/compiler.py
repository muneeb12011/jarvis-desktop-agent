"""
The compiler: Zuvo gets faster every time you use him.

Every finished request is logged as a run (goal, the tool steps it took, seconds, model calls). When the same kind
of request has worked COMPILE_AFTER times (the same tool steps, similar wording), the runs are compiled into a
script with no model in it:

- argument values that were the same every time become constants;
- values that changed are traced back to the words of each request, which turns the request into a pattern
  ("move {name} to the archive folder"), so a new request fills the script's slots by itself;
- if a changing value can't be traced to the request, nothing is compiled (a guess would be wrong one day).

A new script starts on trial: its first run is always rehearsed on shadow copies and judged by the independent
checker (proof_judge.py), however the proof setting is set. It is trusted (active) once a trial passes, and
turned off if one fails. Active scripts are routed before the model: the request runs in a second or two, and the
same input gives the same steps every time. Every step still goes through the agent's normal approvals, tool
policy, undo journal and action log.

Only tool steps are compiled (files, data entry, opening things). Screen clicks are learned with "Show me once"
(skills.py) instead.
"""

from __future__ import annotations

import json
import logging
import re
import sqlite3
import threading
import time
from pathlib import Path

from . import config

logger = logging.getLogger(__name__)

COMPILABLE = frozenset(
    {"write_file", "make_folder", "copy_path", "move_path", "rename_path", "organize_folder", "enter_rows", "check_data",
     "open_url", "open_path", "set_volume", "take_note", "set_timer", "set_reminder", "clipboard_write"}
)
MIN_SIMILARITY = 0.3
MAX_RUNS_KEPT = 2000
_lock = threading.Lock()
_STOP = {"the", "a", "an", "to", "my", "me", "please", "and", "of", "in", "into", "on", "for", "from", "it", "this", "that", "with", "zuvo", "jarvis", "can", "you"}

_SCHEMA = [
    """CREATE TABLE IF NOT EXISTS runs (
        id INTEGER PRIMARY KEY AUTOINCREMENT, ts REAL NOT NULL, goal TEXT NOT NULL, sig TEXT NOT NULL,
        steps TEXT NOT NULL, seconds REAL NOT NULL, model_calls INTEGER NOT NULL DEFAULT 0,
        route TEXT NOT NULL DEFAULT 'llm', ok INTEGER NOT NULL DEFAULT 1, compiled_id INTEGER)""",
    """CREATE TABLE IF NOT EXISTS compiled (
        id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL, sig TEXT NOT NULL UNIQUE, pattern TEXT NOT NULL,
        steps TEXT NOT NULL, params TEXT NOT NULL, examples TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'trial',
        runs INTEGER NOT NULL DEFAULT 0, fails INTEGER NOT NULL DEFAULT 0, llm_s REAL NOT NULL DEFAULT 0,
        script_s REAL NOT NULL DEFAULT 0, last_error TEXT NOT NULL DEFAULT '', created REAL NOT NULL)""",
]


def _db_path() -> Path:
    return config.DATA_DIR / "compiler.db"


def _conn() -> sqlite3.Connection:
    c = sqlite3.connect(_db_path(), timeout=5)
    c.row_factory = sqlite3.Row
    for s in _SCHEMA:
        c.execute(s)
    return c


def compile_after() -> int:
    try:
        return max(2, int(getattr(config, "COMPILE_AFTER", 3)))
    except (TypeError, ValueError):
        return 3


def enabled() -> bool:
    return str(getattr(config, "COMPILER", "on")).lower() not in ("off", "0", "false", "no")


# ---------------------------------------------------------------------- runs

def signature(steps: list[dict]) -> str | None:
    """The shape of a run: which tools, in order, with which arguments. None if it can't be compiled."""
    parts = []
    for st in steps:
        if st.get("kind") != "tool" or st.get("tool") not in COMPILABLE:
            return None
        parts.append(f"{st['tool']}({','.join(sorted(k for k, v in (st.get('args') or {}).items() if v not in (None, '')))})")
    return " > ".join(parts) if parts else None


def _words(text: str) -> set[str]:
    return {w for w in re.findall(r"[\w.]+", (text or "").lower()) if w not in _STOP and len(w) > 1}


def similarity(a: str, b: str) -> float:
    wa, wb = _words(a), _words(b)
    return len(wa & wb) / len(wa | wb) if wa and wb else 0.0


def observe(goal: str, steps: list[dict], seconds: float, model_calls: int, ok: bool, route: str = "llm", compiled_id: int | None = None) -> dict | None:
    """Log a finished request; compile it once its kind has worked often enough. Returns a new compiled entry."""
    if not enabled():
        return None
    sig = signature(steps or [])
    if sig is None:
        return None
    with _lock, _conn() as c:
        c.execute(
            "INSERT INTO runs (ts, goal, sig, steps, seconds, model_calls, route, ok, compiled_id) VALUES (?,?,?,?,?,?,?,?,?)",
            (time.time(), goal[:600], sig, json.dumps(steps, default=str), round(seconds, 2), model_calls, route, int(ok), compiled_id),
        )
        c.execute("DELETE FROM runs WHERE id <= (SELECT MAX(id) FROM runs) - ?", (MAX_RUNS_KEPT,))
        if route != "llm" or not ok:
            return None
        if c.execute("SELECT 1 FROM compiled WHERE sig=?", (sig,)).fetchone():
            return None
        rows = c.execute("SELECT goal, steps, seconds FROM runs WHERE sig=? AND ok=1 AND route='llm' ORDER BY id DESC LIMIT 12", (sig,)).fetchall()
    similar = [r for r in rows if similarity(r["goal"], goal) >= MIN_SIMILARITY]
    if len(similar) < compile_after():
        return None
    runs = [{"goal": r["goal"], "steps": json.loads(r["steps"]), "seconds": r["seconds"]} for r in similar[: compile_after() + 2]]
    script = build(runs)
    if script is None:
        return None
    return save(script, sig)


# ---------------------------------------------------------------------- building a script

def _norm(s: str) -> str:
    return re.sub(r"\s+", " ", str(s).strip()).lower()


def _spans(goal: str) -> list[str]:
    """Candidate slot values from a request: every run of 1-6 words (longest first), and quoted text."""
    toks = re.findall(r"\S+", goal)
    out = [m.group(1) for m in re.finditer(r"[\"'“”‘’]([^\"'“”‘’]{1,120})[\"'“”‘’]", goal)]
    for n in range(min(6, len(toks)), 0, -1):
        for i in range(len(toks) - n + 1):
            out.append(" ".join(toks[i : i + n]).strip(".,!?;:\"'()"))
    return [s for s in out if s]


def _template(value: str, goal: str) -> tuple[str, list[str]]:
    """Replace every piece of `value` that is words from the request with a slot: ('{}/{}', [root, name])."""
    low = value.lower()
    taken: list[tuple[int, int]] = []
    for cand in _spans(goal):
        if len(cand) < 2 or not re.search(r"\w", cand):
            continue
        c = cand.lower()
        i = low.find(c)
        while i >= 0:
            j = i + len(c)
            edge_ok = (i == 0 or not low[i - 1].isalnum()) and (j == len(low) or not low[j].isalnum())
            if edge_ok and not any(a < j and i < b for a, b in taken):
                taken.append((i, j))
                break
            i = low.find(c, i + 1)
    taken.sort()
    out, last, slots = "", 0, []
    for a, b in taken:
        out += value[last:a].replace("{", "{{").replace("}", "}}") + "{}"
        slots.append(value[a:b])
        last = b
    out += value[last:].replace("{", "{{").replace("}", "}}")
    return out, slots


def _trace(values: list[str], goals: list[str]) -> tuple[str, list[list[str]]] | None:
    """The same template in every run, with slots filled by words from that run's own request."""
    shapes = [_template(v, g) for v, g in zip(values, goals, strict=True)]
    first = shapes[0][0].lower()
    if not shapes[0][1] or any(t.lower() != first or len(sl) != len(shapes[0][1]) for t, sl in shapes):
        return None
    return shapes[0][0], [sl for _, sl in shapes]


def _pattern(goal: str, slots: dict[str, str]) -> str | None:
    """'move report.pdf to archive' + {p1: report.pdf} -> ^move (?P<p1>.+?) to archive$ (loose on spaces/punctuation)."""
    text = _norm(goal).strip(".!?")
    placed: list[tuple[int, int, str]] = []
    for name, val in sorted(slots.items(), key=lambda kv: -len(kv[1])):
        v = _norm(val)
        i = text.find(v)
        while i >= 0 and any(a < i + len(v) and i < b for a, b, _ in placed):
            i = text.find(v, i + 1)
        if i < 0:
            return None
        placed.append((i, i + len(v), name))
    placed.sort()
    out, last = "", 0
    for a, b, name in placed:
        out += re.escape(text[last:a]).replace("\\ ", r"\s+") + f"(?P<{name}>.+?)"
        last = b
    out += re.escape(text[last:]).replace("\\ ", r"\s+")
    return "^" + out + r"[.!?]*$"


def build(runs: list[dict]) -> dict | None:
    """Turn several runs of the same shape into a script with slots, or None if it can't be done safely."""
    goals = [r["goal"] for r in runs]
    n_steps = len(runs[0]["steps"])
    if any(len(r["steps"]) != n_steps for r in runs):
        return None
    params: dict[str, str] = {}  # slot name -> example value (from the newest run)
    slot_of: dict[str, str] = {}  # lowercased traced text from the newest run -> slot name
    steps = []
    for i in range(n_steps):
        tool = runs[0]["steps"][i]["tool"]
        args0 = runs[0]["steps"][i].get("args") or {}
        targs: dict = {}
        for k, v0 in args0.items():
            vals = [r["steps"][i].get("args", {}).get(k) for r in runs]
            if all(v == v0 for v in vals):
                targs[k] = v0
                continue
            if not all(isinstance(v, str) for v in vals):
                return None
            found = _trace([str(v) for v in vals], goals)
            if found is None:
                return None  # changes between runs, but not in a way the requests explain
            template, per_run = found
            if tool in NO_SLOTS:
                return None  # arguments that run as code are never templated
            names = []
            for k_slot in range(len(per_run[0])):
                key = per_run[0][k_slot].lower()
                name = slot_of.get(key)
                if name is None:
                    name = f"p{sum(1 for x in params if not x.endswith('__all')) + 1}"
                    slot_of[key], params[name] = name, per_run[0][k_slot]
                    params[name + "__all"] = json.dumps([run_slots[k_slot] for run_slots in per_run])
                names.append("{" + name + "}")
            targs[k] = template.format(*names)
        steps.append({"kind": "tool", "tool": tool, "args": targs})
    examples = {k: v for k, v in params.items() if not k.endswith("__all")}
    pattern = _pattern(goals[0], examples)
    if pattern is None:
        return None
    rx = re.compile(pattern, re.I)
    for g in goals:  # the pattern must read every run's request back to that run's own values
        m = rx.match(_norm(g))
        if not m:
            return None
    for name in examples:
        all_vals = json.loads(params[name + "__all"])
        got = [rx.match(_norm(g)).group(name) for g in goals]  # type: ignore[union-attr]
        if [x.lower() for x in got] != [x.lower() for x in all_vals]:
            return None
    name = _norm(goals[0]).strip(".!?")
    for v in sorted(examples.values(), key=len, reverse=True):
        name = name.replace(_norm(v), "…")
    return {
        "name": name[:60] or "shortcut",
        "pattern": pattern,
        "steps": steps,
        "params": sorted(examples),
        "examples": goals[:5],
        "llm_s": round(sum(r.get("seconds", 0) for r in runs) / len(runs), 1),
    }


def save(script: dict, sig: str) -> dict:
    with _lock, _conn() as c:
        c.execute(
            "INSERT OR IGNORE INTO compiled (name, sig, pattern, steps, params, examples, status, llm_s, created) VALUES (?,?,?,?,?,?,?,?,?)",
            (script["name"], sig, script["pattern"], json.dumps(script["steps"]), json.dumps(script["params"]), json.dumps(script["examples"]), "trial", script["llm_s"], time.time()),
        )
        row = c.execute("SELECT * FROM compiled WHERE sig=?", (sig,)).fetchone()
    logger.info("compiled a script: %s (%s)", script["name"], script["pattern"])
    return _public(row)


# ---------------------------------------------------------------------- routing

def _fill(value, values: dict[str, str]):
    if isinstance(value, str):
        return re.sub(r"\{(p\d+)\}", lambda m: values.get(m.group(1), m.group(0)), value)
    return value


# ---------------------------------------------------------------------- slot validation (Phase 2)

MAX_SLOT_CHARS = 120
_SLOT = re.compile(r"\{(p\d+)\}")
_SHELL_META = re.compile(r"[;&|`$<>(){}\[\]^%!\r\n\x00]")
_CONTROL = re.compile(r"[\x00-\x1f\x7f\u200b-\u200f\u202a-\u202e\u2066-\u2069\ufeff]")
_RESERVED = re.compile(r"^(con|prn|aux|nul|com[0-9¹²³]|lpt[0-9¹²³]|conin\$|conout\$)(\..*)?$", re.I)
PATH_ARGS = ("path", "source", "destination", "root", "folder", "target", "save_to", "parent")
# Tools whose arguments are run as code. A slot in them is never filled (the request falls back to the model).
NO_SLOTS = frozenset({"run_powershell", "run_skill", "power", "download_file", "git_commit", "git_push", "git_pull", "git_branch"})


class SlotError(ValueError):
    pass


def check_slot(value: str) -> str:
    """Every slot value: short, printable, no shell metacharacters, no '..' (raises SlotError)."""
    if not isinstance(value, str) or not value.strip():
        raise SlotError("empty value")
    if len(value) > MAX_SLOT_CHARS:
        raise SlotError("value too long")
    if _CONTROL.search(value):
        raise SlotError("control or invisible characters")
    if _SHELL_META.search(value):
        raise SlotError("shell metacharacters")
    if re.search(r"(^|[\\/])\.\.([\\/]|$)", value) or value.strip() in (".", ".."):
        raise SlotError("path traversal")
    return value


def _schema_type(tool: str, key: str) -> str:
    try:
        from . import tools as _tools

        t = _tools.REGISTRY.get(tool)
        return str(((t.parameters or {}).get("properties") or {}).get(key, {}).get("type", "")) if t else ""
    except Exception:
        return ""


def _jail(template: str) -> str:
    """The folder a templated path must stay in: the constant text before the first slot, cut back to its last
    folder separator. '' when the path starts with a slot (then the slot can't be an absolute path)."""
    head = template.split("{p", 1)[0]
    cut = max(head.rfind("\\"), head.rfind("/"))
    return head[: cut + 1] if cut >= 0 else ""


def fill_step(tool: str, key: str, template, values: dict[str, str]):
    """One argument of a compiled step, filled and validated. Raises SlotError."""
    if not isinstance(template, str) or not _SLOT.search(template):
        return template
    if tool in NO_SLOTS:
        raise SlotError(f"{tool} never takes a slot")
    used = _SLOT.findall(template)
    for name in used:
        if name not in values:
            raise SlotError(f"slot {name} has no value")
        check_slot(values[name])
    filled = _fill(template, values)
    kind = _schema_type(tool, key)
    if kind in ("integer", "number"):
        if template.strip() != "{" + used[0] + "}" or not re.fullmatch(r"-?\d{1,9}(\.\d{1,6})?", filled.strip()):
            raise SlotError(f"{key} must be a number")
        return int(filled) if kind == "integer" and re.fullmatch(r"-?\d+", filled.strip()) else float(filled)
    if kind == "boolean":
        if filled.strip().lower() not in ("true", "false", "yes", "no"):
            raise SlotError(f"{key} must be yes or no")
        return filled.strip().lower() in ("true", "yes")
    if key in PATH_ARGS or key == "new_name":
        from .capabilities import inside

        for name in used:
            v = values[name]
            if re.search(r"^[A-Za-z]:|^[\\/]|^~|%[^%]+%|:", v) and not template.startswith("{" + name + "}"):
                raise SlotError("a slot inside a path can't be an absolute path, a variable or a stream")
            if _RESERVED.match(v.strip().split("\\")[-1].split("/")[-1]):
                raise SlotError("reserved Windows name")
            if key == "new_name" and re.search(r"[\\/]", v):
                raise SlotError("a new name can't contain a folder")
        jail = _jail(template)
        if jail and not inside(filled, (jail,)):
            raise SlotError("path leaves the folder the shortcut was made for")
        if not jail and re.search(r"[\\/]", template.split("{p", 1)[0]):
            raise SlotError("path template has no fixed folder")
    if key == "url":
        head = template.split("{p", 1)[0]
        if not re.match(r"https?://[^/?#]+[/?#]", head):
            # The slot could choose the site: only a plain http(s) address the user said themselves.
            if not re.fullmatch(r"https?://[\w.\-]+(/[\w\-./%]*)?", filled):
                raise SlotError("a slot can't choose the scheme or the site")
    return filled


def route(text: str) -> dict | None:
    """A compiled script that matches this request, with its steps filled in. None means: ask the model."""
    if not enabled() or not text or len(text) > 400 or "\n" in text:
        return None
    norm = _norm(text)
    try:
        with _conn() as c:
            rows = c.execute("SELECT * FROM compiled WHERE status IN ('active','trial') ORDER BY runs DESC").fetchall()
    except sqlite3.Error:
        return None
    for r in rows:
        try:
            m = re.match(r["pattern"], norm, re.I)
        except re.error:
            continue
        if not m:
            continue
        values = {k: v for k, v in m.groupdict().items() if v}
        # Recover the original letter case of each slot from the request itself.
        for k, v in list(values.items()):
            i = text.lower().find(v.lower())
            if i >= 0:
                values[k] = text[i : i + len(v)]
        try:
            steps = [
                {"tool": s["tool"], "args": {k: fill_step(s["tool"], k, v, values) for k, v in (s.get("args") or {}).items()}}
                for s in json.loads(r["steps"])
            ]
        except SlotError as e:
            # Not an error for the user: the model handles this request instead, through every normal check.
            logger.info("compiled script %s refused its slots (%s); asking the model instead", r["id"], e)
            return None
        return {"id": r["id"], "name": r["name"], "status": r["status"], "steps": steps, "values": values}
    return None


def record_result(cid: int, ok: bool, seconds: float, error: str = "", judged: str = "") -> None:
    """After a routed run. A trial is trusted once it passes the checker, and turned off if it fails."""
    with _lock, _conn() as c:
        row = c.execute("SELECT * FROM compiled WHERE id=?", (cid,)).fetchone()
        if row is None:
            return
        runs, fails = row["runs"] + 1, row["fails"] + (0 if ok else 1)
        script_s = round(((row["script_s"] * row["runs"]) + seconds) / runs, 2) if ok else row["script_s"]
        status = row["status"]
        if status == "trial":
            status = "active" if ok and judged != "fail" else "off"
        elif not ok and fails >= 2 and fails * 2 > runs:
            status = "off"  # it keeps failing: back to thinking it through
        c.execute(
            "UPDATE compiled SET runs=?, fails=?, script_s=?, status=?, last_error=? WHERE id=?",
            (runs, fails, script_s, status, (error or ("" if ok else "failed"))[:200], cid),
        )


def set_status(cid: int, on: bool) -> None:
    with _lock, _conn() as c:
        c.execute("UPDATE compiled SET status=? WHERE id=?", ("active" if on else "off", cid))


def _public(r: sqlite3.Row) -> dict:
    return {
        "id": r["id"],
        "name": r["name"],
        "status": r["status"],
        "runs": r["runs"],
        "fails": r["fails"],
        "llm_s": r["llm_s"],
        "script_s": r["script_s"],
        "params": json.loads(r["params"]),
        "examples": json.loads(r["examples"])[:3],
        "steps": [f"{s['tool']}({', '.join(f'{k}={v}' for k, v in (s.get('args') or {}).items())})"[:200] for s in json.loads(r["steps"])],
        "last_error": r["last_error"],
    }


def public_list() -> list[dict]:
    try:
        with _conn() as c:
            return [_public(r) for r in c.execute("SELECT * FROM compiled ORDER BY created DESC LIMIT 50")]
    except sqlite3.Error:
        return []


def speed_stats() -> dict:
    """Seconds per request, thought through vs compiled, for the speed page."""
    try:
        with _conn() as c:
            rows = c.execute("SELECT route, AVG(seconds) s, COUNT(*) n, AVG(model_calls) m FROM runs WHERE ok=1 GROUP BY route").fetchall()
    except sqlite3.Error:
        return {}
    return {r["route"]: {"seconds": round(r["s"] or 0, 2), "runs": r["n"], "model_calls": round(r["m"] or 0, 1)} for r in rows}
