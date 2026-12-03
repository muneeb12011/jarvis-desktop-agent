"""
Background jobs: hand Zuvo something long ("research the best laptops under
$800 and write me a comparison", "go through my Downloads and tell me what's
taking space") and keep talking to it while the job runs.

Each job is a separate agent with its own conversation, sharing the brain and
tools. Jobs don't get the mouse/keyboard (that would fight with you and the
main agent); risky actions still ask for your approval in the HUD. When a job
finishes Zuvo tells you, and the result is fed into the main conversation so
you can ask follow-up questions about it.

Every job keeps a plain-language activity log (what it did, what came of it, what it said it was doing),
so "what is that job doing and why?" has a real answer. You can pause and resume a job, a job that works
too long is stopped and reports what it got done, and finished jobs are saved so they survive a restart.
"""

from __future__ import annotations

import asyncio
import logging
import time
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field

from . import config, db, jobstore

logger = logging.getLogger(__name__)

Broadcast = Callable[[dict], Awaitable[None]]

JOB_PROMPT = """

BACKGROUND JOB MODE
You are running as a background job the user delegated, while they do other things.
- Work autonomously from start to finish. Don't ask questions; make sensible assumptions and state them.
- You cannot use the mouse/keyboard tools. Use web, file, shell and integration tools.
- Before each group of tool calls, write ONE short plain sentence saying what you're about to do and why. \
The user can read these while you work.
- If the result is longer than a few paragraphs, save it as a Markdown file in the user's folder for files
  Zuvo makes (write_file, path like "jarvis/<short-name>.md") and say where it is.
- Finish with a 1-3 sentence summary of what you found or did.
"""

MAX_PARALLEL = config.MAX_JOBS  # kept under its old name
ACTIVITY_KEPT = 40  # lines of activity remembered per job
ACTIVITY_SHOWN = 6  # lines sent with every update
TICK = 5.0  # watchdog resolution, seconds
STALL_MIN = 10  # a running job with no activity at all for this long is stuck (a hung tool, a deadlock)
RAM_HIGH = 92.0  # % memory in use: new jobs wait until it drops (backpressure), running ones carry on
_KEY_ARGS = ("path", "folder", "url", "query", "command", "title", "name", "app", "text")


def describe_call(name: str, args: dict) -> str:
    """'move path: a.pdf -> Documents' instead of a bare tool name."""
    label = name.replace("_", " ")
    if args.get("source") and args.get("destination"):
        return f"{label}: {str(args['source'])[:50]} -> {str(args['destination'])[:50]}"
    for key in _KEY_ARGS:
        value = args.get(key)
        if value:
            return f"{label}: {' '.join(str(value).split())[:70]}"
    return label


MANAGER: JobManager | None = None  # set by main at startup


@dataclass
class Job:
    id: str
    title: str
    task: str
    source: str
    status: str = "queued"  # queued | running | done | failed | cancelled | interrupted
    step: str = ""
    steps: int = 0
    result: str = ""
    started: float = field(default_factory=time.time)
    ended: float | None = None
    announce: bool = True
    agent: object | None = None
    runner: asyncio.Task | None = None
    watchdog: asyncio.Task | None = None
    activity: list[dict] = field(default_factory=list)
    waiting: str = ""  # the approval it is waiting on, if any
    paused: bool = False
    errors: int = 0
    active_s: float = 0.0  # working time: not counting pauses or waiting for you
    gate: asyncio.Event = field(default_factory=asyncio.Event)  # set = running, clear = paused
    priority: int = 1  # 0 urgent, 1 normal, 2 low, 3 whenever
    run_at: float = 0.0  # 0 = now; else when it is due
    last_activity: float = field(default_factory=time.time)
    resumed: bool = False

    def note(self, kind: str, text: str) -> None:
        self.activity.append({"t": round(time.time(), 1), "kind": kind, "text": " ".join(text.split())[:200]})
        del self.activity[:-ACTIVITY_KEPT]

    def public(self) -> dict:
        return {
            "id": self.id,
            "title": self.title,
            "status": self.status,
            "step": self.step,
            "steps": self.steps,
            "result": self.result[:2000],
            "started": self.started,
            "ended": self.ended,
            "source": self.source,
            "paused": self.paused,
            "waiting": self.waiting,
            "errors": self.errors,
            "activity": self.activity[-ACTIVITY_SHOWN:],
            "priority": self.priority,
            "run_at": self.run_at,
            "resumed": self.resumed,
        }

    def record(self) -> dict:
        """Everything worth keeping after a restart."""
        return {
            "id": self.id,
            "title": self.title,
            "task": self.task,
            "source": self.source,
            "status": self.status,
            "steps": self.steps,
            "result": self.result[:20000],
            "started": self.started,
            "ended": self.ended,
            "activity": self.activity,
        }


