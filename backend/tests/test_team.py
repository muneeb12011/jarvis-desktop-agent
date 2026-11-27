"""Teams of parallel agents: plan checking, the screen lease, parallel runs, dependencies, failure, cancel."""

import asyncio
import json
import threading
import time

import pytest

from app import config, db, memory, team, tools
from app.agent import Agent
from app.providers import AssistantTurn, ToolCall
from app.screen_lease import LEASE, ScreenLease
from app.tools import Tool, ToolResult


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    monkeypatch.setattr(memory, "DB_PATH", tmp_path / "m.db")
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "a.db")
    monkeypatch.setattr(config, "CONFIRM_LEVEL", "normal")
    monkeypatch.setattr(config, "VERIFY", "off")
    monkeypatch.setattr(team, "MANAGER", None)
    tools.load_all()
    LEASE.reset()
    yield
    LEASE.reset()


class TeamBrain:
    """Answers like a model would, by role: planner, helper (by part title) or merger. Thread-safe."""

    def __init__(self, plan=None, worker=None, merge="All parts combined."):
        self.plan = plan
        self.worker = worker or (lambda title, task: f"Result of {title}.")
        self.merge = merge
        self.calls: list[str] = []
        self.lock = threading.Lock()
        self.current = type("P", (), {"supports_vision": True})()

    def complete(self, system, messages, specs):
        with self.lock:
            self.calls.append(system[:20])
        if system.startswith(team.PLAN_PROMPT[:40]):
            return AssistantTurn("```json\n" + json.dumps(self.plan) + "\n```", provider="t")
        if system.startswith(team.MERGE_PROMPT[:40]):
            return AssistantTurn(self.merge, provider="t")
        title = system.split("Your part: ", 1)[1].split("\n", 1)[0]
        task = messages[-1]["text"]
        out = self.worker(title, task)
        return out if isinstance(out, AssistantTurn) else AssistantTurn(out, provider="t")

    def status(self):
        return []


def manager(brain, sent=None, finished=None, **kw):
    async def broadcast(e):
        if sent is not None:
            sent.append(e)

    return team.TeamManager(broadcast, brain, on_finished=(finished.append if finished is not None else None), **kw)


async def until_done(t, timeout=10.0):
    end = time.time() + timeout
    while t.live and time.time() < end:
        await asyncio.sleep(0.02)
    assert not t.live, f"team still {t.status}"


# ---------------------------------------------------------------- plans


def test_parse_plan_tolerates_fences_and_chatter():
    title, parts = team.parse_plan('Sure!\n```json\n{"title": "Laptops", "parts": [{"task": "x"}]}\n```\nDone.')
    assert title == "Laptops" and parts == [{"task": "x"}]
    assert team.parse_plan("no json here") == ("", [])
    assert team.parse_plan("{broken") == ("", [])
    assert team.parse_plan('[{"task": "a"}, "junk"]')[1] == [{"task": "a"}]


def test_build_parts_cleans_up_a_bad_plan():
    raw = [
        {"id": "A", "title": "One", "task": "do one", "after": ["A", "zzz"]},  # self + unknown reference
        {"id": "two!", "title": "Two", "task": "do two", "after": ["A"]},
        {"id": "c", "task": ""},  # no instructions
        {"id": "d", "task": "four", "after": "A"},
    ]
    parts = team.build_parts(raw, "goal")
    assert [p.task for p in parts] == ["do one", "do two", "four"]
    assert parts[0].after == []
    assert parts[1].id == "two" and parts[1].after == ["a"]
    assert parts[2].after == ["a"]
    dup = team.build_parts([{"id": "x", "task": "1"}, {"id": "x", "task": "2"}], "goal")
    assert len({p.id for p in dup}) == 2


def test_build_parts_breaks_cycles_and_caps_count():
    raw = [{"id": "a", "task": "1", "after": ["b"]}, {"id": "b", "task": "2", "after": ["a"]}]
    parts = team.build_parts(raw, "goal")
    assert not (parts[0].after and parts[1].after)  # at least one edge of the cycle is gone
    many = [{"task": str(n)} for n in range(20)]
    assert len(team.build_parts(many, "goal", limit=5)) == 5


def test_empty_plan_means_one_part_with_the_whole_goal():
    parts = team.build_parts([], "write the report")
    assert len(parts) == 1 and parts[0].task == "write the report"


# ---------------------------------------------------------------- the screen lease


