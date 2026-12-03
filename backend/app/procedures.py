"""Procedural memory: how a kind of task was actually done, reused the next time (AUTONOMY.md).

Episodes in memories.py say WHAT happened ("Task 'make the weekly report' -> completed (tools: excel_build...)").
That helps answer "what did you do", but it doesn't make the next run any faster: the model works the steps out
again, makes the same wrong first moves, and fails the same way. Skills (skills.py) replay a task exactly, but only
after the user saves one.

This sits between the two, automatically:
- At the end of every real task, the working route is kept: the successful actions in order (tool names and the
  shape of their arguments, never typed text or secrets), the moves that failed and why, the step count and the
  outcome. Stored in DATA_DIR/procedures.json (newest 400).
- At the start of a request, the closest earlier task (same kind of words, completed) is found and its route goes
  into the prompt as "how a similar task went before": the steps that worked, and the ones to avoid. The model
  still decides; a different situation can take a different route.
- Every reuse is measured: steps and failures this time against the remembered run. A route that made things
  worse twice in a row is retired. The better route replaces the remembered one.
- A route done the same way three times is offered as a skill ("save that as a skill"), so it can run in seconds.

JARVIS_PROCEDURES=off switches it off.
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

KEEP = 400
MIN_SCORE = 0.5
_lock = threading.Lock()
_SKIP_TOOLS = {"update_plan", "screenshot", "wait", "enable_tools", "get_datetime", "about_me", "task_note",
               "recall", "remember", "recall_about", "remember_about", "list_windows", "diary"}
_PRIVATE_ARGS = re.compile(r"(text|body|content|message|password|secret|token|key|pin|otp|reply|draft|note)", re.I)
_STOP = set("a an the to of for in on at and or with my me i you it this that these those please can could would "
            "kindly from into by is are be do make get open go then also now all".split())


def enabled() -> bool:
    return os.environ.get("JARVIS_PROCEDURES", "on").strip().lower() not in ("off", "0", "false", "no")


def _path() -> Path:
    return Path(config.DATA_DIR) / "procedures.json"


def _load() -> list[dict]:
    try:
        return json.loads(_path().read_text("utf-8"))
    except (OSError, ValueError):
        return []


def _save(items: list[dict]) -> None:
    p = _path()
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(items[-KEEP:], ensure_ascii=False), "utf-8")
    os.replace(tmp, p)


def words(goal: str) -> set[str]:
    toks = re.findall(r"[a-z0-9؀-ۿ]+", (goal or "").lower())
    out = set()
    for t in toks:
        if t in _STOP or len(t) < 2:
            continue
        if t.isdigit():
            continue  # "40 rows" and "12 rows" are the same kind of task
        out.add(t[:-1] if len(t) > 4 and t.endswith("s") else t)
    return out


def similarity(a: set[str], b: set[str]) -> float:
    if not a or not b:
        return 0.0
    return len(a & b) / len(a | b)


def _shape(args: dict) -> str:
    bits = []
    for k, v in (args or {}).items():
        if v in (None, "", [], {}):
            continue
        if _PRIVATE_ARGS.search(k) or isinstance(v, (dict, list)):
            bits.append(f"{k}=…")
            continue
        s = str(v)
        bits.append(f"{k}={s[:40]}" if len(s) <= 40 and "\n" not in s else f"{k}=…")
    return ", ".join(bits[:5])


def route_of(actions: list[tuple[str, dict, bool, str]]) -> tuple[list[str], list[str]]:
    """(steps that worked, in order, deduplicated; moves that failed)."""
    good, bad = [], []
    runs: list[list] = []  # [name, line, count]: the same tool again and again is one repeated step
    for name, args, ok, klass in actions:
        if name in _SKIP_TOOLS:
            continue
        line = f"{name}({_shape(args)})"
        if ok:
            if runs and runs[-1][0] == name:
                runs[-1][2] += 1
                if runs[-1][1] != line:
                    keys = ", ".join(f"{k}=…" for k in (args or {}))
                    runs[-1][1] = f"{name}({keys})"
            else:
                runs.append([name, line, 1])
        else:
            b = f"{name} ({klass.replace('_', ' ') or 'failed'})"
            if b not in bad:
                bad.append(b)
    good = [line + (f" ×{n}" if n > 1 else "") for _, line, n in runs]
    return good[:25], bad[:6]


def record(goal: str, actions: list[tuple[str, dict, bool, str]], finished: bool, steps: int,
           used: str = "") -> dict | None:
    """Keep this run's route. used = id of the procedure that was offered for it (so reuse is measured)."""
    if not enabled():
        return None
    w = words(goal)
    good, bad = route_of(actions)
    if len(w) < 2 or len(good) < 2:
        return None
    now = time.time()
    with _lock:
        items = _load()
        fails = sum(1 for a in actions if not a[2])
        if used:
            src = next((p for p in items if p["id"] == used), None)
            if src is not None:
                better = finished and (steps < src["steps"] or fails < src["fails"])
                worse = (not finished) or steps > src["steps"] + 2 or fails > src["fails"]
                src["uses"] = src.get("uses", 0) + 1
                src["wins"] = src.get("wins", 0) + (1 if better or (finished and not worse) else 0)
                src["worse_in_row"] = (src.get("worse_in_row", 0) + 1) if worse else 0
                if src["worse_in_row"] >= 2:
                    src["retired"] = True
                if finished and better:
                    src.update(good=good, bad=sorted(set(src.get("bad", [])) | set(bad))[:6], steps=steps, fails=fails,
                               updated=now)
                src["seen"] = src.get("seen", 1) + (1 if finished else 0)
                _save(items)
                return src
        same = next((p for p in reversed(items) if not p.get("retired") and p["good"] == good), None)
        if same is not None and finished:
            same["seen"] = same.get("seen", 1) + 1
            same["updated"] = now
            same["words"] = sorted(set(same["words"]) | w)[:40]
            _save(items)
            return same
        if not finished:
            # A failed route is still worth keeping for what to avoid, under the same words.
            pass
        item = {"id": f"p{int(now * 1000) % 10**10}", "goal": goal[:200], "words": sorted(w)[:40], "good": good,
                "bad": bad, "finished": finished, "steps": steps, "fails": fails, "made": now, "updated": now,
                "uses": 0, "wins": 0, "seen": 1}
        items.append(item)
        _save(items)
        return item


