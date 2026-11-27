"""Phase 1 observability: spans, propagation, redaction, the SQLite store (crashes, retention, concurrent writers,
fault injection), detectors, export, and the voice handoff STT -> request -> TTS.

Everything here runs in the cloud copy. NOT VERIFIED ON REAL PC: Windows file locking on traces.db, Defender scans
slowing the writer, the HUD's real /stt and /tts timing.
"""

from __future__ import annotations

import asyncio
import json
import os
import sqlite3
import subprocess
import sys
import textwrap
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from app import config, trace_detect, trace_export, tracing
from app.trace_store import TraceStore

BACKEND = Path(__file__).resolve().parents[1]


def _store() -> TraceStore:
    st = tracing.store()
    assert st is not None
    return st


def _spans(trace_id: str) -> list[dict]:
    st = _store()
    assert st.flush(5)
    got = st.get_trace(trace_id)
    return got["spans"] if got else []


def _raw(path: Path) -> bytes:
    data = b""
    for suffix in ("", "-wal"):
        p = Path(str(path) + suffix)
        if p.exists():
            data += p.read_bytes()
    return data


# ------------------------------------------------------------------ spans and propagation


def test_nested_spans_share_one_trace_and_link_parents():
    with tracing.span("request", "request", source="hud", title="tidy downloads") as root:
        with tracing.span("think", "model") as m:
            with tracing.span("gemini", "model_attempt", provider="gemini") as a:
                pass
        with tracing.span("move_path", "tool") as t:
            pass
    spans = {s["span_id"]: s for s in _spans(root.trace_id)}
    assert set(spans) == {root.span_id, m.span_id, a.span_id, t.span_id}
    assert spans[root.span_id]["parent_id"] is None
    assert spans[m.span_id]["parent_id"] == root.span_id
    assert spans[a.span_id]["parent_id"] == m.span_id
    assert spans[t.span_id]["parent_id"] == root.span_id
    assert all(s["outcome"] == "ok" and s["end"] >= s["start"] for s in spans.values())
    trace = _store().get_trace(root.trace_id)["trace"]
    assert trace["outcome"] == "ok" and trace["title"] == "tidy downloads" and trace["source"] == "hud"


def test_exceptions_pass_through_unchanged_and_mark_the_span():
    class Boom(Exception):
        pass

    with pytest.raises(Boom):
        with tracing.span("request", "request") as root:
            with tracing.span("read_file", "tool"):
                raise Boom("disk said no")
    spans = _spans(root.trace_id)
    tool = next(s for s in spans if s["name"] == "read_file")
    assert tool["outcome"] == "error" and tool["error_class"] == "Boom" and "disk said no" in tool["error"]
    assert _store().get_trace(root.trace_id)["trace"]["outcome"] == "error"


def test_cancelled_coroutine_is_cancelled_not_error():
    async def go():
        async def work():
            with tracing.span("request", "request") as s:
                holder.append(s)
                await asyncio.sleep(10)

        holder: list = []
        t = asyncio.create_task(work())
        await asyncio.sleep(0.01)
        t.cancel()
        with pytest.raises(asyncio.CancelledError):
            await t
        return holder[0]

    s = asyncio.run(go())
    assert _spans(s.trace_id)[0]["outcome"] == "cancelled"


def test_finish_is_final():
    with tracing.span("x", "tool") as s:
        s.finish("cancelled")
        s.set(late=1)
        s.fail("Late")
    d = _spans(s.trace_id)[0]
    assert d["outcome"] == "cancelled" and d["error_class"] is None and "late" not in d["attrs"]


def test_bind_carries_the_trace_into_thread_pools_and_threads():
    pool = ThreadPoolExecutor(2)

    def model_call():
        with tracing.span("attempt", "model_attempt") as s:
            return s

    async def go():
        with tracing.span("request", "request") as root:
            loop = asyncio.get_running_loop()
            inside = await loop.run_in_executor(pool, tracing.bind(model_call))
            unbound = await loop.run_in_executor(pool, model_call)
            out: list = []
            th = threading.Thread(target=tracing.bind(lambda: out.append(model_call())))
            th.start()
            th.join()
        return root, inside, unbound, out[0]

    root, inside, unbound, threaded = asyncio.run(go())
    assert inside.trace_id == root.trace_id and inside.parent_id == root.span_id
    assert threaded.trace_id == root.trace_id
    assert unbound.trace_id != root.trace_id  # documented: work handed to a pool must go through bind()