def _public_from_record(r: dict) -> dict:
    return {
        "id": r["id"],
        "title": r["title"],
        "status": r["status"],
        "step": "",
        "steps": r["steps"],
        "result": r["result"][:2000],
        "started": r["started"],
        "ended": r["ended"],
        "source": r["source"],
        "paused": False,
        "waiting": "",
        "errors": 0,
        "activity": r["activity"][-ACTIVITY_SHOWN:],
    }


class PrioritySlots:
    """At most `n` jobs run at once; when a slot frees up, the most urgent waiting job gets it (then the oldest)."""

    def __init__(self, n: int) -> None:
        self.n = n
        self.busy = 0
        self.waiters: list[tuple[int, float, asyncio.Future]] = []

    async def acquire(self, priority: int) -> None:
        if self.busy < self.n and not self.waiters:
            self.busy += 1
            return
        fut = asyncio.get_running_loop().create_future()
        entry = (priority, time.monotonic(), fut)
        self.waiters.append(entry)
        self.waiters.sort(key=lambda w: (w[0], w[1]))
        try:
            await fut
        except asyncio.CancelledError:
            if entry in self.waiters:
                self.waiters.remove(entry)
            elif fut.done() and not fut.cancelled():
                self.release()
            raise

    def release(self) -> None:
        while self.waiters:
            _, _, fut = self.waiters.pop(0)
            if not fut.done():
                fut.set_result(True)  # the slot passes straight to it
                return
        self.busy = max(0, self.busy - 1)


def _ram_percent() -> float:
    try:
        import psutil

        return float(psutil.virtual_memory().percent)
    except Exception:
        return 0.0


