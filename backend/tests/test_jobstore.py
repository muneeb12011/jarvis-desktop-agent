"""The persistent background engine (jobstore.py + jobs.py): queue survives restarts, jobs resume from their
checkpoint, nothing irreversible happens twice, priority, scheduling, stall watchdog, backpressure, emergency stop."""

import asyncio
import sqlite3
import time

import pytest

from app import agent as agent_mod
from app import config, db, jobs, jobstore, memory, tools
from app.providers import AssistantTurn, ToolCall


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    monkeypatch.setattr(memory, "DB_PATH", tmp_path / "m.db")
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "a.db")
    monkeypatch.setattr(config, "CONFIRM_LEVEL", "normal")
    monkeypatch.setattr(jobs, "MANAGER", None)
    monkeypatch.setattr(jobs, "_ram_percent", lambda: 10.0)
    monkeypatch.delenv("JARVIS_JOBS_RESUME", raising=False)
    tools.load_all()


class ScriptedBrain:
    def __init__(self, turns):
        self.turns = list(turns)
        self.seen = []
        self.current = type("P", (), {"supports_vision": True})()

    def complete(self, system, messages, specs):
        self.seen.append((system, messages))
        return self.turns.pop(0) if self.turns else AssistantTurn("done", provider="t")

    def status(self):
        return []


def manager(brain, sent=None):
    async def broadcast(e):
        if sent is not None:
            sent.append(e)

    return jobs.JobManager(broadcast, brain)


@pytest.fixture
def sends(monkeypatch):
    """alert_phone is an outward 'send': count real executions instead of reaching a phone."""
    calls = []
    t = tools.REGISTRY["alert_phone"]
    monkeypatch.setattr(t, "func", lambda message, urgent=False: (calls.append(message), tools.ToolResult("Sent."))[1])
    monkeypatch.setattr(t, "confirm", None)
    return calls


# ---------------------------------------------------------------- the store


def test_queue_survives_and_resumable_jobs_come_back():
    jobstore.put("a", "research laptops", "Laptops", source="you")
    jobstore.set_status("a", "running")
    jobstore.put("b", "self-started check", "Check", source="Intelligence", resumable=False)
    jobstore.set_status("b", "running")
    jobstore.put("c", "queued one", "Q", source="you")
    resume, dropped = jobstore.recover()
    assert sorted(r["id"] for r in resume) == ["a", "c"] and dropped == ["b"]
    assert jobstore.get("a")["status"] == "queued" and jobstore.get("b")["status"] == "interrupted"


def test_attempt_limit_stops_a_job_that_keeps_crashing_zuvo():
    jobstore.put("a", "t", source="you")
    for _ in range(jobstore.MAX_ATTEMPTS):
        jobstore.set_status("a", "running")
    resume, dropped = jobstore.recover()
    assert resume == [] and dropped == ["a"]


def test_resume_can_be_switched_off(monkeypatch):
    monkeypatch.setenv("JARVIS_JOBS_RESUME", "off")
    jobstore.put("a", "t", source="you")
    jobstore.set_status("a", "running")
    assert jobstore.recover() == ([], ["a"])


def test_a_corrupted_checkpoint_never_blocks_listing_or_resuming():
    jobstore.put("a", "t", source="you")
    jobstore.set_status("a", "running")
    with sqlite3.connect(jobstore._path()) as c:
        c.execute("UPDATE queue SET checkpoint='{not json' WHERE id='a'")
    assert jobstore.get("a")["checkpoint"] == {}
    resume, _ = jobstore.recover()
    assert resume and "Resuming" in jobstore.resume_note(resume[0])


def test_resume_note_says_what_is_done_and_what_not_to_repeat():
    jobstore.put("a", "send invoices", source="you")
    jobstore.checkpoint("a", {"plan": [{"text": "make PDFs", "status": "done"}, {"text": "email them", "status": "active"}],
                              "recent": ["made 4 PDFs"], "notes": ["Two invoices sent so far."]})
    jobstore.record_action("a", "send_email", {"to": "client@example.com", "subject": "Invoice 7"}, "send",
                           "to=client@example.com")
    note = jobstore.resume_note(jobstore.get("a"))
    assert "1. make PDFs [done]" in note and "2. email them [was on this]" in note
    assert "send_email (to=client@example.com)" in note and "NOT to be repeated" in note


def test_ledger_key_is_the_exact_action_not_the_wording_of_why():
    jobstore.record_action("a", "send_email", {"to": "x@example.com", "body": "hi", "reason": "first"}, "send", "x")
    assert jobstore.already_done("a", "send_email", {"to": "x@example.com", "body": "hi", "reason": "again"})
    assert not jobstore.already_done("a", "send_email", {"to": "x@example.com", "body": "different"})
    assert not jobstore.already_done("other-job", "send_email", {"to": "x@example.com", "body": "hi"})


def test_scheduled_jobs_become_due():
    jobstore.put("later", "t", source="you", run_at=time.time() + 3600)
    jobstore.put("soon", "t", source="you", run_at=time.time() + 0.05)
    jobstore.put("past", "t", source="you", run_at=time.time() - 1)  # already due: queued straight away
    assert jobstore.get("later")["status"] == "scheduled" and jobstore.get("past")["status"] == "queued"
    assert jobstore.due() == []
    time.sleep(0.1)
    assert [r["id"] for r in jobstore.due()] == ["soon"]


# ---------------------------------------------------------------- exactly once, end to end