def test_concurrent_tasks_keep_their_own_parents():
    async def tool(name):
        with tracing.span(name, "tool") as s:
            await asyncio.sleep(0.01)
            with tracing.span(name + ".inner", "plan") as inner:
                pass
            return s, inner

    async def go():
        with tracing.span("request", "request") as root:
            done = await asyncio.gather(*(tool(f"t{i}") for i in range(5)))
        return root, done

    root, done = asyncio.run(go())
    for s, inner in done:
        assert s.parent_id == root.span_id and inner.parent_id == s.span_id


def test_tracing_off_stores_nothing_but_ids_still_flow(monkeypatch):
    monkeypatch.setattr(config, "TRACE_MODE", "off")
    assert tracing.store() is None
    with tracing.span("request", "request") as root:
        with tracing.span("t", "tool") as t:
            assert tracing.current_trace_id() == root.trace_id
    assert t.trace_id == root.trace_id
    monkeypatch.setattr(config, "TRACE_MODE", "on")
    assert _store().get_trace(root.trace_id) is None


# ------------------------------------------------------------------ redaction


def test_secrets_and_sensitive_content_never_reach_the_file(monkeypatch):
    key = "sk-ant-api03-" + "A" * 40
    with tracing.span(
        "request", "request", title="my password is hunter2 and mail bob@example.com, card 4111 1111 1111 1111",
    ) as root:
        with tracing.span("type_text", "tool", **{f"arg_{k}": v for k, v in tracing.redact_args({
            "text": "Dear Sam, the merger closes Friday",
            "path": r"C:\Users\Muneeb\Documents\salary.xlsx",
            "url": f"https://api.example.com/?key={key}",
            "count": 3,
        }).items()}) as t:
            t.fail("ToolFailed", f"Authorization: Bearer {key} rejected")
    st = _store()
    st.flush(5)
    raw = _raw(st.path)
    for leaked in (b"hunter2", b"bob@example.com", b"4111 1111", key.encode(), b"merger closes", b"Muneeb"):
        assert leaked not in raw, leaked
    spans = {s["name"]: s for s in _spans(root.trace_id)}
    assert spans["type_text"]["attrs"]["arg_text"] == "[34 chars]"
    assert spans["type_text"]["attrs"]["arg_count"] == 3
    assert "[user]" in spans["type_text"]["attrs"]["arg_path"]
    title = st.get_trace(root.trace_id)["trace"]["title"]
    assert "[redacted]" in title and "[email]" in title and "[number]" in title


def test_redact_text_is_safe_on_anything():
    assert tracing.redact_text(None) == ""
    assert tracing.redact_text(12345) == "12345"
    assert len(tracing.redact_text("x" * 5000)) <= tracing.MAX_ATTR_CHARS
    assert tracing.redact_text("pin: 4821") == "pin: [redacted]"


# ------------------------------------------------------------------ store: WAL, crash safety, retention


def test_store_uses_wal_and_writes_a_running_row_first(tmp_path):
    st = TraceStore(tmp_path / "t.db", start_writer=False)
    con = sqlite3.connect(tmp_path / "t.db")
    assert con.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
    con.close()
    s = tracing.Span("step", "tool", tracing.new_trace_id(), None)
    st.put_span(s.as_dict())
    st.flush()
    assert st.get_trace(s.trace_id)["spans"][0]["outcome"] == "running"
    s.outcome, s.end = "ok", time.time()
    st.put_span(s.as_dict(), root_end=True)
    # A stale "running" copy arriving late must not undo the finished one.
    late = s.as_dict() | {"outcome": "running", "end": None}
    st.put_span(late)
    st.flush()
    assert st.get_trace(s.trace_id)["spans"][0]["outcome"] == "ok"
    st.close()


_CRASHER = textwrap.dedent(
    """
    import os, sys, time
    sys.path.insert(0, sys.argv[1])
    from app import tracing
    tracing.use_store_path(sys.argv[2])
    with tracing.span("request", "request", title="crash me") as root:
        with tracing.span("think", "model"):
            pass
        with tracing.span("slow tool", "tool"):
            tracing.store().flush(5)
            print(root.trace_id, flush=True)
            os._exit(9)   # the process dies mid-span: no finally, no atexit
    """
)


