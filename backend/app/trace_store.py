"""
Where traces are kept: DATA_DIR/traces.db, SQLite in WAL mode, written by one background thread.

Why one writer thread: spans end on the event loop, in the UI thread and in the I/O pool all at once. They are
put on a bounded queue (never blocking the caller) and one thread writes them in small transactions, so a slow
disk can't slow a request down and two writers in this process never fight over the file. Other processes (the
benchmark, a second backend by mistake) can write too: WAL plus a busy timeout keeps that safe.

Limits (all from .env, safe defaults):
    JARVIS_TRACE_DAYS     7     traces older than this are deleted
    JARVIS_TRACE_MAX      5000  at most this many traces
    JARVIS_TRACE_MAX_MB   64    the file is kept under this size (oldest traces go first, then incremental vacuum)

Failure modes and what happens:
    queue full (disk stalled)  -> the span is dropped and counted ("dropped"); the request carries on
    write error (disk full)    -> counted ("write_errors"); after 5 in a row the store pauses writes for 60 s
    corrupt or unreadable file -> moved aside as traces.db.corrupt-<time> and a new one started (logged)
    process killed mid-span    -> the span stays "running" on disk; recover() at the next start marks it
                                  "interrupted" (and its trace), so the viewer shows where it stopped
    anything else              -> logged at debug level; tracing never raises into Zuvo
"""

from __future__ import annotations

import contextlib
import json
import logging
import os
import queue
import sqlite3
import threading
import time
from pathlib import Path

from . import config

logger = logging.getLogger(__name__)

SCHEMA_VERSION = 1
QUEUE_MAX = 20000
BATCH_MAX = 500
FLUSH_SECONDS = 0.1
PRUNE_EVERY_SECONDS = 600
PAUSE_AFTER_ERRORS = 5
PAUSE_SECONDS = 60
STALE_SECONDS = 6 * 3600

_SPAN_COLS = (
    "span_id", "trace_id", "parent_id", "name", "kind", "start", "end", "duration_ms", "outcome", "error_class",
    "error", "provider", "model", "tokens_in", "tokens_out", "cost_usd", "retries", "attrs", "pid",
)


def _limits() -> tuple[float, int, int]:
    days = max(0.01, float(config._get_int("JARVIS_TRACE_DAYS", 7)))
    count = max(10, config._get_int("JARVIS_TRACE_MAX", 5000))
    mb = max(1, config._get_int("JARVIS_TRACE_MAX_MB", 64))
    return days, count, mb * 1024 * 1024


