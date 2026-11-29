"""
Deterministic record / replay (Phase 4 of the Zuvo brief, REPLAY.md).

Record: every request writes an event log next to its trace (same trace_id): the request, every model answer
(text + tool calls), every policy decision, approval answer, tool result, contract evidence and the reply. Strings
go through security.redact (keys, tokens, passwords) plus e-mail and phone masking before they are stored.
Writing happens on a background thread; a full queue drops events (counted) instead of slowing the agent.

Replay: `replay_events(events)` runs the real agent loop and the real policy engine again with the model, the
tools, the approvals and the screen replaced by what was recorded. Nothing reaches the desktop, the web or a
model: every tool is a stub that returns the recorded result, and the audit log, undo journal and recorder are
switched off for the run (and the API runs it in a child process with its own throwaway data folder). The report
says whether the same tools were called with the same arguments and got the same decisions.

Promote to regression test: the events + the expected sequence are written to tests/regressions/<name>.json;
tests/test_regressions.py replays every file there on each test run.

Bundle export: a zip with the events, the trace's spans, a replay report and a manifest of SHA-256 sums.

Retention: JARVIS_REPLAY_DAYS (default 7) and JARVIS_REPLAY_MB (default 200), pruned at start-up and every
200 writes. Flag: JARVIS_REPLAY=on (default) | off (nothing recorded; replay of old logs still works).
"""

from __future__ import annotations

import contextlib
import copy
import hashlib
import io
import json
import logging
import queue
import re
import sqlite3
import threading
import time
import zipfile
from pathlib import Path
from typing import Any

from . import config, security

logger = logging.getLogger("jarvis.replay")

KINDS = ("request", "model", "check", "decision", "confirm", "tool", "contract", "reply")
MAX_TEXT = 8000
_EMAIL = re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+")
_PHONE = re.compile(r"(?<!\w)\+?\d[\d \-]{8,}\d(?!\w)")


def on() -> bool:
    return (config._get("JARVIS_REPLAY", "on") or "on").strip().lower() not in ("off", "0", "false", "no")


def _int(name: str, default: int) -> int:
    try:
        return max(1, int(config._get(name, str(default)) or default))
    except (TypeError, ValueError):
        return default


def redact(value: Any) -> Any:
    """Secrets, e-mail addresses and phone numbers out of every string, recursively. Deterministic, so a replay of
    a redacted log compares equal with itself."""
    if isinstance(value, str):
        s = security.redact(value[:MAX_TEXT])
        s = _EMAIL.sub(lambda m: "[email:" + hashlib.sha256(m.group(0).lower().encode()).hexdigest()[:6] + "]", s)
        return _PHONE.sub("[number]", s)
    if isinstance(value, dict):
        return {str(k): redact(v) for k, v in list(value.items())[:200]}
    if isinstance(value, list | tuple):
        return [redact(v) for v in list(value)[:200]]
    if value is None or isinstance(value, bool | int | float):
        return value
    return redact(str(value))


# ------------------------------------------------------------------ the store


def _db_path() -> Path:
    return config.DATA_DIR / "replay.db"


_local = threading.local()
_q: queue.Queue = queue.Queue(maxsize=5000)
_writer: threading.Thread | None = None
_writer_lock = threading.Lock()
_seq: dict[str, int] = {}
STATS = {"written": 0, "dropped": 0, "errors": 0}
SUSPENDED = threading.Event()  # set while a replay runs in this process: nothing is recorded


def _connect() -> sqlite3.Connection:
    path = _db_path()
    con = sqlite3.connect(str(path), timeout=5)
    con.execute("PRAGMA journal_mode=WAL")
    con.execute("CREATE TABLE IF NOT EXISTS events (trace_id TEXT, seq INTEGER, t REAL, kind TEXT, data TEXT, PRIMARY KEY (trace_id, seq))")
    con.execute("CREATE TABLE IF NOT EXISTS runs (trace_id TEXT PRIMARY KEY, title TEXT, started REAL, status TEXT, bytes INTEGER DEFAULT 0)")
    return con


def _reset_for_tests() -> None:
    flush()
    _seq.clear()