def test_a_crash_mid_span_leaves_interrupted_spans_and_a_sound_file(tmp_path):
    db = tmp_path / "crash.db"
    script = tmp_path / "crash.py"
    script.write_text(_CRASHER)
    out = subprocess.run([sys.executable, str(script), str(BACKEND), str(db)], capture_output=True, text=True, timeout=60)
    assert out.returncode == 9, out.stderr
    tid = out.stdout.strip().split()[-1]
    st = TraceStore(db, start_writer=False)  # a new start: recovery runs
    got = st.get_trace(tid)
    by = {s["name"]: s for s in got["spans"]}
    assert by["think"]["outcome"] == "ok"
    assert by["slow tool"]["outcome"] == "interrupted" and by["request"]["outcome"] == "interrupted"
    assert by["slow tool"]["error_class"] == "ProcessEnded"
    assert got["trace"]["outcome"] == "interrupted"
    ids = {s["span_id"] for s in got["spans"]}
    assert all(s["parent_id"] in ids for s in got["spans"] if s["parent_id"])
    con = sqlite3.connect(db)
    assert con.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    con.close()
    assert st.status()["recovered"] == 2
    st.close()


_HAMMER = textwrap.dedent(
    """
    import sys
    sys.path.insert(0, sys.argv[1])
    from app import tracing
    tracing.use_store_path(sys.argv[2])
    i = 0
    while True:
        with tracing.span(f"r{i}", "request") as r:
            for j in range(5):
                with tracing.span(f"t{j}", "tool"):
                    pass
        i += 1
        if i == 20:
            print("go", flush=True)
    """
)


def test_kill_during_heavy_writes_never_corrupts_the_file(tmp_path):
    db = tmp_path / "hammer.db"
    script = tmp_path / "hammer.py"
    script.write_text(_HAMMER)
    for _ in range(3):
        p = subprocess.Popen([sys.executable, str(script), str(BACKEND), str(db)], stdout=subprocess.PIPE, text=True)
        assert p.stdout.readline().strip() == "go"
        time.sleep(0.3)
        p.kill()
        p.wait(10)
        con = sqlite3.connect(db)
        assert con.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        orphans = con.execute(
            "SELECT COUNT(*) FROM spans c WHERE c.parent_id IS NOT NULL AND NOT EXISTS "
            "(SELECT 1 FROM spans p WHERE p.span_id = c.parent_id)"
        ).fetchone()[0]
        con.close()
        assert orphans == 0  # a child is never on disk without its parent
    st = TraceStore(db, start_writer=False)
    con = sqlite3.connect(db)
    assert con.execute("SELECT COUNT(*) FROM spans WHERE outcome='running'").fetchone()[0] == 0
    con.close()
    st.close()


def _old_trace(st: TraceStore, age_days: float, n_spans: int = 3, pad: int = 0) -> str:
    tid = tracing.new_trace_id()
    start = time.time() - age_days * 86400
    for i in range(n_spans):
        s = tracing.Span(f"s{i}", "tool", tid, None)
        s.start, s.end, s.outcome = start + i, start + i + 0.5, "ok"
        d = s.as_dict()
        if pad:
            d["attrs"] = {"pad": "x" * pad}
        st.put_span(d, root_end=True)
    return tid


def test_retention_by_age_and_count(tmp_path, monkeypatch):
    monkeypatch.setenv("JARVIS_TRACE_DAYS", "7")
    monkeypatch.setenv("JARVIS_TRACE_MAX", "10")
    st = TraceStore(tmp_path / "r.db", start_writer=False)
    old = [_old_trace(st, 9) for _ in range(3)]
    new = [_old_trace(st, 0.01 * (i + 1)) for i in range(14)]
    st.flush()
    removed = st.prune()
    assert removed == 3 + 4
    left = {t["trace_id"] for t in st.list_traces(200)}
    assert not (left & set(old)) and len(left) == 10
    assert left == set(new[:10])  # the newest ten stay
    con = sqlite3.connect(tmp_path / "r.db")
    assert con.execute("SELECT COUNT(*) FROM spans WHERE trace_id NOT IN (SELECT trace_id FROM traces)").fetchone()[0] == 0
    con.close()
    st.close()


def test_size_cap_keeps_the_file_small(tmp_path, monkeypatch):
    monkeypatch.setenv("JARVIS_TRACE_MAX_MB", "1")
    st = TraceStore(tmp_path / "big.db", start_writer=False)
    for i in range(400):
        _old_trace(st, 0.001 * (400 - i), n_spans=2, pad=1500)  # ~1.4 MB of spans
    st.flush()
    assert st.size_bytes() > 1024 * 1024
    st.prune()
    assert st.size_bytes() <= 1024 * 1024
    assert os.path.getsize(tmp_path / "big.db") <= 1.3 * 1024 * 1024  # freed pages were handed back to the disk
    assert len(st.list_traces(200)) > 50  # pruned oldest-first, not wiped
    st.close()


