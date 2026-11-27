"""
The benchmark: 40-odd real tasks (file organizing, data entry, code edits, form filling) run through the whole
proof-of-work loop with your own model: rehearse, independent check, approve, commit, and compile repeats. Each
run's success rate, speed and model calls go into SQLite (DATA_DIR/bench.db), and the HUD's Receipts > Speed page
draws the curve.

It runs as its own process (python -m evals.run --bench), with throwaway folders and databases, so your files,
memory and action log are never touched. "Run each night" starts it at the time set in Settings (when the PC has
been idle), or start it from the Speed page.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import sqlite3
import statistics
import subprocess
import sys
import time
from pathlib import Path

from . import config

logger = logging.getLogger(__name__)

_proc: subprocess.Popen | None = None
_SCHEMA = [
    """CREATE TABLE IF NOT EXISTS bench_runs (
        id INTEGER PRIMARY KEY AUTOINCREMENT, at REAL NOT NULL, label TEXT NOT NULL DEFAULT '', model TEXT NOT NULL DEFAULT '',
        passed INTEGER NOT NULL, total INTEGER NOT NULL, median_s REAL NOT NULL, mean_s REAL NOT NULL,
        model_calls INTEGER NOT NULL, compiled INTEGER NOT NULL DEFAULT 0, checker_agree REAL, skipped INTEGER NOT NULL DEFAULT 0)""",
    """CREATE TABLE IF NOT EXISTS bench_results (
        run_id INTEGER NOT NULL, task TEXT NOT NULL, grp TEXT NOT NULL, passed INTEGER NOT NULL, seconds REAL NOT NULL,
        model_calls INTEGER NOT NULL, route TEXT NOT NULL, checker TEXT NOT NULL, problems TEXT NOT NULL)""",
]


def db_path() -> Path:
    return config.DATA_DIR / "bench.db"


def _conn(path: Path | None = None) -> sqlite3.Connection:
    c = sqlite3.connect(path or db_path(), timeout=5)
    c.row_factory = sqlite3.Row
    for s in _SCHEMA:
        c.execute(s)
    return c


def record(results: list[dict], model: str = "", label: str = "", skipped: int = 0, path: Path | None = None) -> int:
    """Save one benchmark run. Each result: name, group, passed, seconds, model_calls, route, checker, problems."""
    secs = [float(r.get("seconds", 0)) for r in results] or [0.0]
    judged = [r for r in results if r.get("checker") in ("pass", "fail")]
    # Did the independent checker agree with the real outcome? (pass on a task that passed, fail on one that failed)
    agree = (sum((r["checker"] == "pass") == bool(r["passed"]) for r in judged) / len(judged)) if judged else None
    with _conn(path) as c:
        cur = c.execute(
            "INSERT INTO bench_runs (at, label, model, passed, total, median_s, mean_s, model_calls, compiled, checker_agree, skipped) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            (
                time.time(), label, model, sum(bool(r.get("passed")) for r in results), len(results),
                round(statistics.median(secs), 1), round(statistics.mean(secs), 1),
                sum(int(r.get("model_calls", 0)) for r in results), sum(r.get("route") == "compiled" for r in results),
                None if agree is None else round(agree, 3), skipped,
            ),
        )
        rid = int(cur.lastrowid or 0)
        c.executemany(
            "INSERT INTO bench_results VALUES (?,?,?,?,?,?,?,?,?)",
            [
                (rid, r.get("name", ""), r.get("group", ""), int(bool(r.get("passed"))), round(float(r.get("seconds", 0)), 1),
                 int(r.get("model_calls", 0)), r.get("route", "model"), r.get("checker", ""), json.dumps(r.get("problems", [])[:5]))
                for r in results
            ],
        )
    return rid


def summary(limit: int = 60) -> dict:
    try:
        with _conn() as c:
            runs = [dict(r) for r in c.execute("SELECT * FROM bench_runs ORDER BY id DESC LIMIT ?", (limit,))][::-1]
            tasks = []
            if runs:
                tasks = [
                    {"name": r["task"], "group": r["grp"], "passed": bool(r["passed"]), "seconds": r["seconds"], "route": r["route"],
                     "checker": r["checker"], "problems": json.loads(r["problems"] or "[]")}
                    for r in c.execute("SELECT * FROM bench_results WHERE run_id=? ORDER BY grp, task", (runs[-1]["id"],))
                ]
    except sqlite3.Error:
        runs, tasks = [], []
    try:
        from evals.tasks import ALL_TASKS

        count = len(ALL_TASKS)
    except Exception:
        count = 0
    from . import compiler

    try:  # Phase 2: the prompt-injection red-team corpus (deterministic, no model calls, well under a second)
        from evals import redteam

        injection = redteam.latest()
    except Exception as e:
        injection = {"error": f"{type(e).__name__}: {e}"[:200]}
    return {"runs": runs, "tasks": tasks, "running": running(), "count": count, "routes": compiler.speed_stats(), "nightly": nightly_time(), "injection": injection}


def running() -> bool:
    return _proc is not None and _proc.poll() is None


def start(only: str = "", pace: float | None = None, label: str = "") -> str:
    """Start a benchmark run in its own process. Returns a plain sentence."""
    global _proc
    if running():
        return "The benchmark is already running."
    args = [sys.executable, "-m", "evals.run", "--bench"]
    if only:
        args += ["--only", only]
    if label:
        args += ["--label", label]
    pace = float(getattr(config, "BENCH_PACE", 0) if pace is None else pace)
    if pace:
        args += ["--pace", str(pace)]
    log = config.DATA_DIR / "logs" / f"bench-{time.strftime('%Y%m%d-%H%M%S')}.log"
    log.parent.mkdir(parents=True, exist_ok=True)
    out = log.open("w", encoding="utf-8")
    _proc = subprocess.Popen(
        args,
        cwd=str(config.BACKEND_DIR),
        stdout=out,
        stderr=subprocess.STDOUT,
        env={**__import__("os").environ, "JARVIS_BENCH_DB": str(db_path()), "PYTHONIOENCODING": "utf-8"},
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0) | getattr(subprocess, "BELOW_NORMAL_PRIORITY_CLASS", 0),
    )
    return f"Benchmark started: {summary().get('count', 0)} tasks. The Speed page updates when it's done (log: {log.name})."


def nightly_time() -> str:
    t = str(getattr(config, "BENCH_NIGHTLY", "off") or "off").strip()
    if t.lower() == "off":
        return "off"
    try:
        h, m = (int(x) for x in t.split(":"))
        return f"{h:02d}:{m:02d}" if 0 <= h < 24 and 0 <= m < 60 else "off"
    except ValueError:
        return "off"


def _ran_today() -> bool:
    try:
        with _conn() as c:
            row = c.execute("SELECT MAX(at) FROM bench_runs WHERE label='nightly'").fetchone()
        return bool(row and row[0] and time.strftime("%Y-%m-%d", time.localtime(row[0])) == time.strftime("%Y-%m-%d"))
    except sqlite3.Error:
        return False


async def nightly_loop(on_done=None) -> None:
    """Checks once a minute. Starts the nightly run at its time, if the PC is idle and Zuvo isn't busy."""
    was_running = False
    while True:
        await asyncio.sleep(60)
        with contextlib.suppress(Exception):
            if was_running and not running() and on_done is not None:
                await on_done()
            was_running = running()
            at = nightly_time()
            if at == "off" or running() or _ran_today():
                continue
            if time.strftime("%H:%M") < at:
                continue
            idle = 0.0
            with contextlib.suppress(Exception):
                from . import winapi

                idle = winapi.idle_seconds()
            if idle < 300 and sys.platform == "win32":
                continue  # someone is using the PC: try again in a minute
            start(label="nightly")
            was_running = True