def _run_writer() -> None:
    con = None
    con_path = None
    n = 0
    while True:
        item = _q.get()
        if item is None:
            _q.task_done()
            continue
        try:
            path = _db_path()
            if con is not None and path != con_path:  # the data folder changed (tests, a replay child)
                with contextlib.suppress(Exception):
                    con.close()
                con = None
            if con is None:
                con, con_path = _connect(), path
            if item[0] == "prune":
                _prune(con)
            else:
                tid, seq, t, kind, data = item
                blob = json.dumps(data, default=str, ensure_ascii=False)
                con.execute("INSERT OR REPLACE INTO events VALUES (?,?,?,?,?)", (tid, seq, t, kind, blob))
                if kind == "request":
                    con.execute("INSERT OR REPLACE INTO runs VALUES (?,?,?,?,?)", (tid, str(data.get("text", ""))[:120], t, "running", len(blob)))
                else:
                    con.execute("UPDATE runs SET bytes = bytes + ? WHERE trace_id = ?", (len(blob), tid))
                if kind == "reply":
                    con.execute("UPDATE runs SET status = ? WHERE trace_id = ?", (str(data.get("status", "")), tid))
                con.commit()
                STATS["written"] += 1
                n += 1
                if n % 200 == 0:
                    _prune(con)
        except Exception:
            STATS["errors"] += 1
            logger.debug("replay write failed", exc_info=True)
            with contextlib.suppress(Exception):
                if con is not None:
                    con.close()
            con = None
        finally:
            _q.task_done()


def _ensure_writer() -> None:
    global _writer
    with _writer_lock:
        if _writer is None or not _writer.is_alive():
            _writer = threading.Thread(target=_run_writer, name="replay-writer", daemon=True)
            _writer.start()


def add(trace_id: str | None, kind: str, data: dict) -> None:
    """Queue one event. Never raises, never blocks."""
    if not trace_id or kind not in KINDS or SUSPENDED.is_set() or not on():
        return
    try:
        seq = _seq.get(trace_id, 0)
        _seq[trace_id] = seq + 1
        if len(_seq) > 2000:
            for k in list(_seq)[:1000]:
                _seq.pop(k, None)
        _ensure_writer()
        _q.put_nowait((trace_id, seq, time.time(), kind, redact(data)))
    except queue.Full:
        STATS["dropped"] += 1
    except Exception:
        STATS["errors"] += 1


def flush(timeout: float = 5.0) -> None:
    if _writer is None:
        return
    end = time.monotonic() + timeout
    while _q.unfinished_tasks and time.monotonic() < end:
        time.sleep(0.01)


def prune_soon() -> None:
    """Start-up: retention runs on the writer thread, never on the start-up path."""
    with contextlib.suppress(Exception):
        _ensure_writer()
        _q.put_nowait(("prune",))


def _prune(con: sqlite3.Connection) -> None:
    cutoff = time.time() - _int("JARVIS_REPLAY_DAYS", 7) * 86400
    old = [r[0] for r in con.execute("SELECT trace_id FROM runs WHERE started < ?", (cutoff,))]
    cap = _int("JARVIS_REPLAY_MB", 200) * 1024 * 1024
    total = 0
    for tid, size in con.execute("SELECT trace_id, bytes FROM runs ORDER BY started DESC").fetchall():
        total += size or 0
        if total > cap:
            old.append(tid)
    for tid in set(old):
        con.execute("DELETE FROM events WHERE trace_id = ?", (tid,))
        con.execute("DELETE FROM runs WHERE trace_id = ?", (tid,))
    con.commit()


def events(trace_id: str) -> list[dict]:
    flush()
    if not _db_path().exists():
        return []
    con = _connect()
    try:
        rows = con.execute("SELECT seq, t, kind, data FROM events WHERE trace_id = ? ORDER BY seq", (trace_id,)).fetchall()
    finally:
        con.close()
    return [{"seq": s, "t": t, "kind": k, "data": json.loads(d)} for s, t, k, d in rows]


def runs(limit: int = 50) -> list[dict]:
    flush()
    if not _db_path().exists():
        return []
    con = _connect()
    try:
        rows = con.execute("SELECT trace_id, title, started, status, bytes FROM runs ORDER BY started DESC LIMIT ?", (int(limit),)).fetchall()
    finally:
        con.close()
    return [{"trace_id": a, "title": b, "started": c, "status": d, "bytes": e} for a, b, c, d, e in rows]