# ------------------------------------------------------------------ concurrent writers


def test_many_threads_write_through_one_store():
    def worker(n):
        for i in range(100):
            with tracing.span(f"w{n}-{i}", "request"):
                with tracing.span("child", "tool"):
                    pass

    threads = [threading.Thread(target=worker, args=(n,)) for n in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    st = _store()
    assert st.flush(10)
    con = sqlite3.connect(st.path)
    assert con.execute("SELECT COUNT(*) FROM spans").fetchone()[0] == 8 * 100 * 2
    assert con.execute("SELECT COUNT(*) FROM spans WHERE outcome != 'ok'").fetchone()[0] == 0
    con.close()
    assert st.status()["dropped"] == 0 and st.status()["write_errors"] == 0


_WRITER = textwrap.dedent(
    """
    import sys
    sys.path.insert(0, sys.argv[1])
    from app import tracing
    tracing.use_store_path(sys.argv[2])
    for i in range(150):
        with tracing.span(f"p{sys.argv[3]}-{i}", "request"):
            with tracing.span("child", "tool"):
                pass
    st = tracing.store()
    assert st.flush(20)
    print(st.status()["write_errors"], st.status()["dropped"], st.status()["last_error"])
    st.close()
    """
)


def test_several_processes_write_the_same_file(tmp_path):
    db = tmp_path / "shared.db"
    script = tmp_path / "writer.py"
    script.write_text(_WRITER)
    TraceStore(db, start_writer=False).close()  # created once, like the backend does at start
    procs = [
        subprocess.Popen([sys.executable, str(script), str(BACKEND), str(db), str(n)], stdout=subprocess.PIPE, text=True)
        for n in range(4)
    ]
    outs = [p.communicate(timeout=120)[0].split() for p in procs]
    assert all(p.returncode == 0 for p in procs)
    assert all(o[:2] == ["0", "0"] for o in outs), outs
    con = sqlite3.connect(db)
    assert con.execute("SELECT COUNT(*) FROM spans").fetchone()[0] == 4 * 150 * 2
    assert con.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    con.close()


# ------------------------------------------------------------------ fault injection


def test_a_damaged_file_is_moved_aside_not_deleted(tmp_path):
    db = tmp_path / "bad.db"
    db.write_bytes(b"this is not a database" * 100)
    st = TraceStore(db, start_writer=False)
    kept = list(tmp_path.glob("bad.db.corrupt-*"))
    assert kept and kept[0].read_bytes().startswith(b"this is not a database")
    assert st.status()["moved_corrupt"] == 1
    s = tracing.Span("ok", "tool", tracing.new_trace_id(), None)
    st.put_span(s.as_dict())
    st.flush()
    assert st.get_trace(s.trace_id)
    st.close()


def test_write_errors_are_counted_and_pause_writes(tmp_path, monkeypatch):
    st = TraceStore(tmp_path / "w.db", start_writer=False)

    def disk_full(*a, **k):
        raise sqlite3.OperationalError("database or disk is full")

    monkeypatch.setattr(TraceStore, "_apply", staticmethod(disk_full))
    for _ in range(5):
        st.put_span(tracing.Span("x", "tool", tracing.new_trace_id(), None).as_dict())
        st.flush()
    assert st.status()["write_errors"] == 5 and st.status()["paused"]
    st.put_span(tracing.Span("y", "tool", tracing.new_trace_id(), None).as_dict())  # dropped while paused, no raise
    assert st.status()["dropped"] == 1
    st.close()


def test_a_full_queue_drops_instead_of_blocking(tmp_path, monkeypatch):
    import app.trace_store as ts

    monkeypatch.setattr(ts, "QUEUE_MAX", 5)
    st = TraceStore(tmp_path / "q.db", start_writer=False)
    t0 = time.perf_counter()
    for _ in range(50):
        st.put_span(tracing.Span("x", "tool", tracing.new_trace_id(), None).as_dict())
    assert time.perf_counter() - t0 < 0.5
    assert st.status()["dropped"] == 45
    st.close()


def test_store_that_cannot_open_never_breaks_a_request(tmp_path):
    blocker = tmp_path / "not-a-file"
    blocker.mkdir()
    tracing.use_store_path(blocker)  # a folder where the database file should be
    with tracing.span("request", "request") as root:
        with tracing.span("tool", "tool"):
            value = 41 + 1
    assert value == 42 and root.outcome == "ok"
    assert tracing.store() is None
    assert blocker.is_dir() and not list(tmp_path.glob("*.corrupt-*"))  # the folder was left alone


def test_store_errors_inside_tracing_are_swallowed(monkeypatch):
    st = _store()

    def explode(*a, **k):
        raise RuntimeError("store exploded")

    monkeypatch.setattr(st, "put_span", explode)
    with tracing.span("request", "request") as root:
        pass
    assert root.outcome == "ok"


def test_a_broken_alert_listener_is_ignored():
    def bad(_a):
        raise RuntimeError("listener bug")

    trace_detect.add_listener(bad)
    try:
        for _ in range(3):
            with pytest.raises(ValueError):
                with tracing.span("flaky", "tool"):
                    raise ValueError("nope")
        assert any(a["kind"] == "repeated_failure" for a in trace_detect.recent())
    finally:
        trace_detect.remove_listener(bad)


# ------------------------------------------------------------------ model calls: failover, retries, tokens, cost


def test_brain_failover_records_each_attempt_with_tokens_and_cost(monkeypatch):
    from app import providers
    from app.providers import AssistantTurn, Brain, ProviderUnavailable

    class Down:
        name, label, model, configured = "groq", "Groq", "llama-3.3-70b-versatile", True

        def complete(self, *a):
            raise ProviderUnavailable("Groq busy (429)", cooldown=30)

    class Up:
        name, label, model, configured = "gemini", "Gemini", "gemini-2.5-flash", True

        def complete(self, *a):
            return AssistantTurn("hi", provider="gemini", model="gemini-2.5-flash", usage={"in": 1000, "out": 200})

    b = Brain.__new__(Brain)
    b.providers, b._benched_until, b.last_provider = [Down(), Up()], {}, ""
    with tracing.span("think", "model") as m:
        b.complete("sys", [], [])
    spans = _spans(m.trace_id)
    attempts = [s for s in spans if s["kind"] == "model_attempt"]
    assert [a["provider"] for a in attempts] == ["groq", "gemini"]
    assert attempts[0]["outcome"] == "error" and attempts[0]["error_class"] == "ProviderUnavailable"
    ok = attempts[1]
    assert ok["tokens_in"] == 1000 and ok["tokens_out"] == 200
    assert ok["cost_usd"] == pytest.approx((1000 * 0.30 + 200 * 2.50) / 1e6)
    think = next(s for s in spans if s["kind"] == "model")
    assert think["retries"] == 1
    listed = _store().list_traces_by_id(m.trace_id)[0]
    assert listed["model_calls"] == 2 and listed["tokens"] == 1200 and listed["cost_usd"] == pytest.approx(ok["cost_usd"])
    assert providers  # imported for the patch target names


def test_unknown_model_cost_is_none_not_a_guess():
    assert tracing.estimate_cost("acme", "mystery-9", 100, 100) is None
    assert tracing.estimate_cost("ollama", "llama3.2", 100, 100) == 0.0
    assert tracing.estimate_cost("openrouter", "meta/llama-3.1-8b:free", 100, 100) == 0.0
    assert tracing.price_for("gemini", "gemini-2.5-flash-lite-preview")[0] == 0.10  # longest prefix wins


def test_provider_parsers_read_usage():
    from app.providers import AnthropicProvider, GeminiProvider

    g = GeminiProvider.__new__(GeminiProvider)
    g.name = "gemini"
    turn = g._parse(
        {"candidates": [{"content": {"parts": [{"text": "ok"}]}}], "usageMetadata": {"promptTokenCount": 12, "candidatesTokenCount": 3, "thoughtsTokenCount": 2}},
        "gemini-2.5-flash",
    )
    assert turn.usage == {"in": 12, "out": 5}
    a = AnthropicProvider.__new__(AnthropicProvider)
    a.name, a.model = "anthropic", "claude-sonnet-4-5"
    turn = a._parse({"content": [{"type": "text", "text": "hi"}], "usage": {"input_tokens": 7, "output_tokens": 9}})
    assert turn.usage == {"in": 7, "out": 9}
    turn = g._parse({"candidates": [{"content": {"parts": [{"text": "ok"}]}}]}, "gemini-2.5-flash")
    assert turn.usage == {}  # no counts sent: none invented


# ------------------------------------------------------------------ the agent: one trace per request


def test_agent_request_is_one_trace_with_model_and_tool_spans(tmp_path, monkeypatch):
    from app import agent as agent_mod
    from app import db, memory
    from app.providers import AssistantTurn, ToolCall

    monkeypatch.setattr(memory, "DB_PATH", tmp_path / "m.db")
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "a.db")
    monkeypatch.setattr(config, "VERIFY", "off")

    class Brain:
        current = type("P", (), {"supports_vision": True})()
        last_provider = "fake"

        def __init__(self):
            self.turns = [
                AssistantTurn("", [ToolCall("c1", "remember", {"fact": "likes tea"})], provider="fake", model="m1"),
                AssistantTurn("Noted.", provider="fake", model="m1"),
            ]

        def complete(self, *a):
            with tracing.span("fake", "model_attempt", provider="fake") as sp:
                sp.usage("fake", "m1", 10, 2)
                return self.turns.pop(0)

        def status(self):
            return []

    events: list = []

    async def go():
        async def emit(e):
            events.append(e)

        a = agent_mod.Agent(emit, brain=Brain())
        await a.submit("I like tea")
        await a.task
        return a

    a = asyncio.run(go())
    reply = next(e for e in events if e["type"] == "reply")
    tid = reply["trace_id"]
    assert tid == a.trace_id and tracing.valid_trace_id(tid)
    spans = _spans(tid)
    kinds = [s["kind"] for s in spans]
    assert kinds.count("request") == 1 and kinds.count("model") == 2 and kinds.count("model_attempt") == 2
    tool = next(s for s in spans if s["kind"] == "tool")
    assert tool["name"] == "remember" and tool["outcome"] == "ok" and tool["attrs"]["arg_fact"] == "likes tea"
    root = next(s for s in spans if s["kind"] == "request")
    model_spans = [s for s in spans if s["kind"] == "model"]
    assert all(s["parent_id"] == root["span_id"] for s in model_spans + [tool])
    attempts = [s for s in spans if s["kind"] == "model_attempt"]
    assert {s["parent_id"] for s in attempts} == {s["span_id"] for s in model_spans}  # bind() carried the trace


