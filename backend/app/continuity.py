"""
Cross-session task continuation (CONTINUITY.md): start a long task today, shut the PC down, carry on tomorrow.

Every agent run that does real work (3+ tool steps, or any step that changes something) is journaled in
DATA_DIR/continuity.json while it runs: the request in the user's words, each step (tool, short args, ok/failed), the
things it produced or is working through (batch ids, reconciliation / payroll ids, files, chats, deals), and notes
the agent leaves with task_note ("12 of 40 rows entered; next: row 13"). When the run ends cleanly it is marked done.
If Zuvo is closed, crashes, the PC sleeps or shuts down, or the run stops on an error, the task stays open.

At the next start, open tasks from an earlier session are marked interrupted and one alert says so. 'continue'
or 'what was I doing' -> unfinished_tasks gives the agent everything it needs to carry on from the right step:
the goal, what was already done (so nothing is sent or entered twice), what's left, and the ids to resume with.

Hooked in without touching agent.py: install() wraps skills.trace_begin / trace_step / trace_done / trace_end,
which the agent already calls around every run and tool call.
"""

from __future__ import annotations

import json
import logging
import os
import re
import threading
import time
from pathlib import Path

from . import config

logger = logging.getLogger(__name__)
_lock = threading.RLock()
_live: dict[int, str] = {}  # agent run id -> task id
MAX_TASKS = 40
KEEP_DONE_DAYS = 3
_QUIET_TOOLS = {"task_note", "unfinished_tasks", "screenshot", "web_read", "read_screen", "list_windows", "recall",
                "screen_recall_search", "screen_recall_at", "show_batch", "sales_book", "whatsapp_inbox"}
_REF_KEYS = ("batch", "batch_id", "id", "source", "path", "file", "files", "folder", "chat", "customer", "deal", "name",
             "playbook", "save_as", "url", "to")
_DONE = {"done", "ok", "completed", "complete", "success", "finished", "answered"}


def _path() -> Path:
    return Path(config.DATA_DIR) / "continuity.json"