def test_a_send_is_recorded_and_not_repeated_after_a_restart(sends):
    async def first_run():
        brain = ScriptedBrain([AssistantTurn("Telling them.", [ToolCall("c1", "alert_phone", {"message": "Invoice sent"})],
                                             provider="t"), AssistantTurn("Done.", provider="t")])
        mgr = manager(brain)
        job = await mgr.start("tell me when invoices go out", "Invoices")
        await job.runner
        return job

    job = asyncio.run(first_run())
    assert sends == ["Invoice sent"] and job.status == "done"
    assert [a["tool"] for a in jobstore.actions(job.id)] == ["alert_phone"]

    # Zuvo crashed while the job was still going: it is marked running again, then Zuvo restarts.
    jobstore.set_status(job.id, "running")

    async def after_restart():
        brain = ScriptedBrain([AssistantTurn("Sending again.", [ToolCall("c1", "alert_phone", {"message": "Invoice sent"})],
                                             provider="t"), AssistantTurn("Finished.", provider="t")])
        sent = []
        mgr = manager(brain, sent)
        assert await mgr.recover() == 1
        again = mgr.jobs[job.id]
        await again.runner
        for t in (mgr._dispatcher,):
            t.cancel()
        return again, brain, sent

    again, brain, sent = asyncio.run(after_restart())
    assert sends == ["Invoice sent"], "the send must not happen twice"
    assert any("Already done before the restart" in a["text"] for a in again.activity)
    system, messages = brain.seen[0]
    assert "Resuming this job" in system + str(messages) and "alert_phone" in system + str(messages)
    assert any(e.get("type") == "phone_alert" and "carrying on" in e["text"] for e in sent)


def test_read_only_shell_is_not_recorded_but_a_change_is():
    rec = []
    fake = type("A", (), {"ledger_hook": staticmethod(lambda stage, tool, args, klass="": rec.append(args) or "")})()
    sh = tools.REGISTRY["run_powershell"]
    agent_mod._job_ledger(fake, "done", sh, {"command": "Get-Date"})
    agent_mod._job_ledger(fake, "done", sh, {"command": "Remove-Item C:\\x.txt"})
    assert rec == [{"command": "Remove-Item C:\\x.txt"}]


def test_ledger_errors_never_break_a_tool_call():
    def boom(*a, **k):
        raise RuntimeError("disk full")

    fake = type("A", (), {"ledger_hook": staticmethod(boom)})()
    assert agent_mod._job_ledger(fake, "check", tools.REGISTRY["alert_phone"], {"message": "x"}) == ""
    assert agent_mod._job_ledger(fake, "done", tools.REGISTRY["alert_phone"], {"message": "x"}) == ""


# ---------------------------------------------------------------- priority, scheduling, limits


def test_the_most_urgent_waiting_job_gets_the_next_slot():
    async def go():
        slots = jobs.PrioritySlots(1)
        await slots.acquire(1)
        order = []

        async def wait(p, name):
            await slots.acquire(p)
            order.append(name)
            slots.release()

        ts = [asyncio.create_task(wait(3, "low")), asyncio.create_task(wait(0, "urgent")),
              asyncio.create_task(wait(1, "normal"))]
        await asyncio.sleep(0.01)
        slots.release()
        await asyncio.gather(*ts)
        return order

    assert asyncio.run(go()) == ["urgent", "normal", "low"]


def test_a_scheduled_job_waits_then_runs(monkeypatch):
    monkeypatch.setattr(jobs, "TICK", 0.02)

    async def go():
        mgr = manager(ScriptedBrain([AssistantTurn("Done.", provider="t")]))
        job = await mgr.start("later", "Later", run_at=time.time() + 0.15)
        first = job.status
        for _ in range(100):
            await asyncio.sleep(0.02)
            if job.runner:
                break
        await job.runner
        mgr._dispatcher.cancel()
        return first, job.status

    assert asyncio.run(go()) == ("scheduled", "done")


def test_too_many_waiting_jobs_are_refused(monkeypatch):
    monkeypatch.setattr(jobstore, "MAX_QUEUED", 2)

    async def go():
        mgr = manager(ScriptedBrain([]))
        for i in range(2):
            await mgr.start(f"t{i}", run_at=time.time() + 3600)
        with pytest.raises(RuntimeError, match="already waiting"):
            await mgr.start("one too many", run_at=time.time() + 3600)
        n = await mgr.stop_all()
        mgr._dispatcher.cancel()
        return n

    assert asyncio.run(go()) == 2


def test_a_hung_job_is_stopped_and_your_phone_is_told(monkeypatch):
    import threading

    monkeypatch.setattr(jobs, "TICK", 0.01)
    monkeypatch.setattr(jobs, "STALL_MIN", 0.001)  # 60 ms without any activity

    release = threading.Event()

    class Hung(ScriptedBrain):
        def complete(self, system, messages, specs):
            release.wait(5)
            return AssistantTurn("late", provider="t")

    async def go():
        sent = []
        mgr = manager(Hung([]), sent)
        job = await mgr.start("x", "Hung task")
        try:
            await asyncio.wait_for(job.runner, 5)
        finally:
            release.set()
        return job, sent

    job, sent = asyncio.run(go())
    assert job.status == "failed" and "nothing happened" in job.result
    assert any(e.get("type") == "phone_alert" and "Hung task" in e["text"] for e in sent)
    assert jobstore.get(job.id)["status"] == "failed"


def test_emergency_stop_cancels_everything(monkeypatch):
    async def go():
        mgr = manager(ScriptedBrain([]))
        a = await mgr.start("a", run_at=time.time() + 3600)
        b = await mgr.start("b", run_at=time.time() + 7200)
        n = await mgr.stop_all()
        mgr._dispatcher.cancel()
        return n, a, b

    n, a, b = asyncio.run(go())
    assert (n, a.status, b.status) == (2, "cancelled", "cancelled")
    assert jobstore.get(a.id)["status"] == jobstore.get(b.id)["status"] == "cancelled"