def test_agent_declined_tool_is_cancelled_with_its_wait_recorded(tmp_path, monkeypatch):
    from app import agent as agent_mod
    from app import db, memory
    from app.providers import AssistantTurn, ToolCall

    monkeypatch.setattr(memory, "DB_PATH", tmp_path / "m.db")
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "a.db")
    monkeypatch.setattr(config, "CONFIRM_LEVEL", "normal")
    monkeypatch.setattr(config, "CONFIRM_TIMEOUT_SECONDS", 2)
    monkeypatch.setattr(config, "VERIFY", "off")

    class Brain:
        current = type("P", (), {"supports_vision": True})()

        def __init__(self):
            self.turns = [
                AssistantTurn("", [ToolCall("c1", "close_app", {"name": "chrome"})], provider="fake"),
                AssistantTurn("Leaving it open.", provider="fake"),
            ]

        def complete(self, *a):
            return self.turns.pop(0)

        def status(self):
            return []

    async def go():
        a = None

        async def emit(e):
            if e["type"] == "confirm_request":
                a.resolve_confirm(e["id"], False)

        a = agent_mod.Agent(emit, brain=Brain())
        await a.submit("close chrome")
        await a.task
        return a

    a = asyncio.run(go())
    spans = _spans(a.trace_id)
    tool = next(s for s in spans if s["name"] == "close_app")
    assert tool["outcome"] == "cancelled" and tool["error_class"] == "Declined"
    assert tool["attrs"]["approval"] == "no" and tool["attrs"]["wait_ms"] >= 0
    approval = next(s for s in spans if s["kind"] == "approval")
    assert approval["parent_id"] == tool["span_id"]


