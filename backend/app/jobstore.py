"""The durable side of background jobs: a persistent queue, checkpoints and an exactly-once ledger.

jobs.py runs jobs as separate agents inside the backend. Before this, a job lived only in memory: a restart (or a
crash, or the PC turning off) marked it "interrupted" and its work was lost, a queued job vanished, and nothing
stopped a job that was retried from sending the same e-mail twice. This module keeps, in DATA_DIR/jobqueue.db
(SQLite, WAL, every write in a transaction):

- queue       every job: task, priority (0 urgent .. 3 low), when to run, status, attempts, whether it may be
              resumed, and its latest checkpoint (steps, plan with ticks, what it last did, what it said)
- ledger      every irreversible action a job completed (sent, paid, installed, deleted, overwrote, changed the
              system), keyed by job + tool + exact arguments. A resumed or retried job that tries the same action
              again is refused with "already done before the restart", so nothing irreversible happens twice.
- events      a short audit trail per job (queued, started, checkpoint, resumed, paused, cancelled, finished)

After a restart, jobs that were running or queued come back:
- resumable ones (started by you, under the attempt limit) are queued again with a resume note built from their
  checkpoint: what is already done (don't redo), the plan where it stopped, and the actions in the ledger.
- the rest are marked interrupted, as before, and stay in the history.

Nothing here widens what a job may do: approvals, the policy engine and the guard run exactly as for any request.
JARVIS_JOBS_RESUME=off keeps the old behaviour (interrupted, not resumed).
"""

from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import threading
import time
from contextlib import contextmanager
from pathlib import Path

from . import config, dbheal

MAX_ATTEMPTS = 3  # starts per job, counting resumes after restarts
MAX_QUEUED = 25  # backpressure: more waiting jobs than this and a new one is refused
IRREVERSIBLE = {"send", "spend", "install", "file_delete", "file_overwrite", "external", "shell"}
_lock = threading.RLock()


def resume_on() -> bool:
    return os.environ.get("JARVIS_JOBS_RESUME", "on").strip().lower() not in ("off", "0", "false", "no")


def _path() -> Path:
    return Path(config.DATA_DIR) / "jobqueue.db"


@contextmanager
def _db():
    p = _path()
    p.parent.mkdir(parents=True, exist_ok=True)
    conn = dbheal.connect(p, timeout=10, isolation_level=None)
    try:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA synchronous=NORMAL")
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS queue (
                id TEXT PRIMARY KEY, title TEXT, task TEXT NOT NULL, source TEXT, priority INTEGER DEFAULT 1,
                run_at REAL DEFAULT 0, status TEXT NOT NULL, attempts INTEGER DEFAULT 0, resumable INTEGER DEFAULT 1,
                allow_gui INTEGER DEFAULT 0, created REAL, updated REAL, checkpoint TEXT DEFAULT '{}');
            CREATE TABLE IF NOT EXISTS ledger (
                job_id TEXT, key TEXT, tool TEXT, klass TEXT, summary TEXT, at REAL, PRIMARY KEY (job_id, key));
            CREATE TABLE IF NOT EXISTS events (job_id TEXT, at REAL, kind TEXT, text TEXT);
            CREATE INDEX IF NOT EXISTS events_job ON events (job_id, at);
            """
        )
        yield conn
    finally:
        conn.close()


def _tx(fn):
    with _lock, _db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        try:
            out = fn(conn)
            conn.execute("COMMIT")
            return out
        except Exception:
            conn.execute("ROLLBACK")
            raise


# ------------------------------------------------------------------ the queue


def put(job_id: str, task: str, title: str = "", source: str = "you", priority: int = 1, run_at: float = 0.0,
        resumable: bool = True, allow_gui: bool = False) -> None:
    now = time.time()
    priority = max(0, min(3, int(priority)))

    def go(c):
        c.execute("INSERT OR REPLACE INTO queue (id, title, task, source, priority, run_at, status, attempts, resumable,"
                  " allow_gui, created, updated, checkpoint) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                  (job_id, title[:120], task, source, priority, float(run_at or 0), "scheduled" if run_at > now else
                   "queued", 0, int(resumable), int(allow_gui), now, now, "{}"))
        c.execute("INSERT INTO events VALUES (?,?,?,?)", (job_id, now, "queued", f"priority {priority}"))
    _tx(go)


def waiting() -> int:
    with _lock, _db() as c:
        return c.execute("SELECT COUNT(*) FROM queue WHERE status IN ('queued','scheduled')").fetchone()[0]


def set_status(job_id: str, status: str, note: str = "") -> None:
    now = time.time()

    def go(c):
        if status == "running":
            c.execute("UPDATE queue SET status=?, updated=?, attempts=attempts+1 WHERE id=?", (status, now, job_id))
        else:
            c.execute("UPDATE queue SET status=?, updated=? WHERE id=?", (status, now, job_id))
        c.execute("INSERT INTO events VALUES (?,?,?,?)", (job_id, now, status, note[:300]))
    _tx(go)


def checkpoint(job_id: str, data: dict) -> None:
    """The job's latest state. Small, overwritten each time (one row), written in one transaction."""
    blob = json.dumps(data, ensure_ascii=False, default=str)[:60000]
    _tx(lambda c: c.execute("UPDATE queue SET checkpoint=?, updated=? WHERE id=?", (blob, time.time(), job_id)))


