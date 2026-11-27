"""
Soak checks: run the long-lived parts many times over and make sure memory stays flat.

Jarvis runs for days. Anything that keeps one more item per request (a screenshot, a finished job, a cache
entry) turns into a slow leak, so each structure that grows is driven far past its cap here and checked.
"""

import asyncio
import gc
import time
import tracemalloc

import pytest

from app import agent as agent_mod
from app import config, db, jobs, learning, memory
from app.providers import AssistantTurn, ToolCall
from app.tools import REGISTRY, Tool, ToolResult

FAKE_SHOT = "A" * 120_000  # a screenshot-sized base64 blob


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    monkeypatch.setattr(memory, "DB_PATH", tmp_path / "m.db")
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "a.db")
    monkeypatch.setattr(config, "CONFIRM_LEVEL", "normal")


class LoopingBrain:
    """Every request: look at the screen, read a long page, then answer."""

    def __init__(self):
        self.current = type("P", (), {"supports_vision": True})()
        self.n = 0

    def complete(self, system, messages, tools):
        self.n += 1
        if self.n % 3 == 1:
            return AssistantTurn("", [ToolCall(f"s{self.n}", "soak_look", {})], provider="fake")
        if self.n % 3 == 2:
            return AssistantTurn("", [ToolCall(f"r{self.n}", "soak_read", {})], provider="fake")
        return AssistantTurn("Done.", provider="fake")

    def status(self):
        return []


def test_agent_conversation_stays_bounded(monkeypatch):
    monkeypatch.setitem(
        REGISTRY,
        "soak_look",
        Tool("soak_look", "", {"type": "object", "properties": {}}, lambda **a: ToolResult("ok", image_b64=FAKE_SHOT)),
    )
    monkeypatch.setitem(
        REGISTRY,
        "soak_read",
        Tool("soak_read", "", {"type": "object", "properties": {}}, lambda **a: ToolResult("word " * 5000)),
    )
    monkeypatch.setattr(memory, "add_conversation_turn", lambda *a, **k: None, raising=False)

    async def emit(_e):
        pass

    async def go(a, n):
        for i in range(n):
            await a.submit(f"request {i}")
            await a.task

    a = agent_mod.Agent(emit, brain=LoopingBrain())
    asyncio.run(go(a, 20))  # warm up: caches, pools, imports
    gc.collect()
    tracemalloc.start()
    base, _ = tracemalloc.get_traced_memory()
    asyncio.run(go(a, 150))
    gc.collect()
    after, _ = tracemalloc.get_traced_memory()
    tracemalloc.stop()

    assert len(a.history) <= agent_mod.MAX_HISTORY_MESSAGES * 2
    shots = [m for m in a.history if m.get("image_b64")]
    assert len(shots) <= agent_mod.MAX_ATTACHED_PICTURES
    big_tools = [m for m in a.history if m["role"] == "tool" and len(m["content"]) > agent_mod.MAX_TOOL_TEXT_IN_HISTORY + 200]
    assert len(big_tools) <= 3  # only the latest request keeps full tool text
    growth = after - base
    assert growth < 3 * 1024 * 1024, f"memory grew {growth / 1e6:.1f} MB over 150 requests"


def test_finished_jobs_release_their_agent_and_are_forgotten(monkeypatch):
    class Brain:
        current = type("P", (), {"supports_vision": False})()

        def complete(self, *a, **k):
            return AssistantTurn("finished", provider="fake")

        def status(self):
            return []

    async def broadcast(_e):
        pass

    async def go():
        m = jobs.JobManager(broadcast, Brain())
        started = []
        for i in range(jobs.JobManager.KEEP_FINISHED + 25):
            j = await m.start(f"task {i}", announce=False)
            await j.runner
            started.append(j)
        return m, started

    m, started = asyncio.run(go())
    assert len(m.jobs) <= jobs.JobManager.KEEP_FINISHED
    assert all(j.agent is None for j in started)


def test_habit_cache_is_bounded(monkeypatch):
    monkeypatch.setattr(learning, "noticed_habit", lambda: ("open my mail", 3))
    monkeypatch.setattr(memory, "kv_get", lambda *a, **k: "[]")
    monkeypatch.setattr(memory, "kv_set", lambda *a, **k: None)
    learning._offered_cache.clear()
    for i in range(500):
        learning.habit_block(f"request number {i}")
    assert len(learning._offered_cache) <= 64


def test_audit_log_is_pruned_and_redacts(monkeypatch):
    monkeypatch.setattr(db, "MAX_LOG_ACTIONS", 100)
    run = db.start_run("soak")
    for i in range(250):
        db.log_action(run, i, "", "type_text", '{"text": "hunter2-password"}', "typed")
    db.log_action(run, 999, "", "read_file", "{}", "key gsk_" + "b" * 40)
    old = time.time() - 40 * 86400
    conn = db.get_conn()
    conn.execute("UPDATE actions SET created_at = ? WHERE step < 10", (old,))
    conn.commit()
    conn.close()
    db.prune()
    conn = db.get_conn()
    rows = conn.execute("SELECT action_json, result FROM actions").fetchall()
    conn.close()
    assert len(rows) <= 100
    assert not any("hunter2" in r[0] for r in rows)
    assert not any("gsk_" in r[1] for r in rows)


def test_heads_up_memory_is_bounded():
    from app import headsup

    w = headsup.Watcher(lambda *_: None, busy=lambda: False)
    now = time.time()
    for i in range(2000):
        w.seen[f"fp{i}"] = now - 7 * 3600  # long expired
    w._fresh("new", now)
    assert len(w.seen) < 50