def test_proof_commit_joins_the_request_trace_later(tmp_path, monkeypatch):
    from app import proofs

    monkeypatch.setattr(proofs, "_commit_files", lambda p: {"after": [{"ok": True}], "undo_id": 1, "applied": 1, "ok": True})
    monkeypatch.setattr(proofs, "_discard", lambda p: None)
    with tracing.span("request", "request") as root:
        p = proofs.create("tidy", {"verdict": "pass", "reasons": ["fine"]})
    assert p["trace_id"] == root.trace_id
    out = proofs.decide(p["id"], True, by="HUD")  # later, outside any span (the HUD's Approve button)
    assert out["status"] == "committed"
    commit = next(s for s in _spans(root.trace_id) if s["kind"] == "commit")
    assert commit["parent_id"] is None and commit["attrs"]["status"] == "committed" and commit["outcome"] == "ok"


# ------------------------------------------------------------------ voice: STT -> request -> TTS


def test_voice_handoff_adopts_only_fresh_unclaimed_stt(monkeypatch):
    tid = tracing.new_trace_id()
    tracing.stt_done(tid)
    assert tracing.adopt_stt() == tid
    assert tracing.adopt_stt() is None  # taken once
    tracing.stt_done(tid)
    monkeypatch.setattr(tracing, "STT_ADOPT_SECONDS", -1)
    assert tracing.adopt_stt() is None  # too old