# ------------------------------------------------------------------ recording brain


class RecordingBrain:
    """Wraps the agent's brain: every answer is recorded ('model' for the agent loop, 'check' for the checker)."""

    def __init__(self, inner, trace_id_fn):
        self._inner, self._tid = inner, trace_id_fn

    def __getattr__(self, name):
        return getattr(self._inner, name)

    def complete(self, system, messages, tools):
        turn = self._inner.complete(system, messages, tools)
        try:
            add(self._tid(), "model" if tools else "check", turn_data(turn))
        except Exception:
            pass
        return turn


def turn_data(turn) -> dict:
    return {
        "text": getattr(turn, "text", "") or "",
        "tool_calls": [{"id": c.id, "name": c.name, "args": c.args} for c in (getattr(turn, "tool_calls", None) or [])],
        "provider": getattr(turn, "provider", ""),
        "model": getattr(turn, "model", ""),
    }


def recording(brain, trace_id_fn):
    return brain if isinstance(brain, RecordingBrain) else RecordingBrain(brain, trace_id_fn)


# ------------------------------------------------------------------ replay


class _ReplayBrain:
    def __init__(self, model: list[dict], check: list[dict]):
        from .providers import AssistantTurn, ToolCall

        self._mk = lambda d: AssistantTurn(d.get("text", ""), [ToolCall(c["id"], c["name"], c.get("args") or {}) for c in d.get("tool_calls", [])],
                                           provider=d.get("provider", "replay"), model=d.get("model", ""))
        self.model, self.check = list(model), list(check)
        self.current = type("P", (), {"supports_vision": False})()
        self.last_provider = "replay"

    def complete(self, system, messages, tools):
        from .providers import AssistantTurn

        src = self.model if tools else self.check
        if not src:
            return AssistantTurn("Done." if tools else '{"verdict": "unsure", "reason": "not recorded", "fix": ""}', provider="replay")
        return self._mk(src.pop(0))

    def status(self):
        return []


def _seq_of(evs: list[dict]) -> list[dict]:
    """The comparable sequence: decisions and tool calls, in order."""
    out = []
    for e in evs:
        d = e["data"]
        if e["kind"] == "decision":
            out.append({"decision": d.get("name"), "action": d.get("action"), "rule": d.get("rule")})
        elif e["kind"] == "tool":
            out.append({"tool": d.get("name"), "args": d.get("args"), "ok": d.get("ok")})
    return out