class JobManager:
    def __init__(self, broadcast: Broadcast, brain, on_finished: Callable[[Job], None] | None = None) -> None:
        self.broadcast = broadcast
        self.brain = brain
        self.on_finished = on_finished
        self.jobs: dict[str, Job] = {}
        self._slots = PrioritySlots(config.MAX_JOBS)
        self._dispatcher: asyncio.Task | None = None
        try:
            # Jobs that can be resumed come back in recover(); the rest are marked interrupted here, as before.
            self._to_resume, _dropped = jobstore.recover()
        except Exception:
            logger.warning("couldn't read the job queue; nothing is resumed", exc_info=True)
            self._to_resume = []
        try:
            n = db.mark_interrupted_jobs()
            if n:
                logger.info("%d background job(s) were interrupted by the last shutdown", n)
        except Exception:
            logger.debug("couldn't read saved jobs", exc_info=True)

    # ------------------------------------------------------------ looking

    def list(self) -> list[dict]:
        """Jobs from this session first, then the ones saved from earlier sessions."""
        live = [j.public() for j in sorted(self.jobs.values(), key=lambda j: j.started, reverse=True)]
        try:
            saved = [_public_from_record(r) for r in db.recent_jobs(20) if r["id"] not in self.jobs]
        except Exception:
            saved = []
        return (live + saved)[:20]

    def get(self, job_id: str) -> dict | None:
        """One job in full (live or saved): its task, complete result and whole activity log."""
        job = self.jobs.get(job_id)
        if job:
            return job.record() | {"paused": job.paused, "waiting": job.waiting, "step": job.step, "errors": job.errors}
        try:
            return db.get_job(job_id)
        except Exception:
            return None

    def active(self) -> list[Job]:
        return [j for j in self.jobs.values() if j.status in ("queued", "running")]

    # ------------------------------------------------------------ running

    async def recover(self) -> int:
        """After a restart: start the jobs that were running or queued again, from their checkpoints, and the
        clock that starts scheduled jobs when they are due. Returns how many were resumed."""
        n = 0
        for rec in getattr(self, "_to_resume", []):
            try:
                await self.start(rec["task"], rec.get("title") or "", rec.get("source") or "you",
                                 allow_gui=bool(rec.get("allow_gui")), priority=rec.get("priority", 1),
                                 job_id=rec["id"], resume_note=jobstore.resume_note(rec))
                n += 1
            except Exception:
                logger.warning("couldn't resume job %s", rec.get("id"), exc_info=True)
        self._to_resume = []
        if n:
            logger.info("Resumed %d background job(s) after the restart", n)
            await self.broadcast({"type": "notice", "level": "info",
                                  "text": f"Picked up {n} background task{'s' if n != 1 else ''} where {'they' if n != 1 else 'it'} stopped."})
            await self.broadcast({"type": "phone_alert", "id": "jobs-resumed", "text": (
                f"Zuvo restarted and is carrying on with {n} background task{'s' if n != 1 else ''} from where it "
                "stopped. Nothing it already sent, paid or deleted will be done again.")})
        if self._dispatcher is None or self._dispatcher.done():
            self._dispatcher = asyncio.create_task(self._dispatch())
        return n

    async def _dispatch(self) -> None:
        """Starts scheduled jobs when they are due."""
        while True:
            await asyncio.sleep(TICK)
            try:
                for rec in jobstore.due():
                    job = self.jobs.get(rec["id"])
                    if job and job.status == "scheduled":
                        self._launch(job)
            except Exception:
                logger.debug("job dispatcher tick failed", exc_info=True)

    async def stop_all(self) -> int:
        """Emergency stop: cancel every queued, scheduled and running job (a paused job is running, held at a step)."""
        n = 0
        for job in list(self.jobs.values()):
            if job.status in ("queued", "running", "scheduled"):
                n += bool(await self.cancel(job.id))
        return n

    async def start(
        self, task: str, title: str = "", source: str = "you", announce: bool = True, allow_gui: bool = False,
        priority: int = 1, run_at: float = 0.0, job_id: str = "", resume_note: str = "",
    ) -> Job:
        from .agent import Agent  # local import: agent imports tools which import jobs lazily

        if not job_id and jobstore.waiting() >= jobstore.MAX_QUEUED:
            raise RuntimeError(f"{jobstore.MAX_QUEUED} background tasks are already waiting; let some finish first.")
        priority = max(0, min(3, int(priority)))
        job = Job(id=job_id or uuid.uuid4().hex[:8], title=(title or task)[:60], task=task, source=source,
                  announce=announce, priority=priority, run_at=float(run_at or 0), resumed=bool(resume_note))
        job.gate.set()
        if not job_id:
            # Only what you asked for can come back after a restart; jobs Zuvo started for itself don't.
            jobstore.put(job.id, task, job.title, source, priority, job.run_at,
                         resumable=source in ("you", "phone", "voice", "routine"), allow_gui=allow_gui)

        async def emit(event: dict) -> None:
            await self._on_event(job, event)

        extra = (
            JOB_PROMPT
            if not allow_gui
            else JOB_PROMPT.replace(
                "- You cannot use the mouse/keyboard tools. Use web, file, shell and integration tools.\n", ""
            )
        )
        if resume_note:
            extra += "\n\n" + resume_note
        job.agent = Agent(emit, brain=self.brain, persist=False, allow_gui=allow_gui, prompt_extra=extra)
        job.agent.gate = job.gate  # type: ignore[attr-defined]
        job.agent.ledger_hook = self._ledger_hook(job)  # type: ignore[attr-defined]
        self.jobs[job.id] = job
        if job.run_at > time.time():
            job.status = "scheduled"
            job.note("note", "Scheduled for " + time.strftime("%a %H:%M", time.localtime(job.run_at)) + ".")
            self._save(job)
            if self._dispatcher is None or self._dispatcher.done():
                self._dispatcher = asyncio.create_task(self._dispatch())
        else:
            self._launch(job)
        await self._publish(job)
        logger.info("Job %s %s (%s): %s", job.id, "resumed" if resume_note else job.status, source, task[:120])
        return job

    def _launch(self, job: Job) -> None:
        if job.status == "scheduled":
            job.status = "queued"
            try:
                jobstore.set_status(job.id, "queued", "due")
            except Exception:
                pass
        self._save(job)
        job.runner = asyncio.create_task(self._run(job))
        job.watchdog = asyncio.create_task(self._watch(job))

    def _ledger_hook(self, job: Job):
        """Exactly once: an irreversible action this job already completed (before a restart) is refused."""
        def hook(stage: str, tool, args: dict, klass: str = "") -> str:
            try:
                if stage == "check":
                    prev = jobstore.already_done(job.id, getattr(tool, "name", ""), args)
                    if prev:
                        return (f"Already done before the restart ({prev['summary']}); not repeated, because it can't "
                                "be undone. Carry on with the next step.")
                elif stage == "done" and klass in jobstore.IRREVERSIBLE:
                    jobstore.record_action(job.id, getattr(tool, "name", ""), args, klass, jobstore.summarize(tool, args))
            except Exception:
                logger.warning("job ledger %s failed for %s", stage, job.id, exc_info=True)
            return ""
        return hook

    def _checkpoint(self, job: Job) -> None:
        try:
            task = getattr(job.agent, "_task", None)
            snap = task.snapshot() if task is not None else {}
            jobstore.checkpoint(job.id, {
                "steps": job.steps, "plan": snap.get("plan", []), "ok": snap.get("ok", 0), "failed": snap.get("failed", 0),
                "recent": list(getattr(task, "recent_ok", []) or []),
                "notes": [a["text"] for a in job.activity if a["kind"] == "note"][-5:],
                "at": time.time()})
        except Exception:
            logger.debug("checkpoint failed for %s", job.id, exc_info=True)

    KEEP_FINISHED = 30  # finished jobs kept in memory; older ones are still in agent_log.db

    def _forget_old(self) -> None:
        finished = sorted(
            (j for j in self.jobs.values() if j.status not in ("queued", "running")), key=lambda j: j.ended or 0
        )
        for j in finished[: max(0, len(finished) - self.KEEP_FINISHED)]:
            self.jobs.pop(j.id, None)

    def _save(self, job: Job) -> None:
        try:
            db.save_job(job.record())
        except Exception:
            logger.debug("couldn't save job %s", job.id, exc_info=True)

    async def _watch(self, job: Job) -> None:
        """Stops a job that has worked too long, or that has done nothing at all for STALL_MIN minutes (a hung tool
        or a deadlock). Time spent paused or waiting for the user doesn't count."""
        limit = config.JOB_TIMEOUT_MIN * 60
        while job.status in ("queued", "running"):
            await asyncio.sleep(TICK)
            if job.status == "running" and not job.paused and not job.waiting:
                job.active_s += TICK
                if job.active_s >= limit:
                    await self._time_out(job)
                    return
                if time.time() - job.last_activity >= STALL_MIN * 60:
                    await self._time_out(job, stalled=True)
                    return
            else:
                job.last_activity = time.time()  # waiting for you or paused isn't stalling

    async def _time_out(self, job: Job, stalled: bool = False) -> None:
        minutes = STALL_MIN if stalled else config.JOB_TIMEOUT_MIN
        notes = [a["text"] for a in job.activity if a["kind"] == "note"][-3:]
        done = f" Last things it said: {' | '.join(notes)}" if notes else ""
        what = (f"Stopped: nothing happened for {minutes} minutes (a step hung)" if stalled
                else f"Stopped after {minutes} minutes of work")
        job.note("note", what + ".")
        job.result = f"{what} without finishing ({job.steps} steps taken).{done}"
        job.status = "failed"
        job.gate.set()
        if job.agent:
            await job.agent.stop(silent=True)  # type: ignore[attr-defined]
        try:  # a background task that hung or ran out of time reaches your phone, not only the HUD
            await self.broadcast({"type": "phone_alert", "id": f"job-{job.id}",
                                  "text": f"Background task \"{job.title}\" stopped " + (
                                      f"because nothing happened for {minutes} minutes" if stalled
                                      else f"after {minutes} minutes without finishing") + ". Open Zuvo to retry it."})
        except Exception:
            logger.debug("phone alert for job %s failed", job.id, exc_info=True)

    async def _run(self, job: Job) -> None:
        agent = job.agent
        await self._slots.acquire(job.priority)
        try:
            waited = 0.0
            while _ram_percent() >= RAM_HIGH and waited < 600 and job.status != "cancelled":
                if waited == 0:
                    job.note("note", "Waiting: the computer is low on memory.")
                    await self._publish(job)
                await asyncio.sleep(TICK)
                waited += TICK
            if job.status == "cancelled":
                return
            job.status = "running"
            job.last_activity = time.time()
            self._save(job)
            try:
                jobstore.set_status(job.id, "running", "resumed" if job.resumed else "started")
            except Exception:
                pass
            await self._publish(job)
            try:
                await agent.submit(job.task)  # type: ignore[attr-defined]
                if agent.task:  # type: ignore[attr-defined]
                    await agent.task  # type: ignore[attr-defined]
                if job.status == "running":  # not cancelled, not timed out
                    job.result = agent.last_reply or "(no result)"  # type: ignore[attr-defined]
                    job.status = "failed" if agent.last_status == "error" else "done"  # type: ignore[attr-defined]
            except Exception as e:
                logger.exception("Job %s crashed", job.id)
                job.status, job.result = "failed", f"{type(e).__name__}: {e}"
        finally:
            self._slots.release()
        try:
            jobstore.set_status(job.id, job.status, job.result[:200])
        except Exception:
            pass
        job.ended = time.time()
        job.step = ""
        job.waiting = ""
        if job.watchdog:
            job.watchdog.cancel()
        # A finished job keeps its result and activity, not its whole agent (conversation, screenshots, tools).
        # Without this every background task ever run stayed in RAM until Zuvo restarted.
        job.agent = None
        job.watchdog = None
        self._forget_old()
        self._save(job)
        await self._publish(job)
        if job.status in ("done", "failed"):
            if self.on_finished:
                self.on_finished(job)
            if job.announce:
                verb = "is done" if job.status == "done" else "ran into a problem"
                summary = job.result.strip().splitlines()[-1] if job.result.strip() else ""
                await self.broadcast(
                    {
                        "type": "reminder",
                        "kind": "job",
                        "speak": True,
                        "text": f"{config.address().capitalize()}, your background task {verb}: {job.title}. {summary}"[
                            :600
                        ],
                    }
                )

    # ------------------------------------------------------------ controlling

    async def cancel(self, job_id: str) -> bool:
        job = self.jobs.get(job_id)
        if not job or job.status not in ("queued", "running", "scheduled"):
            return False
        was_scheduled = job.status == "scheduled"
        job.status = "cancelled"
        try:
            jobstore.set_status(job.id, "cancelled", "cancelled by you")
        except Exception:
            pass
        if was_scheduled:
            job.ended = time.time()
            self._save(job)
            await self._publish(job)
            return True
        job.paused = False
        job.gate.set()  # let a paused job see the stop
        job.note("note", "Cancelled by you.")
        if job.agent:
            await job.agent.stop(silent=True)  # type: ignore[attr-defined]
        self._save(job)
        await self._publish(job)
        return True

    async def pause(self, job_id: str) -> bool:
        """Hold a job at its next step (a tool already running finishes first)."""
        job = self.jobs.get(job_id)
        if not job or job.status not in ("queued", "running") or job.paused:
            return False
        job.paused = True
        job.gate.clear()
        try:
            jobstore.set_status(job.id, "paused", "paused by you")
        except Exception:
            pass
        job.note("note", "Paused by you.")
        await self._publish(job)
        return True

    async def resume(self, job_id: str) -> bool:
        job = self.jobs.get(job_id)
        if not job or not job.paused:
            return False
        job.paused = False
        job.gate.set()
        try:
            jobstore.set_status(job.id, "running" if job.status == "running" else "queued", "resumed by you")
        except Exception:
            pass
        job.note("note", "Resumed.")
        await self._publish(job)
        return True

    def resolve_confirm(self, confirm_id: str, approved: bool) -> None:
        for job in self.active():
            if job.agent:
                job.agent.resolve_confirm(confirm_id, approved)  # type: ignore[attr-defined]

    # ------------------------------------------------------------ events

    async def _publish(self, job: Job) -> None:
        await self.broadcast({"type": "job", "job": job.public()})

    async def _on_event(self, job: Job, event: dict) -> None:
        kind = event.get("type")
        job.last_activity = time.time()
        if kind == "tool_call" and event.get("name") != "enable_tools":
            job.steps += 1
            job.step = describe_call(event["name"], event.get("args") or {})
            job.note("doing", job.step)
            await self._publish(job)
        elif kind == "tool_result":
            if not event.get("ok", True):
                job.errors += 1
            job.note("result", f"{'ok' if event.get('ok', True) else 'failed'}: {event.get('summary', '')}")
            self._checkpoint(job)
        elif kind == "narration" and event.get("text"):
            job.note("note", str(event["text"]))
            await self._publish(job)
        elif kind in ("urgent", "phone_alert"):
            await self.broadcast(event)  # "Zuvo needs you" from a helper still reaches the phone
        elif kind in ("confirm_request", "confirm_closed"):
            if kind == "confirm_request":
                event = {**event, "reason": f"[Background: {job.title}] {event.get('reason', '')}"}
                job.waiting = str(event.get("reason", ""))[:200]
                job.note("asked", f"Waiting for your approval: {event.get('reason', '')}")
            else:
                job.waiting = ""
            await self._publish(job)
            await self.broadcast(event)