def test_stt_and_tts_endpoints_join_one_trace(monkeypatch):
    from fastapi.testclient import TestClient

    from app import audio_front, main, security, voice

    monkeypatch.setattr(audio_front, "clean", lambda audio, mode: (audio, True))
    monkeypatch.setattr(voice, "transcribe_for", lambda audio, mode: "open notepad")

    async def fake_tts(text, v=None, rate=None):
        return b"ID3audio"

    monkeypatch.setattr(voice, "synthesize", fake_tts)
    monkeypatch.setattr(config, "TTS_ENABLED", True)
    c = TestClient(main.app, base_url="http://127.0.0.1:8000")
    h = {"X-Jarvis-Token": security.AUTH_TOKEN or ""}
    r = c.post("/stt?mode=command", content=b"RIFF....", headers=h)
    assert r.status_code == 200, r.text
    tid = r.json()["trace_id"]
    assert tracing.valid_trace_id(tid)
    assert tracing.adopt_stt() == tid  # the voice chat that follows would join this trace
    r = c.post("/tts", json={"text": "Opening Notepad.", "trace_id": tid}, headers=h)
    assert r.status_code == 200
    spans = _spans(tid)
    assert [s["kind"] for s in spans] == ["stt", "tts"]
    assert spans[0]["attrs"]["purpose"] == "command" and spans[0]["attrs"]["chars"] == len("open notepad")
    got = c.get(f"/api/traces/{tid}", headers=h).json()
    assert got["trace"]["trace_id"] == tid and len(got["spans"]) == 2
    assert c.get(f"/api/traces/{tid}").status_code in (401, 403)


def test_stt_failure_is_an_error_span(monkeypatch):
    from fastapi.testclient import TestClient

    from app import audio_front, main, security, voice

    monkeypatch.setattr(audio_front, "clean", lambda audio, mode: (audio, True))

    def broken(audio):
        raise ConnectionError("whisper offline")

    monkeypatch.setattr(voice, "transcribe", broken)
    c = TestClient(main.app, base_url="http://127.0.0.1:8000")
    r = c.post("/stt", content=b"RIFF", headers={"X-Jarvis-Token": security.AUTH_TOKEN or ""})
    assert r.status_code == 503
    _store().flush(5)
    failed = _store().list_traces(5, failures_only=True)
    assert failed and failed[0]["errors"] == 1
    span = _store().get_trace(failed[0]["trace_id"])["spans"][0]
    assert span["error_class"] == "ConnectionError" and "whisper offline" in span["error"]


# ------------------------------------------------------------------ detectors


def _fake(kind="tool", name="x", outcome="ok", dur=10.0, **kw):
    return {"kind": kind, "name": name, "outcome": outcome, "duration_ms": dur, "trace_id": "t" * 32, "attrs": {}, **kw}


def test_slow_step_absolute_and_relative():
    assert trace_detect.observe(_fake("stt", "speech to text", dur=9000), now=0)[0]["kind"] == "slow_step"
    assert trace_detect.observe(_fake("stt", "speech to text", dur=9500), now=1) == []  # cooldown
    for i in range(25):
        trace_detect.observe(_fake("tool", "read_file", dur=300), now=10 + i)
    got = trace_detect.observe(_fake("tool", "read_file", dur=3000), now=50)
    assert got and "usually under" in got[0]["detail"]


def test_waiting_for_approval_is_not_slowness():
    s = _fake("tool", "delete_path", dur=120000)
    s["attrs"] = {"wait_ms": 119000}
    assert trace_detect.observe(s, now=0) == []