def replay_events(evs: list[dict], timeout: float = 60.0) -> dict:
    """Run the recorded request again against stubs; compare. Never touches the desktop, the web or a model."""
    import asyncio

    from . import agent as agent_mod
    from . import audit, capabilities, contracts, policy_engine, proofwork, undo
    from . import tools as tools_mod
    from .tools import ToolResult

    req = next((e["data"] for e in evs if e["kind"] == "request"), None)
    if req is None:
        return {"ok": False, "same": False, "error": "no request in this log"}
    model = [e["data"] for e in evs if e["kind"] == "model"]
    check = [e["data"] for e in evs if e["kind"] == "check"]
    results: dict[str, list[dict]] = {}
    for e in evs:
        if e["kind"] == "tool":
            results.setdefault(e["data"].get("name", ""), []).append(e["data"])
    recs = [e["data"] for e in evs if e["kind"] == "contract"]
    answers = [bool(e["data"].get("approved")) for e in evs if e["kind"] == "confirm"]
    reply = next((e["data"] for e in reversed(evs) if e["kind"] == "reply"), {})
    missing: list[str] = []

    registry = tools_mod.load_all()
    stubs = {}
    for name, real in registry.items():
        t = copy.copy(real)

        def stub(_n=name, **args):
            got = results.get(_n) or []
            if not got:
                missing.append(_n)
                return ToolResult(f"[replay: {_n} was not called in the recording]", ok=False)
            r = got.pop(0)
            return ToolResult(str(r.get("text", "")), ok=bool(r.get("ok")))

        t.func = stub
        stubs[name] = t

    def contract_run(ctx, action, make_failed):
        res = action()
        if recs and recs[0].get("tool") == ctx.tool:
            r = recs.pop(0)
            return res, contracts.Record(r.get("contract", ""), r.get("key", ""), r.get("status", ""), r.get("source", ""), r.get("detail", ""))
        return res, None

    events_out: list[dict] = []
    # The window in front, as each screen step saw it when it was recorded (decision events carry it).
    windows = [str(e["data"].get("window", "")) for e in evs if e["kind"] == "decision"]
    now = {"w": str(req.get("window", ""))}
    real_decide = policy_engine.decide

    def decide(tool, args, *a, **k):
        if windows and now.get("last") is not args:  # the same call decided again after a widening keeps its window
            w = windows.pop(0)
            now["w"] = w or now["w"]
        now["last"] = args
        return real_decide(tool, args, *a, **k)

    patches = [
        (capabilities, "FOREGROUND", lambda: now["w"]),
        (policy_engine, "decide", decide),
        (capabilities, "WINDOW_AT", lambda x, y: None),
        (capabilities, "PAGE_HOST", lambda: str(req.get("page_host", ""))),
        (contracts, "run", contract_run),
        (audit, "record", lambda *a, **k: None),
        (undo, "before", lambda *a, **k: None),
        (undo, "commit", lambda *a, **k: None),
        (proofwork, "wants_proof", lambda text: False),
        (proofwork, "mode", lambda: "off"),
        (agent_mod.Agent, "_take_screen", lambda self: asyncio.sleep(0, True)),
    ]
    saved = [(obj, name, getattr(obj, name)) for obj, name, _ in patches]
    SUSPENDED.set()
    try:
        for obj, name, val in patches:
            setattr(obj, name, val)

        async def go():
            holder = {}

            async def emit(e):
                events_out.append(e)
                if e.get("type") == "confirm_request":
                    ans = answers.pop(0) if answers else False
                    asyncio.get_running_loop().call_soon(holder["a"].resolve_confirm, e["id"], ans)

            a = agent_mod.Agent(emit, brain=_ReplayBrain(model, check), persist=False)
            a.tools = stubs
            holder["a"] = a
            await a.submit(str(req.get("text", "")), files=list(req.get("files") or []) or None)
            await asyncio.wait_for(a.task, timeout)
            return a

        a = asyncio.run(go())
    finally:
        for obj, name, val in saved:
            setattr(obj, name, val)
        SUSPENDED.clear()

    got = []
    for e in events_out:
        if e.get("type") == "tool_result" and e.get("name") in stubs:
            got.append(e)
    replayed = [{"tool": e["name"], "ok": e.get("ok")} for e in got]
    want = _seq_of(evs)
    want_tools = [{"tool": w["tool"], "ok": w["ok"]} for w in want if "tool" in w]
    rep = next((e for e in reversed(events_out) if e.get("type") == "reply"), {})
    decisions = [{"decision": d["name"], "action": d["action"], "rule": d["rule"]} for d in getattr(a, "_decisions", [])]
    want_dec = [w for w in want if "decision" in w]
    diffs = []
    for i in range(max(len(want_tools), len(replayed))):
        w = want_tools[i] if i < len(want_tools) else None
        g = replayed[i] if i < len(replayed) else None
        if w != g:
            diffs.append({"step": i + 1, "recorded": w, "replayed": g})
    for i in range(max(len(want_dec), len(decisions))):
        w = want_dec[i] if i < len(want_dec) else None
        g = decisions[i] if i < len(decisions) else None
        if w != g:
            diffs.append({"decision": i + 1, "recorded": w, "replayed": g})
    same_reply = redact(str(rep.get("text", ""))) == str(reply.get("text", ""))
    if reply and not same_reply:
        diffs.append({"reply": True, "recorded": str(reply.get("text", ""))[:300], "replayed": str(rep.get("text", ""))[:300]})
    return {"ok": True, "same": not diffs and not missing, "diffs": diffs[:50], "missing": missing[:20],
            "tools": len(replayed), "decisions": len(decisions), "reply": str(rep.get("text", ""))[:500]}


# ------------------------------------------------------------------ promote and export

_NAME = re.compile(r"[^a-z0-9_]+")