def test_lease_is_reentrant_fair_and_puts_you_first():
    async def go():
        lease = ScreenLease()
        order = []
        await lease.acquire("x", "helper x")
        await lease.acquire("x", "helper x")  # holder doesn't wait on itself

        async def want(owner, prio=False):
            await lease.acquire(owner, owner, priority=prio)
            order.append(owner)
            await asyncio.sleep(0.01)
            lease.release(owner)

        a = asyncio.create_task(want("a"))
        b = asyncio.create_task(want("b"))
        await asyncio.sleep(0.01)
        you = asyncio.create_task(want("you", prio=True))
        await asyncio.sleep(0.01)
        assert lease.status()["waiting"] == ["you", "a", "b"]
        lease.release("x")
        await asyncio.gather(a, b, you)
        return order, lease

    order, lease = asyncio.run(go())
    assert order == ["you", "a", "b"]
    assert lease.holder == "" and lease.status()["waiting"] == []


def test_lease_survives_cancelled_waiters():
    async def go():
        lease = ScreenLease()
        await lease.acquire("x", "x")
        gone = asyncio.create_task(lease.acquire("gone", "gone"))
        nxt = asyncio.create_task(lease.acquire("next", "next"))
        await asyncio.sleep(0.01)
        gone.cancel()
        await asyncio.sleep(0.01)
        lease.release("x")
        await asyncio.wait_for(nxt, 1)
        held = lease.holder
        lease.release("next")
        lease.release("next")  # twice is harmless
        lease.release("nobody")
        return held, lease.holder

    assert asyncio.run(go()) == ("next", "")


def test_two_agents_never_interleave_screen_actions():
    """Without the lease, A-click, B-click, A-type would happen. With it, each agent's sequence stays whole."""
    log = []

    def fake(label):
        def run(step: str) -> ToolResult:
            log.append((label, step))
            time.sleep(0.02)
            return ToolResult("ok")

        return run

    class SlowBrain:
        def __init__(self, label):
            self.turns = [
                AssistantTurn("", [ToolCall(f"{label}1", "fake_click", {"step": "1"})], provider="t"),
                AssistantTurn("", [ToolCall(f"{label}2", "fake_click", {"step": "2"})], provider="t"),
                AssistantTurn("", [ToolCall(f"{label}3", "fake_click", {"step": "3"})], provider="t"),
                AssistantTurn("done", provider="t"),
            ]
            self.current = type("P", (), {"supports_vision": True})()

        def complete(self, system, messages, specs):
            time.sleep(0.03)  # gives the other agent every chance to cut in
            return self.turns.pop(0)

        def status(self):
            return []

    async def go():
        async def emit(e):
            pass

        agents = []
        for label in ("A", "B"):
            a = Agent(emit, brain=SlowBrain(label), persist=False, allow_gui=True)
            a.tools = {
                **a.tools,
                "fake_click": Tool("fake_click", "", {"type": "object", "properties": {}}, fake(label), ui_thread=True),
            }
            agents.append(a)
        for a in agents:
            await a.submit("go")
        await asyncio.gather(*(a.task for a in agents))
        return LEASE.holder

    holder = asyncio.run(go())
    owners = [who for who, _ in log]
    assert len(owners) == 6
    assert owners in (["A"] * 3 + ["B"] * 3, ["B"] * 3 + ["A"] * 3)
    assert holder == ""  # released when the requests ended


# ---------------------------------------------------------------- running a team


def test_independent_parts_really_run_at_the_same_time():
    together = threading.Barrier(3, timeout=5)  # only passes if all three helpers are inside the model at once

    def worker(title, task):
        together.wait()
        return f"{title}: found it."

    plan = {
        "title": "Compare three",
        "parts": [{"id": c, "title": f"Look up {c}", "task": f"research {c}"} for c in "abc"],
    }
    brain = TeamBrain(plan=plan, worker=worker, merge="A, B and C compared.")
    finished, sent = [], []

    async def go():
        mgr = manager(brain, sent, finished, parallel=3)
        t = await mgr.start("compare a, b and c")
        await until_done(t)
        return t

    t = asyncio.run(go())
    assert t.status == "done", t.result
    assert t.title == "Compare three"
    assert [p.status for p in t.parts] == ["done"] * 3
    assert t.result == "A, B and C compared."
    assert finished == [t]
    assert all(p.agent is None for p in t.parts)  # conversations freed
    events = [e for e in sent if e["type"] == "team"]
    assert events[-1]["team"]["status"] == "done"
    assert any(e.get("type") == "reminder" for e in sent)


def test_a_part_gets_the_results_it_waits_for():
    seen = {}

    def worker(title, task):
        seen[title] = task
        return "Prices: X $10, Y $12." if title == "Prices" else "Draft written."

    parts = [
        {"id": "p", "title": "Prices", "task": "find prices"},
        {"id": "w", "title": "Write", "task": "write the summary", "after": ["p"]},
    ]
    brain = TeamBrain(worker=worker)

    async def go():
        t = await manager(brain).start("prices then summary", parts=parts)
        await until_done(t)
        return t

    t = asyncio.run(go())
    assert t.status == "done"
    assert "Prices: X $10, Y $12." in seen["Write"]
    assert not any(c.startswith(team.PLAN_PROMPT[:20]) for c in brain.calls)  # given parts: no planner call