def test_repeated_failure_needs_three_in_the_window():
    f = _fake("tool", "click_element", outcome="error", error_class="NotFound")
    assert trace_detect.observe(f, now=0) == []
    assert trace_detect.observe(f, now=1) == []
    assert trace_detect.observe(_fake("tool", "click_element", outcome="error", error_class="Timeout"), now=2) == []
    got = trace_detect.observe(f, now=3)
    assert got and got[0]["kind"] == "repeated_failure" and got[0]["severity"] == "warn"
    trace_detect.reset()
    for t in (0, 400, 800):  # spread over more than ten minutes
        assert trace_detect.observe(f, now=t) == []


def test_provider_flapping():
    out = []
    for i, ok in enumerate([True, False, True, False, True]):
        out += trace_detect.observe(_fake("model_attempt", "groq", outcome="ok" if ok else "error", provider="groq"), now=i)
    assert any(a["kind"] == "provider_flapping" and "groq" in a["title"] for a in out)


def test_alerts_can_be_silenced(monkeypatch):
    monkeypatch.setenv("JARVIS_TRACE_ALERTS", "off")
    assert trace_detect.observe(_fake("stt", dur=99999), now=0) == []


def test_alerts_are_saved_for_the_trace_view():
    trace_detect.observe(_fake("stt", "speech to text", dur=9000), now=0)
    items = trace_export.alerts()
    assert items and items[0]["kind"] == "slow_step" and items[0]["acked"] is False
    _store().ack_alerts()
    assert trace_export.alerts()[0]["acked"] is True


# ------------------------------------------------------------------ export


def test_export_bundle_is_valid_checksummed_and_redacted(tmp_path):
    with tracing.span("request", "request", title="send it to ann@corp.com") as root:
        with tracing.span("web_search", "tool", arg_query="weather"):
            pass
    res = trace_export.export(root.trace_id, folder=tmp_path)
    assert res["ok"] and res["spans"] == 2
    b = json.loads(Path(res["path"]).read_text(encoding="utf-8"))
    trace_export.TraceBundle.model_validate(b)
    assert b["format"] == "jarvis-trace" and b["version"] == 1
    assert trace_export.digest(b) == b["sha256"]
    assert "ann@corp.com" not in json.dumps(b)
    b["spans"][0]["name"] = "edited"
    assert trace_export.digest(b) != b["sha256"]  # tampering is visible
    assert not list(tmp_path.glob("*.part"))


def test_export_of_a_missing_or_bad_id():
    assert trace_export.export("0" * 32)["ok"] is False
    assert trace_export.get_trace("../../etc/passwd") is None
    assert trace_export.bundle("DROP TABLE spans") is None


def test_list_filters_failures():
    with tracing.span("fine", "request"):
        pass
    with pytest.raises(RuntimeError):
        with tracing.span("broken", "request"):
            raise RuntimeError("x")
    with tracing.span("partly", "request"):
        with tracing.span("t", "tool") as t:
            t.fail("ToolFailed", "no")
    all_items = trace_export.list_traces(10)["items"]
    failed = trace_export.list_traces(10, failures_only=True)["items"]
    assert len(all_items) == 3 and len(failed) == 2


def test_metrics_count_spans_and_latency():
    tracing.reset_metrics()
    for _ in range(3):
        with tracing.span("t", "tool"):
            pass
    m = tracing.metrics()
    assert m["spans"]["tool.ok"] == 3 and m["latency"]["tool"]["n"] == 3 and m["store"]["written"] >= 0


def test_background_listening_is_saved_only_when_it_becomes_a_request():
    with tracing.span("speech to text", "stt", lazy=True, purpose="listen") as ambient:
        pass
    tracing.stt_done(ambient.trace_id)
    with tracing.span("speech to text", "stt", lazy=True, purpose="listen") as wake:
        pass
    tracing.stt_done(wake.trace_id)
    st = _store()
    st.flush(5)
    assert st.get_trace(ambient.trace_id) is None and st.get_trace(wake.trace_id) is None
    assert tracing.claim_stt(wake.trace_id) == wake.trace_id  # the HUD said this clip became the chat
    st.flush(5)
    assert st.get_trace(ambient.trace_id) is None  # the room noise before it was never written
    assert [s["kind"] for s in st.get_trace(wake.trace_id)["spans"]] == ["stt"]


def test_failed_background_listening_is_still_saved():
    with pytest.raises(ConnectionError):
        with tracing.span("speech to text", "stt", lazy=True, purpose="listen") as s:
            raise ConnectionError("offline")
    assert _spans(s.trace_id)[0]["outcome"] == "error"