def regressions_dir() -> Path:
    tests = config.BACKEND_DIR / "tests"
    return (tests / "regressions") if tests.is_dir() else (config.DATA_DIR / "regressions")


def promote(trace_id: str, name: str = "", evs: list[dict] | None = None) -> Path:
    evs = events(trace_id) if evs is None else evs
    if not any(e["kind"] == "request" for e in evs):
        raise ValueError("nothing was recorded for this request")
    slug = _NAME.sub("_", (name or "")[:60].lower()).strip("_") or f"trace_{trace_id[:8]}"
    d = regressions_dir()
    d.mkdir(parents=True, exist_ok=True)
    path = d / f"{slug}.json"
    body = {"name": slug, "trace_id": trace_id, "created": time.strftime("%Y-%m-%d %H:%M"), "events": evs,
            "expected": _seq_of(evs)}
    path.write_text(json.dumps(body, indent=1, ensure_ascii=False, default=str), encoding="utf-8")
    return path


def bundle(trace_id: str, report: dict | None = None) -> bytes:
    """A zip for sharing a problem: events (already redacted), the trace's spans, a replay report, a manifest."""
    evs = events(trace_id)
    spans: Any = None
    with contextlib.suppress(Exception):
        from . import tracing

        st = tracing.store()
        spans = st.get_trace(trace_id) if st is not None else None
    files = {
        "events.jsonl": "\n".join(json.dumps(e, ensure_ascii=False, default=str) for e in evs),
        "trace.json": json.dumps(redact(spans) if spans is not None else None, indent=1, default=str),
        "replay-report.json": json.dumps(report or {}, indent=1, default=str),
    }
    manifest = {"trace_id": trace_id, "made": time.strftime("%Y-%m-%d %H:%M:%S"), "events": len(evs),
                "flags": {k: config._get(k, "") for k in ("JARVIS_SCOPE_LOCK", "JARVIS_CONTRACTS", "JARVIS_POLICY_ENGINE")},
                "sha256": {n: hashlib.sha256(v.encode("utf-8")).hexdigest() for n, v in files.items()}}
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for n, v in files.items():
            z.writestr(n, v)
        z.writestr("manifest.json", json.dumps(manifest, indent=1))
    return buf.getvalue()


def run_isolated(trace_id: str, timeout: float = 90.0) -> dict:
    """The API's replay: a child process with its own throwaway data folder (your settings copied in), so no store
    of the running Zuvo is touched. Returns the report."""
    import os
    import shutil
    import subprocess
    import sys
    import tempfile

    evs = events(trace_id)
    if not evs:
        return {"ok": False, "same": False, "error": "nothing was recorded for this request"}
    with tempfile.TemporaryDirectory(prefix="zuvo-replay-") as tmp:
        for name in (".env", "tool_policy.json"):
            src = config.DATA_DIR / name
            if src.exists():
                shutil.copy2(src, Path(tmp) / name)
        (Path(tmp) / "events.json").write_text(json.dumps(evs, default=str), encoding="utf-8")
        env = {**os.environ, "JARVIS_DATA_DIR": tmp, "JARVIS_REPLAY": "off", "JARVIS_TRACE": "off"}
        try:
            p = subprocess.run([sys.executable, "-m", "app.replay", str(Path(tmp) / "events.json")], cwd=str(config.BACKEND_DIR),
                               env=env, capture_output=True, text=True, timeout=timeout)
        except subprocess.TimeoutExpired:
            return {"ok": False, "same": False, "error": f"the replay took longer than {int(timeout)} s"}
        line = (p.stdout or "").strip().splitlines()[-1:] or [""]
        try:
            return json.loads(line[0])
        except ValueError:
            return {"ok": False, "same": False, "error": ((p.stderr or "replay failed").strip().splitlines() or ["replay failed"])[-1][:300]}


if __name__ == "__main__":  # python -m app.replay <events.json>
    import sys

    logging.basicConfig(level=logging.WARNING)
    data = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
    try:
        out = replay_events(data)
    except Exception as e:  # report, never a traceback on stdout
        out = {"ok": False, "same": False, "error": f"{e.__class__.__name__}: {e}"[:300]}
    print(json.dumps(out, default=str))