class TraceStore:
    def __init__(self, path: Path | str, *, start_writer: bool = True) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.max_days, self.max_traces, self.max_bytes = _limits()
        self._q: queue.Queue = queue.Queue(maxsize=QUEUE_MAX)
        self._stats = {"written": 0, "dropped": 0, "write_errors": 0, "recovered": 0, "pruned": 0, "moved_corrupt": 0}
        self._consecutive_errors = 0
        self._last_error = ""
        self._paused_until = 0.0
        self._closed = False
        self._idle = threading.Event()
        self._idle.set()
        self._last_prune = 0.0
        self._open_checked()
        self.recover()
        self.prune()
        self._thread: threading.Thread | None = None
        if start_writer:
            self._thread = threading.Thread(target=self._writer, name="jarvis-trace-writer", daemon=True)
            self._thread.start()

    # ------------------------------------------------------------ connection

    def _connect(self) -> sqlite3.Connection:
        # WAL is a property of the file (set once in _create), so connecting never needs the exclusive lock that
        # switching journal modes takes: other processes writing at the same moment can't make a connect fail.
        con = sqlite3.connect(str(self.path), timeout=5.0, isolation_level=None, check_same_thread=False)
        try:
            con.execute("PRAGMA busy_timeout=5000")
            con.execute("PRAGMA synchronous=NORMAL")
        except Exception:
            # A damaged file fails here. Close it, or Windows keeps the file locked and moving it aside fails
            # (WinError 32), so the trace store never starts (found on the PC, 2026-11-29).
            con.close()
            raise
        return con

    def _create(self, con: sqlite3.Connection) -> None:
        if con.execute("PRAGMA page_count").fetchone()[0] == 0:
            # auto_vacuum only takes effect on a brand-new file, before WAL and before the first table.
            con.execute("PRAGMA auto_vacuum=INCREMENTAL")
        if str(con.execute("PRAGMA journal_mode").fetchone()[0]).lower() != "wal":
            con.execute("PRAGMA journal_mode=WAL")
        con.executescript(
            """
            CREATE TABLE IF NOT EXISTS meta (k TEXT PRIMARY KEY, v TEXT);
            CREATE TABLE IF NOT EXISTS traces (
                trace_id TEXT PRIMARY KEY, started REAL NOT NULL, ended REAL, source TEXT DEFAULT '',
                title TEXT DEFAULT '', outcome TEXT DEFAULT 'running'
            );
            CREATE TABLE IF NOT EXISTS spans (
                span_id TEXT PRIMARY KEY, trace_id TEXT NOT NULL, parent_id TEXT, name TEXT NOT NULL, kind TEXT NOT NULL,
                start REAL NOT NULL, end REAL, duration_ms REAL, outcome TEXT NOT NULL, error_class TEXT, error TEXT,
                provider TEXT, model TEXT, tokens_in INTEGER, tokens_out INTEGER, cost_usd REAL, retries INTEGER DEFAULT 0,
                attrs TEXT, pid INTEGER
            );
            CREATE INDEX IF NOT EXISTS spans_trace ON spans(trace_id, start);
            CREATE INDEX IF NOT EXISTS spans_running ON spans(outcome) WHERE outcome = 'running';
            CREATE INDEX IF NOT EXISTS traces_started ON traces(started);
            CREATE TABLE IF NOT EXISTS alerts (
                id TEXT PRIMARY KEY, at REAL NOT NULL, kind TEXT NOT NULL, severity TEXT NOT NULL, title TEXT NOT NULL,
                detail TEXT, trace_id TEXT, key TEXT, acked INTEGER DEFAULT 0
            );
            CREATE INDEX IF NOT EXISTS alerts_at ON alerts(at);
            """
        )
        con.execute("INSERT OR IGNORE INTO meta VALUES ('schema', ?)", (str(SCHEMA_VERSION),))

    def _open_checked(self) -> None:
        """Open (or create) the file; a corrupt one is moved aside, never deleted, and a fresh one started.

        Only a real file that SQLite says is damaged counts as corrupt. A path that can't be opened at all (a
        folder, no permission) raises, and tracing carries on without saving."""
        if self.path.exists() and not self.path.is_file():
            raise OSError(f"{self.path} is not a file")
        try:
            con = self._connect()
            try:
                ok = con.execute("PRAGMA quick_check").fetchone()
                if not ok or ok[0] != "ok":
                    raise sqlite3.DatabaseError(f"quick_check: {ok}")
                self._create(con)
            finally:
                con.close()
        except sqlite3.DatabaseError as e:
            if isinstance(e, sqlite3.OperationalError) and "unable to open" in str(e).lower():
                raise
            bad = self.path.with_name(f"{self.path.name}.corrupt-{int(time.time())}")
            logger.warning("The trace file %s is damaged (%s); keeping it as %s and starting a new one.", self.path, e, bad.name)
            for suffix in ("", "-wal", "-shm"):
                p = Path(str(self.path) + suffix)
                if p.exists():
                    try:
                        os.replace(p, Path(str(bad) + suffix))
                    except OSError:
                        logger.warning("Couldn't move %s aside", p, exc_info=True)
            self._stats["moved_corrupt"] += 1
            con = self._connect()
            try:
                self._create(con)
            finally:
                con.close()

    # ------------------------------------------------------------ writes (any thread, never blocks)

    def _put(self, item: tuple) -> None:
        if self._closed or time.monotonic() < self._paused_until:
            self._stats["dropped"] += 1
            return
        try:
            self._idle.clear()
            self._q.put_nowait(item)
        except queue.Full:
            self._stats["dropped"] += 1

    def put_span(self, d: dict, source: str = "", title: str = "", root_end: bool = False) -> None:
        """Queue a span (at its start and again at its end). `root_end`: a top-level span of the trace ended."""
        self._put(("span", d, source, title, root_end))

    def put_title(self, trace_id: str, title: str) -> None:
        self._put(("title", trace_id, title))

    def put_alert(self, a: dict) -> None:
        self._put(("alert", a))

    def flush(self, timeout: float = 5.0) -> bool:
        """Wait until everything queued so far is written (tests, export, shutdown)."""
        if self._thread is None:
            self._drain_once(self._connect_writer())
            return True
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            if not self._q.empty():
                time.sleep(0.01)  # never spin: the writer needs the queue's lock (and the GIL) to make progress
                continue
            if self._idle.wait(0.05) and self._q.empty():
                return True
        return False

    def close(self) -> None:
        if self._closed:
            return
        self.flush(3.0)
        self._closed = True
        if self._thread is not None:
            self._q.put(None)
            self._thread.join(timeout=3.0)
        else:
            self._close_writer()

    # ------------------------------------------------------------ writer thread

    _wcon: sqlite3.Connection | None = None

    def _connect_writer(self) -> sqlite3.Connection:
        if self._wcon is None:
            self._wcon = self._connect()
        return self._wcon

    def _writer(self) -> None:
        while True:
            try:
                first = self._q.get(timeout=1.0)
            except queue.Empty:
                self._idle.set()
                if time.monotonic() - self._last_prune > PRUNE_EVERY_SECONDS:
                    self.prune()
                continue
            if first is None:
                break
            batch = [first]
            deadline = time.monotonic() + FLUSH_SECONDS
            while len(batch) < BATCH_MAX:
                try:
                    item = self._q.get(timeout=max(0.0, deadline - time.monotonic()))
                except queue.Empty:
                    break
                if item is None:
                    self._write(batch)
                    self._close_writer()
                    return
                batch.append(item)
            self._write(batch)
            if self._q.empty():
                self._idle.set()
        self._close_writer()

    def _close_writer(self) -> None:
        if self._wcon is not None:
            try:
                self._wcon.close()
            except Exception:
                pass
            self._wcon = None
        self._idle.set()

    def _drain_once(self, con: sqlite3.Connection) -> None:
        batch = []
        while True:
            try:
                item = self._q.get_nowait()
            except queue.Empty:
                break
            if item is not None:
                batch.append(item)
        if batch:
            self._write(batch)
        self._idle.set()

    def _write_once(self, batch: list[tuple]) -> None:
        con = self._connect_writer()
        con.execute("BEGIN IMMEDIATE")
        try:
            for item in batch:
                self._apply(con, item)
            con.execute("COMMIT")
        except BaseException:
            with contextlib.suppress(Exception):
                con.execute("ROLLBACK")
            raise

    def _write(self, batch: list[tuple]) -> None:
        try:
            try:
                self._write_once(batch)
            except sqlite3.OperationalError as e:
                if "locked" not in str(e).lower() and "busy" not in str(e).lower():
                    raise
                time.sleep(0.2)  # another process held the file past the busy timeout: one more go
                self._write_once(batch)
            self._stats["written"] += len(batch)
            self._consecutive_errors = 0
        except Exception as e:
            self._last_error = f"{type(e).__name__}: {e}"[:200]
            self._stats["write_errors"] += 1
            self._consecutive_errors += 1
            logger.debug("trace write failed (%s items): %s", len(batch), e)
            if self._consecutive_errors >= PAUSE_AFTER_ERRORS:
                self._paused_until = time.monotonic() + PAUSE_SECONDS
                self._consecutive_errors = 0
                logger.warning("Trace writes keep failing (%s); pausing tracing to disk for %ss.", e, PAUSE_SECONDS)
            if self._wcon is not None:
                try:
                    self._wcon.close()
                except Exception:
                    pass
                self._wcon = None

    @staticmethod
    def _apply(con: sqlite3.Connection, item: tuple) -> None:
        kind = item[0]
        if kind == "span":
            _, d, source, title, root_end = item
            con.execute(
                "INSERT OR IGNORE INTO traces(trace_id, started, source, title, outcome) VALUES (?,?,?,?, 'running')",
                (d["trace_id"], d["start"], source or "", title or ""),
            )
            if source or title:
                con.execute(
                    "UPDATE traces SET source = CASE WHEN ?<>'' THEN ? ELSE source END, "
                    "title = CASE WHEN ?<>'' AND title='' THEN ? ELSE title END, started = MIN(started, ?) WHERE trace_id=?",
                    (source, source, title, title, d["start"], d["trace_id"]),
                )
            row = tuple(json.dumps(d.get("attrs") or {}, default=str) if c == "attrs" else d.get(c) for c in _SPAN_COLS)
            # A span that already finished is never overwritten by a late "running" copy.
            con.execute(
                f"INSERT INTO spans({','.join(_SPAN_COLS)}) VALUES ({','.join('?' * len(_SPAN_COLS))}) "
                "ON CONFLICT(span_id) DO UPDATE SET "
                + ", ".join(f"{c}=excluded.{c}" for c in _SPAN_COLS if c != "span_id")
                + " WHERE spans.outcome = 'running'",
                row,
            )
            if d.get("end") is not None:
                con.execute("UPDATE traces SET ended = MAX(COALESCE(ended, 0), ?) WHERE trace_id=?", (d["end"], d["trace_id"]))
                if root_end:
                    # The request's own outcome wins; another top-level step (speech) can only turn it into a failure.
                    con.execute(
                        "UPDATE traces SET outcome=? WHERE trace_id=? AND (?='request' OR outcome='running' OR ?<>'ok')",
                        (d["outcome"], d["trace_id"], d["kind"], d["outcome"]),
                    )
        elif kind == "title":
            _, tid, title = item
            con.execute("UPDATE traces SET title=? WHERE trace_id=?", (title, tid))
        elif kind == "alert":
            a = item[1]
            con.execute(
                "INSERT OR REPLACE INTO alerts(id, at, kind, severity, title, detail, trace_id, key, acked) VALUES (?,?,?,?,?,?,?,?,0)",
                (a["id"], a["at"], a["kind"], a["severity"], a["title"], a.get("detail", ""), a.get("trace_id"), a.get("key", "")),
            )

    # ------------------------------------------------------------ recovery and retention

    def recover(self, at_start: bool = True) -> int:
        """Spans left "running" by a process that is gone become "interrupted" (and so do their traces).

        At start this process has written nothing yet, so a running span carrying our own pid is from an earlier
        process that had the same pid (Windows reuses them). A span running for over STALE_SECONDS is treated as
        dead too, in case its pid now belongs to an unrelated program.
        """
        try:
            con = self._connect()
            try:
                rows = con.execute("SELECT span_id, pid, start FROM spans WHERE outcome='running'").fetchall()
                now, me = time.time(), os.getpid()
                dead = [
                    sid
                    for sid, pid, start in rows
                    if (pid == me and at_start) or (pid != me and not _alive(pid)) or now - (start or now) > STALE_SECONDS
                ]
                if not dead:
                    return 0
                con.execute("BEGIN IMMEDIATE")
                for i in range(0, len(dead), 500):
                    chunk = dead[i : i + 500]
                    marks = ",".join("?" * len(chunk))
                    con.execute(
                        f"UPDATE spans SET outcome='interrupted', error_class=COALESCE(error_class,'ProcessEnded'), "
                        f"error=COALESCE(error,'Zuvo stopped before this step finished') WHERE span_id IN ({marks})",
                        chunk,
                    )
                    con.execute(
                        f"UPDATE traces SET outcome='interrupted' WHERE outcome='running' AND trace_id IN "
                        f"(SELECT trace_id FROM spans WHERE span_id IN ({marks}))",
                        chunk,
                    )
                con.execute("COMMIT")
                self._stats["recovered"] += len(dead)
                logger.info("Trace store: %d step(s) from an earlier run never finished; marked interrupted.", len(dead))
                return len(dead)
            finally:
                con.close()
        except Exception:
            logger.debug("trace recovery failed", exc_info=True)
            return 0

    def size_bytes(self) -> int:
        try:
            con = self._connect()
            try:
                pages = con.execute("PRAGMA page_count").fetchone()[0]
                free = con.execute("PRAGMA freelist_count").fetchone()[0]
                size = con.execute("PRAGMA page_size").fetchone()[0]
                return int((pages - free) * size)
            finally:
                con.close()
        except Exception:
            return 0

    def prune(self) -> int:
        """Apply the retention policy: age, count, then size. Returns how many traces were deleted."""
        self._last_prune = time.monotonic()
        removed = 0
        try:
            con = self._connect()
            try:
                cutoff = time.time() - self.max_days * 86400
                removed += self._delete(con, "SELECT trace_id FROM traces WHERE started < ?", (cutoff,))
                n = con.execute("SELECT COUNT(*) FROM traces").fetchone()[0]
                if n > self.max_traces:
                    removed += self._delete(
                        con, "SELECT trace_id FROM traces ORDER BY started ASC LIMIT ?", (n - self.max_traces,)
                    )
                for _ in range(20):
                    if self._used(con) <= self.max_bytes:
                        break
                    n = con.execute("SELECT COUNT(*) FROM traces").fetchone()[0]
                    if n == 0:
                        break
                    removed += self._delete(
                        con, "SELECT trace_id FROM traces ORDER BY started ASC LIMIT ?", (max(1, n // 10),)
                    )
                con.execute("DELETE FROM alerts WHERE at < ?", (cutoff,))
                con.execute("DELETE FROM spans WHERE trace_id NOT IN (SELECT trace_id FROM traces)")
                if removed:
                    con.execute("PRAGMA incremental_vacuum").fetchall()  # each row is one step: fetch them all
                    con.execute("PRAGMA wal_checkpoint(TRUNCATE)")
                    self._shrink(con)
            finally:
                con.close()
        except Exception:
            logger.debug("trace prune failed", exc_info=True)
        self._stats["pruned"] += removed
        return removed

    def _shrink(self, con: sqlite3.Connection) -> None:
        """If the file on disk is still well over the cap (seen on Windows: incremental vacuum freed the pages
        but the file kept its size), run one full VACUUM."""
        try:
            on_disk = os.path.getsize(self.path)
        except OSError:
            return
        if on_disk <= self.max_bytes * 1.2:
            return
        try:
            con.execute("VACUUM")
            con.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        except Exception as e:
            logger.warning("trace store: could not shrink %s (%s: %s)", self.path.name, e.__class__.__name__, e)

    @staticmethod
    def _used(con: sqlite3.Connection) -> int:
        pages = con.execute("PRAGMA page_count").fetchone()[0]
        free = con.execute("PRAGMA freelist_count").fetchone()[0]
        size = con.execute("PRAGMA page_size").fetchone()[0]
        return int((pages - free) * size)

    @staticmethod
    def _delete(con: sqlite3.Connection, select: str, params: tuple) -> int:
        ids = [r[0] for r in con.execute(select, params).fetchall()]
        if not ids:
            return 0
        con.execute("BEGIN IMMEDIATE")
        try:
            for i in range(0, len(ids), 500):
                chunk = ids[i : i + 500]
                marks = ",".join("?" * len(chunk))
                con.execute(f"DELETE FROM spans WHERE trace_id IN ({marks})", chunk)
                con.execute(f"DELETE FROM traces WHERE trace_id IN ({marks})", chunk)
            con.execute("COMMIT")
        except BaseException:
            con.execute("ROLLBACK")
            raise
        return len(ids)

    # ------------------------------------------------------------ reads (any thread, own connection)

    def _read(self, sql: str, params: tuple = ()) -> list[sqlite3.Row]:
        con = self._connect()
        con.row_factory = sqlite3.Row
        try:
            return con.execute(sql, params).fetchall()
        finally:
            con.close()

    def list_traces(self, limit: int = 50, failures_only: bool = False, before: float | None = None) -> list[dict]:
        limit = max(1, min(int(limit or 50), 200))
        where = ["1=1"]
        params: list = []
        if before:
            where.append("t.started < ?")
            params.append(float(before))
        if failures_only:
            where.append(
                "(t.outcome IN ('error','interrupted') OR EXISTS (SELECT 1 FROM spans e WHERE e.trace_id=t.trace_id "
                "AND e.outcome IN ('error','interrupted')))"
            )
        rows = self._read(
            f"""SELECT t.trace_id, t.started, t.ended, t.source, t.title, t.outcome,
                   COUNT(s.span_id) AS spans,
                   SUM(CASE WHEN s.outcome IN ('error','interrupted') THEN 1 ELSE 0 END) AS errors,
                   SUM(CASE WHEN s.kind='model_attempt' THEN COALESCE(s.cost_usd,0) ELSE 0 END) AS cost,
                   SUM(CASE WHEN s.kind='model_attempt' AND s.cost_usd IS NULL AND s.tokens_in IS NOT NULL THEN 1 ELSE 0 END) AS unpriced,
                   SUM(CASE WHEN s.kind='model_attempt' THEN COALESCE(s.tokens_in,0)+COALESCE(s.tokens_out,0) ELSE 0 END) AS tokens,
                   SUM(CASE WHEN s.kind='model_attempt' THEN 1 ELSE 0 END) AS model_calls
            FROM traces t LEFT JOIN spans s ON s.trace_id=t.trace_id
            WHERE {' AND '.join(where)} GROUP BY t.trace_id ORDER BY t.started DESC LIMIT ?""",
            (*params, limit),
        )
        return [_trace_row(r) for r in rows]

    def get_trace(self, trace_id: str) -> dict | None:
        rows = self.list_traces_by_id(trace_id)
        if not rows:
            return None
        spans = [_span_row(r) for r in self._read("SELECT * FROM spans WHERE trace_id=? ORDER BY start, rowid", (trace_id,))]
        return {"trace": rows[0], "spans": spans}

    def list_traces_by_id(self, trace_id: str) -> list[dict]:
        rows = self._read(
            """SELECT t.trace_id, t.started, t.ended, t.source, t.title, t.outcome,
                   COUNT(s.span_id) AS spans,
                   SUM(CASE WHEN s.outcome IN ('error','interrupted') THEN 1 ELSE 0 END) AS errors,
                   SUM(CASE WHEN s.kind='model_attempt' THEN COALESCE(s.cost_usd,0) ELSE 0 END) AS cost,
                   SUM(CASE WHEN s.kind='model_attempt' AND s.cost_usd IS NULL AND s.tokens_in IS NOT NULL THEN 1 ELSE 0 END) AS unpriced,
                   SUM(CASE WHEN s.kind='model_attempt' THEN COALESCE(s.tokens_in,0)+COALESCE(s.tokens_out,0) ELSE 0 END) AS tokens,
                   SUM(CASE WHEN s.kind='model_attempt' THEN 1 ELSE 0 END) AS model_calls
            FROM traces t LEFT JOIN spans s ON s.trace_id=t.trace_id WHERE t.trace_id=? GROUP BY t.trace_id""",
            (trace_id,),
        )
        return [_trace_row(r) for r in rows]

    def alerts(self, limit: int = 50, trace_id: str | None = None) -> list[dict]:
        if trace_id:
            rows = self._read("SELECT * FROM alerts WHERE trace_id=? ORDER BY at DESC LIMIT ?", (trace_id, limit))
        else:
            rows = self._read("SELECT * FROM alerts ORDER BY at DESC LIMIT ?", (limit,))
        return [dict(r) | {"acked": bool(r["acked"])} for r in rows]

    def ack_alerts(self) -> None:
        con = self._connect()
        try:
            con.execute("UPDATE alerts SET acked=1 WHERE acked=0")
        finally:
            con.close()

    def status(self) -> dict:
        return {
            **self._stats,
            "last_error": self._last_error,
            "queued": self._q.qsize(),
            "paused": time.monotonic() < self._paused_until,
            "bytes": self.size_bytes(),
            "max_bytes": self.max_bytes,
            "max_days": self.max_days,
            "max_traces": self.max_traces,
            "path": str(self.path),
        }


def _alive(pid: int | None) -> bool:
    if not pid:
        return False
    try:
        import psutil  # in requirements

        return psutil.pid_exists(int(pid))
    except Exception:
        return False


def _trace_row(r: sqlite3.Row) -> dict:
    started, ended = r["started"], r["ended"]
    return {
        "trace_id": r["trace_id"],
        "started": started,
        "ended": ended,
        "total_ms": round((ended - started) * 1000, 1) if ended else None,
        "source": r["source"] or "",
        "title": r["title"] or "",
        "outcome": r["outcome"],
        "spans": r["spans"] or 0,
        "errors": r["errors"] or 0,
        "cost_usd": round(r["cost"] or 0.0, 6) if (r["cost"] or not r["unpriced"]) else None,
        "cost_partial": bool(r["unpriced"]),
        "tokens": r["tokens"] or 0,
        "model_calls": r["model_calls"] or 0,
    }


def _span_row(r: sqlite3.Row) -> dict:
    d = {c: r[c] for c in _SPAN_COLS}
    try:
        d["attrs"] = json.loads(d["attrs"] or "{}")
    except ValueError:
        d["attrs"] = {}
    return d