def _load() -> dict:
    try:
        d = json.loads(_path().read_text(encoding="utf-8"))
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def _save(d: dict) -> None:
    p = _path()
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(d, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(p)


def _short(v, n: int = 80) -> str:
    s = v if isinstance(v, str) else json.dumps(v, ensure_ascii=False, default=str)
    return re.sub(r"\s+", " ", s)[:n]


def _prune(d: dict) -> None:
    now = time.time()
    for k in [k for k, t in d.items() if t["status"] == "done" and now - t["updated"] > KEEP_DONE_DAYS * 86400]:
        d.pop(k)
    for k in [k for k, t in d.items() if t["status"] == "dropped"]:
        d.pop(k)
    if len(d) > MAX_TASKS:
        for k, _t in sorted(d.items(), key=lambda kv: kv[1]["updated"])[: len(d) - MAX_TASKS]:
            d.pop(k)


# ------------------------------------------------------------------ the journal

def begin(run_id: int, goal: str) -> str:
    goal = (goal or "").strip()
    if not goal:
        return ""
    tid = f"t{int(time.time())}{run_id % 1000:03d}"
    with _lock:
        d = _load()
        d[tid] = {"id": tid, "goal": goal[:500], "status": "running", "pid": os.getpid(), "started": time.time(),
                  "updated": time.time(), "steps": [], "refs": {}, "notes": [], "changes": 0}
        _prune(d)
        _save(d)
        _live[run_id] = tid
    return tid


def step(run_id: int | None, tool, args: dict, ok: bool | None = None) -> None:
    tid = _live.get(run_id) if run_id is not None else None
    if not tid:
        return
    name = getattr(tool, "name", str(tool))
    if name in _QUIET_TOOLS and ok is None:
        return
    with _lock:
        d = _load()
        t = d.get(tid)
        if not t:
            return
        brief = ", ".join(f"{k}={_short(v, 60)}" for k, v in (args or {}).items()
                          if k not in ("text", "body", "password", "secret", "content") and v not in (None, "", [], {}))[:200]
        if ok is None:
            t["steps"].append({"tool": name, "args": brief, "ok": None, "at": time.time()})
        else:
            last = next((s for s in reversed(t["steps"]) if s["tool"] == name and s["ok"] is None), None)
            if last is None:
                t["steps"].append({"tool": name, "args": brief, "ok": ok, "at": time.time()})
            else:
                last["ok"] = ok
            if ok and getattr(tool, "mutates", False):
                t["changes"] += 1
            for k in _REF_KEYS:
                v = (args or {}).get(k)
                if isinstance(v, (str, int)) and str(v).strip() and len(str(v)) < 300:
                    t["refs"].setdefault(k, [])
                    if str(v) not in t["refs"][k]:
                        t["refs"][k] = (t["refs"][k] + [str(v)])[-6:]
        t["steps"] = t["steps"][-60:]
        t["updated"] = time.time()
        _save(d)


def end(run_id: int, status: str) -> None:
    tid = _live.pop(run_id, None)
    if not tid:
        return
    with _lock:
        d = _load()
        t = d.get(tid)
        if not t:
            return
        real = [s for s in t["steps"] if s["tool"] not in _QUIET_TOOLS]
        st = str(status or "").lower()
        if not real or (len(real) < 3 and not t["changes"]):
            d.pop(tid)  # a quick question or a small job: nothing to continue
        elif st in _DONE:
            t["status"] = "done"
        else:
            t["status"] = "stopped" if st in ("stopped", "cancelled", "canceled", "interrupted", "aborted") else "failed"
            t["why"] = st[:60]
        if tid in d:
            d[tid]["updated"] = time.time()
        _save(d)


def plan(run_id: int | None, snapshot: dict) -> None:
    """The running task's plan and how far it got (taskstate.py), so a resume starts at the right plan step."""
    tid = _live.get(run_id) if run_id is not None else None
    if not tid or not snapshot.get("plan"):
        return
    with _lock:
        d = _load()
        t = d.get(tid)
        if not t:
            return
        t["plan"] = [{"text": str(s.get("text", ""))[:160], "status": s.get("status", "pending")} for s in snapshot["plan"][:12]]
        t["updated"] = time.time()
        _save(d)


def note(text: str, task: str = "") -> dict:
    """The agent's own progress line ('12 of 40 rows entered; next: row 13'). Goes on the running task."""
    with _lock:
        d = _load()
        tid = task or (next(iter(_live.values()), "") if len(_live) == 1 else (list(_live.values())[-1] if _live else ""))
        t = d.get(tid) or (sorted([x for x in d.values() if x["status"] != "done"], key=lambda x: x["updated"])[-1:] or [None])[0]
        if t is None:
            raise ValueError("No task is running to note progress on.")
        t["notes"] = (t["notes"] + [{"at": time.time(), "text": text.strip()[:400]}])[-12:]
        t["updated"] = time.time()
        _save(d)
        return t


def mark_interrupted(pid: int | None = None) -> list[dict]:
    """At startup: tasks still 'running' belong to a Zuvo that's gone (shut down, crashed, PC slept)."""
    pid = os.getpid() if pid is None else pid
    with _lock:
        d = _load()
        hit = []
        for t in d.values():
            if t["status"] == "running" and t.get("pid") != pid:
                real = [s for s in t["steps"] if s["tool"] not in _QUIET_TOOLS]
                if real:
                    t["status"], t["why"] = "interrupted", "Zuvo was closed or the PC shut down mid-task"
                    hit.append(t)
        for k in [k for k, t in d.items() if t["status"] == "running" and t.get("pid") != pid and not t["steps"]]:
            d.pop(k)
        _save(d)
    return hit


def unfinished() -> list[dict]:
    return sorted([t for t in _load().values() if t["status"] in ("interrupted", "stopped", "failed")],
                  key=lambda t: -t["updated"])


def get(tid: str) -> dict | None:
    d = _load()
    if tid in ("", "last"):
        u = unfinished()
        return u[0] if u else None
    return d.get(tid) or next((t for t in d.values() if tid.lower() in t["goal"].lower()), None)


def set_status(tid: str, status: str) -> bool:
    with _lock:
        d = _load()
        t = d.get(tid) or get(tid)
        if not t:
            return False
        d[t["id"]]["status"] = status
        d[t["id"]]["updated"] = time.time()
        _save(d)
        return True


def resume_brief(t: dict) -> str:
    """Everything the agent needs to carry on from the right step, without redoing what was done."""
    when = time.strftime("%a %d %b %H:%M", time.localtime(t["started"]))
    done = [s for s in t["steps"] if s["ok"]]
    failed = [s for s in t["steps"] if s["ok"] is False]
    pending = [s for s in t["steps"] if s["ok"] is None]
    lines = [f"Task {t['id']} from {when} ({t['status']}: {t.get('why', '')}):", f"Goal (user's words): {t['goal']}"]
    if done:
        lines.append(f"Already DONE ({len(done)} steps, do NOT repeat these, especially sends/entries/payments):")
        lines += [f"  - {s['tool']}({s['args']})" for s in done[-15:]]
    if failed:
        lines.append("Failed: " + "; ".join(f"{s['tool']}({s['args'][:60]})" for s in failed[-4:]))
    if pending:
        lines.append("Was running when it stopped (check whether it happened before repeating it): "
                     + "; ".join(f"{s['tool']}({s['args'][:60]})" for s in pending[-2:]))
    if t.get("plan"):
        marks = {"done": "done", "active": "was on this", "failed": "failed", "skipped": "skipped", "pending": "to do"}
        lines.append("Plan when it stopped: " + "; ".join(f"{i}. {s['text']} [{marks.get(s['status'], s['status'])}]"
                                                         for i, s in enumerate(t["plan"], 1)))
    if t["notes"]:
        lines.append("Progress notes: " + " | ".join(n["text"] for n in t["notes"][-4:]))
    if t["refs"]:
        lines.append("Working with: " + "; ".join(f"{k}: {', '.join(v)}" for k, v in t["refs"].items()))
    lines.append("Resume with the ids above (a batch continues at its first row not entered: enter_batch with the "
                 "batch id; show_batch shows row status). Check the current state on screen or in files first; "
                 "the PC may have changed since. Say in one line where you're picking up.")
    return "\n".join(lines)


# ------------------------------------------------------------------ hooking in (no agent.py change)

def install() -> bool:
    """Wrap skills.trace_* (called by the agent around each run and tool call). Safe to call twice."""
    try:
        from . import skills
    except Exception:
        logger.warning("continuity: skills module not found; task journal off")
        return False
    if getattr(skills, "_continuity_installed", False):
        return True
    ob, os_, od, oe = (getattr(skills, n, None) for n in ("trace_begin", "trace_step", "trace_done", "trace_end"))
    if not (ob and oe):
        logger.warning("continuity: skills.trace_begin/trace_end missing; task journal off")
        return False
    _pending: dict[int, list] = {}

    def trace_begin(run_id, goal, *a, **k):
        try:
            begin(run_id, goal)
        except Exception:
            logger.debug("continuity begin failed", exc_info=True)
        return ob(run_id, goal, *a, **k)

    def trace_step(run_id, tool, args, *a, **k):
        try:
            step(run_id, tool, args)
            _pending.setdefault(run_id, []).append(tool)
            del _pending[run_id][:-5]
        except Exception:
            logger.debug("continuity step failed", exc_info=True)
        return os_(run_id, tool, args, *a, **k) if os_ else None

    def trace_done(run_id, st, ok, *a, **k):
        try:
            tools = _pending.get(run_id) or []
            if tools:
                step(run_id, tools.pop(), {}, bool(ok))
        except Exception:
            logger.debug("continuity done failed", exc_info=True)
        return od(run_id, st, ok, *a, **k) if od else None

    def trace_end(run_id, status, *a, **k):
        try:
            end(run_id, status)
            _pending.pop(run_id, None)
        except Exception:
            logger.debug("continuity end failed", exc_info=True)
        return oe(run_id, status, *a, **k)

    skills.trace_begin, skills.trace_end = trace_begin, trace_end
    if os_:
        skills.trace_step = trace_step
    if od:
        skills.trace_done = trace_done
    skills._continuity_installed = True
    return True


def startup() -> None:
    """main.py at startup: hook in, and say once if yesterday's work was cut off."""
    install()
    try:
        hit = mark_interrupted()
    except Exception:
        logger.exception("continuity startup failed")
        return
    if hit:
        try:
            from .smallbiz import autopilot

            autopilot.alert("task.interrupted", "Unfinished task from last time",
                            "; ".join(f"'{t['goal'][:80]}'" for t in hit[:3])
                            + ". Say 'continue' and I'll pick up where it stopped.")
        except Exception:
            pass