def get(job_id: str) -> dict | None:
    with _lock, _db() as c:
        c.row_factory = sqlite3.Row
        r = c.execute("SELECT * FROM queue WHERE id=?", (job_id,)).fetchone()
    if not r:
        return None
    d = dict(r)
    try:
        d["checkpoint"] = json.loads(d.get("checkpoint") or "{}")
    except ValueError:
        d["checkpoint"] = {}  # a damaged checkpoint never stops the job from being listed or resumed
    return d


def due(now: float | None = None) -> list[dict]:
    """Scheduled jobs whose time has come, most urgent first."""
    now = now or time.time()
    with _lock, _db() as c:
        c.row_factory = sqlite3.Row
        rows = c.execute("SELECT id FROM queue WHERE status='scheduled' AND run_at<=? ORDER BY priority, run_at",
                         (now,)).fetchall()
    return [get(r["id"]) for r in rows]


def recover() -> tuple[list[dict], list[str]]:
    """At start-up: (jobs to resume, ids marked interrupted). Damaged rows are marked interrupted, never crash."""
    with _lock, _db() as c:
        c.row_factory = sqlite3.Row
        rows = [r["id"] for r in c.execute("SELECT id FROM queue WHERE status IN ('running','queued','paused')")]
    resume, dropped = [], []
    for jid in rows:
        rec = get(jid)
        ok = (rec and resume_on() and rec.get("resumable") and rec.get("attempts", 0) < MAX_ATTEMPTS
              and rec.get("task"))
        if ok:
            resume.append(rec)
            set_status(jid, "queued", "resuming after a restart")
        else:
            dropped.append(jid)
            set_status(jid, "interrupted", "not resumed (attempt limit, not resumable, or resume is off)")
    return resume, dropped


def resume_note(rec: dict) -> str:
    """What a resumed job is told, from its checkpoint and ledger."""
    cp = rec.get("checkpoint") or {}
    lines = ["[Resuming this job after Zuvo restarted. Don't start over: carry on from where it stopped."]
    plan = cp.get("plan") or []
    if plan:
        marks = {"done": "done", "active": "was on this", "failed": "failed", "pending": "to do"}
        lines.append("Plan when it stopped: " + "; ".join(
            f"{i}. {p.get('text', '')} [{marks.get(p.get('status'), p.get('status'))}]" for i, p in enumerate(plan, 1)))
    if cp.get("recent"):
        lines.append("Last things that worked: " + "; ".join(cp["recent"][-5:]) + ".")
    if cp.get("notes"):
        lines.append("What it last said: " + " | ".join(cp["notes"][-3:]))
    done = actions(rec["id"])
    if done:
        lines.append("Already done and NOT to be repeated (these can't be undone; repeating them is refused): "
                     + "; ".join(f"{a['tool']} ({a['summary']})" for a in done[-10:]) + ".")
    lines.append("Check the current state first (files, pages) before acting, then finish the task.]")
    return "\n".join(lines)


# ------------------------------------------------------------------ the exactly-once ledger


def action_key(tool: str, args: dict) -> str:
    stable = {k: v for k, v in (args or {}).items() if k not in ("reason", "why", "note")}
    return hashlib.sha256((tool + "\0" + json.dumps(stable, sort_keys=True, default=str)).encode()).hexdigest()[:32]


def already_done(job_id: str, tool: str, args: dict) -> dict | None:
    with _lock, _db() as c:
        c.row_factory = sqlite3.Row
        r = c.execute("SELECT * FROM ledger WHERE job_id=? AND key=?", (job_id, action_key(tool, args))).fetchone()
    return dict(r) if r else None


def record_action(job_id: str, tool: str, args: dict, klass: str, summary: str) -> None:
    now = time.time()

    def go(c):
        c.execute("INSERT OR IGNORE INTO ledger VALUES (?,?,?,?,?,?)",
                  (job_id, action_key(tool, args), tool, klass, summary[:200], now))
        c.execute("INSERT INTO events VALUES (?,?,?,?)", (job_id, now, "irreversible", f"{tool}: {summary[:200]}"))
    _tx(go)


def actions(job_id: str) -> list[dict]:
    with _lock, _db() as c:
        c.row_factory = sqlite3.Row
        return [dict(r) for r in c.execute("SELECT * FROM ledger WHERE job_id=? ORDER BY at", (job_id,))]


def events(job_id: str, limit: int = 100) -> list[dict]:
    with _lock, _db() as c:
        c.row_factory = sqlite3.Row
        return [dict(r) for r in c.execute("SELECT * FROM events WHERE job_id=? ORDER BY at DESC LIMIT ?",
                                           (job_id, limit))][::-1]


def prune(keep_days: int = 30) -> None:
    cut = time.time() - keep_days * 86400

    def go(c):
        old = [r[0] for r in c.execute("SELECT id FROM queue WHERE status IN ('done','failed','cancelled','interrupted')"
                                       " AND updated<?", (cut,))]
        for jid in old:
            for t in ("queue", "ledger", "events"):
                c.execute(f"DELETE FROM {t} WHERE {'id' if t == 'queue' else 'job_id'}=?", (jid,))
    _tx(go)


def summarize(tool, args: dict) -> str:
    for k in ("to", "recipient", "path", "url", "command", "name", "title", "subject"):
        if args.get(k):
            return f"{k}={' '.join(str(args[k]).split())[:80]}"
    return ", ".join(f"{k}=…" for k in list(args)[:3])