def find(goal: str) -> dict | None:
    """The best earlier route for a request like this one, or None."""
    if not enabled():
        return None
    w = words(goal)
    best, score = None, 0.0
    for p in _load():
        if p.get("retired"):
            continue
        s = similarity(w, set(p["words"]))
        if not p.get("finished"):
            s *= 0.8  # still useful for what to avoid, but a finished route wins
        if s > score:
            best, score = p, s
    if best is None or score < MIN_SCORE:
        return None
    return {**best, "score": round(score, 2)}


def prompt_block(p: dict | None) -> str:
    if not p:
        return ""
    when = time.strftime("%d %b", time.localtime(p.get("updated", p.get("made", time.time()))))
    lines = [f"\n\n[How a similar task went before ({when}, \"{p['goal'][:90]}\", "
             f"{'finished' if p.get('finished') else 'NOT finished'} in {p['steps']} steps):"]
    if p.get("finished") and p.get("good"):
        lines.append(" What worked, in order: " + " → ".join(p["good"][:12]))
    if p.get("bad"):
        lines.append(" What failed then (avoid): " + "; ".join(p["bad"][:5]))
    lines.append(" Reuse the route if it fits this request; check the current state first. Different details "
                 "(names, files, numbers) come from this request, not from the old one.]")
    return "\n".join(lines)


def skill_offer(p: dict | None) -> bool:
    """A route done the same way three times and not yet a skill: worth offering as one."""
    return bool(p and p.get("finished") and p.get("seen", 1) >= 3 and not p.get("offered"))


def mark_offered(pid: str) -> None:
    with _lock:
        items = _load()
        for p in items:
            if p["id"] == pid:
                p["offered"] = True
        _save(items)


def stats() -> dict:
    items = _load()
    return {"routes": len(items), "finished": sum(1 for p in items if p.get("finished")),
            "reused": sum(p.get("uses", 0) for p in items), "improved": sum(p.get("wins", 0) for p in items),
            "retired": sum(1 for p in items if p.get("retired"))}