def test_a_failed_part_skips_what_depends_on_it_but_not_the_rest():
    def worker(title, task):
        if title == "Broken":
            raise RuntimeError("provider down")
        return f"{title} ok"

    parts = [
        {"id": "a", "title": "Broken", "task": "x"},
        {"id": "b", "title": "Needs broken", "task": "y", "after": ["a"]},
        {"id": "c", "title": "Fine", "task": "z"},
    ]

    async def go():
        t = await manager(TeamBrain(worker=worker)).start("goal", parts=parts)
        await until_done(t)
        return t

    t = asyncio.run(go())
    status = {p.title: p.status for p in t.parts}
    assert status == {"Broken": "failed", "Needs broken": "skipped", "Fine": "done"}
    assert t.status == "done"  # one part worked, so there's an answer (the merge says what failed)


def test_bad_planner_output_still_runs_the_whole_goal():
    brain = TeamBrain(plan="not json at all", worker=lambda title, task: f"did: {task}")

    async def go():
        t = await manager(brain).start("tidy my downloads")
        await until_done(t)
        return t

    t = asyncio.run(go())
    assert len(t.parts) == 1 and t.status == "done"
    assert t.result == "did: tidy my downloads"


def test_cancel_stops_every_helper():
    release = threading.Event()

    def worker(title, task):
        release.wait(5)
        return "late"

    parts = [{"title": f"P{n}", "task": "slow"} for n in range(3)]

    async def go():
        mgr = manager(TeamBrain(worker=worker), parallel=2)
        t = await mgr.start("goal", parts=parts)
        await asyncio.sleep(0.2)
        assert await mgr.cancel(t.id)
        release.set()
        await until_done(t)
        assert not await mgr.cancel(t.id)
        return t

    t = asyncio.run(go())
    assert t.status == "cancelled"
    assert all(p.status == "cancelled" for p in t.parts)
    assert all(p.agent is None for p in t.parts)


def test_screen_parts_take_turns_and_web_parts_dont_wait():
    spans = {}
    lock = threading.Lock()

    def worker(title, task):
        start = time.time()
        time.sleep(0.15)
        with lock:
            spans[title] = (start, time.time())
        return "ok"

    parts = [
        {"title": "Screen one", "task": "s1", "screen": True},
        {"title": "Screen two", "task": "s2", "screen": True},
        {"title": "Web", "task": "w"},
    ]

    async def go():
        t = await manager(TeamBrain(worker=worker), parallel=3).start("goal", parts=parts)
        await until_done(t)
        return t

    t = asyncio.run(go())
    assert t.status == "done"
    s1, s2, w = spans["Screen one"], spans["Screen two"], spans["Web"]
    assert s1[1] <= s2[0] or s2[1] <= s1[0]  # never both on the screen
    assert w[0] < max(s1[1], s2[1])  # the web part didn't queue behind them


def test_part_time_limit():
    release = threading.Event()

    def worker(title, task):
        release.wait(5)
        return "too late"

    async def go():
        t = await manager(TeamBrain(worker=worker), part_timeout_s=0.3).start("goal", parts=[{"task": "slow"}])
        await asyncio.sleep(0.6)
        release.set()
        await until_done(t)
        return t

    t = asyncio.run(go())
    assert t.parts[0].status == "failed"
    assert "out of time" in t.parts[0].result.lower()


def test_helpers_cannot_start_more_teams_or_jobs():
    async def go():
        mgr = manager(TeamBrain())
        seen = {}
        orig_brief = mgr._brief

        def brief(t, part):
            seen["tools"] = set(part.agent.tools)
            return orig_brief(t, part)

        mgr._brief = brief
        t = await mgr.start("goal", parts=[{"task": "x"}])
        await until_done(t)
        return seen["tools"]

    names = asyncio.run(go())
    assert "start_team" not in names and "start_background_job" not in names
    assert "start_team" in tools.load_all()


def test_old_teams_are_forgotten():
    async def go():
        mgr = manager(TeamBrain())
        for n in range(team.TEAMS_KEPT + 5):
            t = await mgr.start(f"goal {n}", parts=[{"task": "x"}])
            await until_done(t)
        return mgr

    mgr = asyncio.run(go())
    assert len(mgr.teams) <= team.TEAMS_KEPT


def test_start_team_tool_hands_over_to_the_manager():
    t = tools.load_all()["start_team"]
    r = t.run({"goal": "big job", "title": "Big", "parts": [{"task": "a"}]})
    assert r.ui == {"type": "start_team", "goal": "big job", "title": "Big", "parts": [{"task": "a"}]}
    assert "No teams" in tools.load_all()["team_status"].run({}).text
