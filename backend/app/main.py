"""
FastAPI server - Zuvo's nervous system.

    WS   /ws/agent?token=...   live channel to the HUD
    POST /stt                   WAV audio in -> {"text": ...}
    POST /tts                   {"text": ...} -> audio/mpeg
    GET  /status                brains, voice engines, tools
    GET  /health

CLIENT -> SERVER (WebSocket)
  {"type": "chat", "text": "...", "voice": bool}
  {"type": "start", "goal": "..."}                  (v2 compatibility = chat)
  {"type": "stop"}
  {"type": "confirm", "id": "...", "approved": bool}
  {"type": "ping"}

SERVER -> CLIENT
  hello, state, brain, narration, tool_call, tool_result, screenshot, plan,
  confirm_request, confirm_closed, reply, reminder, notice, rejected, pong
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import re
import sys
import time
from contextlib import asynccontextmanager

from fastapi import FastAPI, Header, HTTPException, Request, WebSocket, WebSocketDisconnect, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import Response

from .platform_utils import enable_dpi_awareness, lower_priority

enable_dpi_awareness()  # before anything touches the screen
lower_priority()  # Zuvo never makes the PC feel slower

from . import (  # noqa: E402  # noqa: E402  # noqa: E402  (tool policy / lockdown, tamper-evident action log)
    activity,
    audio_front,  # noqa: E402  (optional Rust noise removal + own-voice gate)
    audit,
    autonomy,
    cliphistory,
    config,
    connectors,
    dictate,
    headsup,
    inbox,
    integrations,
    jobs,
    latency,
    learning,
    meeting,
    memories,
    memory,
    mobile,  # noqa: E402  (phone companion: its own port, its own tokens)
    onboarding,
    perf,
    policy,
    routines,
    scheduler,
    screenmem,
    selfmodel,
    settings,
    skills,
    talk,
    tasks,
    team,
    textactions,
    user_profile,
    voice,
)
from . import bench as bench_mod  # noqa: E402  (the nightly benchmark, Receipts > Speed)
from . import events as intel_events  # noqa: E402  (intelligence event store)
from . import knowstore  # noqa: E402  (facts from your sources, with source and date)
from . import datacare  # noqa: E402  (backups, restore, download/erase my data, support report)
from . import monitor as intel_monitor  # noqa: E402  (one loop that watches connected sources)
from . import chaos, replay, wakeword  # noqa: E402  ("Zuvo" spelled one way whatever speech-to-text wrote)
from . import trace_detect, trace_export, tracing  # noqa: E402  (request traces, the Trace view, alerts)
from .agent import Agent  # noqa: E402
from .logging_config import configure_logging  # noqa: E402
from .recorder import RECORDER  # noqa: E402
from .schemas import (  # noqa: E402
    ActionMessage,
    CancelReminderMessage,
    ChatMessage,
    ConfirmMessage,
    MessageValidationError,
    NewSessionMessage,
    PingMessage,
    ReloadIntegrationsMessage,
    SettingsMessage,
    StartMessage,
    StopMessage,
    TalkMessage,
    TalkStopMessage,
    TalkPrefetchMessage,
    parse_client_message,
)
from .security import AUTH_TOKEN, LocalOnlyMiddleware, RateLimiter, is_token_valid  # noqa: E402

configure_logging()
from . import crashlog  # noqa: E402  (crash reports that stay on this PC, LAUNCH.md)

crashlog.install()
logger = logging.getLogger("jarvis")


from . import echo  # noqa: E402


class Hub:
    """All connected HUD windows. Sending never raises - a dead socket is
    dropped instead of crashing the agent run (the v2 'Task exception was
    never retrieved' crash in your logs)."""

    def __init__(self) -> None:
        self.clients: set[WebSocket] = set()

    SEND_TIMEOUT = 10.0  # a HUD that stops reading (frozen, asleep) must not stall the agent behind it

    async def broadcast(self, payload: dict) -> None:
        echo.note_payload(payload)  # what will be spoken, so it isn't taken for your voice (echo.py)
        data = json.dumps(payload, default=str)
        clients = list(self.clients)
        if not clients:
            return
        results = await asyncio.gather(*(self._send_raw(ws, data) for ws in clients))
        for ws, ok in zip(clients, results, strict=True):
            if not ok:
                self.clients.discard(ws)

    async def send(self, ws: WebSocket, payload: dict) -> None:
        echo.note_payload(payload)
        if not await self._send_raw(ws, json.dumps(payload, default=str)):
            self.clients.discard(ws)

    async def _send_raw(self, ws: WebSocket, data: str) -> bool:
        try:
            await asyncio.wait_for(ws.send_text(data), timeout=self.SEND_TIMEOUT)
            return True
        except Exception:
            return False


hub = Hub()
talk_session = talk.TalkSession()
talk_task: asyncio.Task | None = None
agent: Agent | None = None
job_manager: jobs.JobManager | None = None
team_manager: team.TeamManager | None = None
engine: routines.Engine | None = None


def _job_finished(job: jobs.Job) -> None:
    """Feed finished jobs into the main conversation so follow-up questions work."""
    if agent is not None:
        agent.pending_notes.append(f"[Background job '{job.title}' {job.status}. Result: {job.result[:3000]}]")


def _team_finished(t: team.Team) -> None:
    """Feed a finished team's combined answer into the main conversation so follow-ups work."""
    if agent is not None:
        agent.pending_notes.append(f"[Team '{t.title}' {t.status}. Combined result: {t.result[:3000]}]")


async def _hook_start_team(ui: dict) -> str | None:
    assert team_manager is not None
    t = await team_manager.start(str(ui.get("goal", "")), str(ui.get("title", "")), ui.get("parts"), source="you")
    split = f" with {len(t.parts)} agents" if t.parts else "; it is planning how to split the work"
    return (
        f"Team id {t.id} started{split}. The agents work at the same time and the user is told when they finish; "
        "don't do the same work yourself. Tell the user in one short sentence."
    )


async def _hook_cancel_team(ui: dict) -> str | None:
    assert team_manager is not None
    ok = await team_manager.cancel(str(ui.get("id", "")))
    return "Cancelled the team." if ok else "No running team with that id."


async def _hook_start_job(ui: dict) -> str | None:
    assert job_manager is not None
    try:
        job = await job_manager.start(ui["task"], ui.get("title", ""), source="you",
                                      priority=int(ui.get("priority", 1) or 1) if ui.get("priority") != 0 else 0,
                                      run_at=float(ui.get("run_at") or 0))
    except RuntimeError as e:  # backpressure: too many waiting
        return f"Not started: {e}"
    if job.status == "scheduled":
        return f"Job id {job.id} is scheduled for {time.strftime('%a %H:%M', time.localtime(job.run_at))}."
    return f"Job id {job.id} is running in the background; the user will be told when it finishes."


async def _hook_stop_all_jobs(ui: dict) -> str | None:
    assert job_manager is not None
    n = await job_manager.stop_all()
    return f"Stopped {n} background job(s)." if n else "No background jobs were running."


async def _hook_cancel_job(ui: dict) -> str | None:
    assert job_manager is not None
    ok = await job_manager.cancel(str(ui.get("id", "")))
    return "Cancelled." if ok else "No running job with that id."


async def _hook_pause_job(ui: dict) -> str | None:
    assert job_manager is not None
    ok = await job_manager.pause(str(ui.get("id", "")))
    return (
        "Paused. It holds at its next step until you resume it."
        if ok
        else "No running job with that id (or it is already paused)."
    )


async def _hook_resume_job(ui: dict) -> str | None:
    assert job_manager is not None
    ok = await job_manager.resume(str(ui.get("id", "")))
    return "Resumed." if ok else "That job isn't paused."


async def _fire_routine(r: dict, context: str = "") -> None:
    assert job_manager is not None
    task = r["action"] + (f"\n\nTrigger details: {context}" if context else "")
    task += f"\n\n(This is the user's routine '{r['name']}', fired {routines.describe_trigger(r)}.)"
    await job_manager.start(task, r["name"], source="routine", announce=r["announce"], allow_gui=True)
    await hub.broadcast(_routines_payload())


async def _hook_run_routine(ui: dict) -> str | None:
    r = routines.find(ui.get("id"))
    if not r:
        return "Routine not found."
    routines.mark_run(r["id"])
    await _fire_routine(r, "Run on request.")
    return "It's running in the background."


def _start_knowledge(loop, deliver, background: list) -> None:
    from . import briefing, direction, discover, knowledge_api, research
    from .tools import knowledge_tools

    research.BRAIN = lambda: agent.brain
    direction.BRAIN = lambda: agent.brain
    knowledge_tools.NOTIFY = deliver
    knowledge_api.NOTIFY = deliver
    pending = [False]

    def _changed(_reason: str) -> None:  # any thread; at most one refresh push per second
        if pending[0]:
            return
        pending[0] = True

        def _push() -> None:
            pending[0] = False
            tasks.spawn(hub.broadcast({"type": "knowledge_changed"}))

        loop.call_soon_threadsafe(lambda: loop.call_later(1.0, _push))

    knowstore.on_change(_changed)

    def _prepare() -> None:
        knowstore.recover_reports()
        knowstore.prune()
        knowstore.backfill()

    loop.run_in_executor(None, _prepare)
    background.append(tasks.supervise("daily briefing", lambda: briefing.run(hub.broadcast, lambda: bool(hub.clients))))
    background.append(tasks.supervise("internet feeds", lambda: discover.run(lambda: bool(hub.clients))))


async def _hook_routines_changed(_ui: dict) -> str | None:
    await hub.broadcast(_routines_payload())
    return None


def _headsup_payload() -> dict:
    return {"type": "headsup_state", "enabled": headsup.enabled(), "muted": sorted(headsup.muted())}


def _skills_payload() -> dict:
    lt = skills.last_task()
    return {
        "type": "skills",
        "items": skills.public_list(),
        "recording": RECORDER.status(),
        "last_task": lt.get("goal", "")[:120] if lt else "",
    }


def _office_payload() -> dict:
    """Settings > Office & sales and the speed meter (OFFICE-SALES.md, SPEED-ENGINE.md)."""
    from . import meter
    from .office import business
    from .sales import appdrive, batches, contacts, playbooks

    return {
        "type": "office",
        "business": business.profile(),
        "fields": business.FIELDS,
        "apps": appdrive.public(),
        "playbooks": playbooks.public(),
        "batches": batches.recent(6),
        "contacts": contacts.status(),
        "places_key": bool(contacts.places_key()),
        "meter": meter.summary(),
    }


async def _hook_office_changed(_ui: dict) -> str | None:
    await hub.broadcast(await asyncio.to_thread(_office_payload))
    return None


def _recall_payload() -> dict:
    return {"type": "screen_recall", **screenmem.stats()}


async def _hook_skills_changed(_ui: dict) -> str | None:
    await hub.broadcast(await asyncio.to_thread(_skills_payload))
    return None


async def _hook_save_last_skill(ui: dict) -> str | None:
    """'Save that as a skill': one model call names it and finds its parameters (skills.save_last_task)."""
    assert agent is not None
    try:
        s = await asyncio.to_thread(
            skills.save_last_task, agent.brain, str(ui.get("name", ""))[:60], str(ui.get("description", ""))[:300]
        )
    except skills.SkillError as e:
        return str(e)
    await hub.broadcast(await asyncio.to_thread(_skills_payload))
    needs = f" It asks for: {', '.join(skills.params_in(s))}." if s.params else ""
    return f"Saved as the skill '{s.name}' ({len(s.steps)} steps).{needs} Say 'run {s.name}' any time."


async def _finish_recording(events: list[dict], name: str, goal: str, reason: str) -> None:
    """Show me once ended: learn the skill and say what was learned."""
    assert agent is not None
    await hub.broadcast(_skills_payload())
    from .sales import appdrive

    if appdrive.lesson_pending():  # "watch me enter one": an entry template, not a skill (OFFICE-SALES.md)
        try:
            text = await asyncio.to_thread(appdrive.finish_lesson, events)
        except Exception as e:  # noqa: BLE001
            logger.exception("learning an entry template failed")
            text = f"I couldn't learn that entry: {e}"
        await hub.broadcast({"type": "reply", "text": text or "Done.", "speak": True, "status": "completed"})
        await hub.broadcast(await asyncio.to_thread(_office_payload))
        return
    try:
        s = await asyncio.to_thread(skills.save_demo, agent.brain, events, name, goal)
    except skills.SkillError as e:
        await hub.broadcast({"type": "reply", "text": str(e), "speak": True, "status": "error"})
        return
    except Exception:
        logger.exception("learning a recorded skill failed")
        await hub.broadcast({"type": "notice", "level": "warn", "text": "I couldn't learn that recording."})
        return
    await hub.broadcast(await asyncio.to_thread(_skills_payload))
    needs = f" Next time tell me the {', '.join(skills.params_in(s))}." if s.params else ""
    await hub.broadcast(
        {
            "type": "reply",
            "text": f"Got it. I learned '{s.name}' ({len(s.steps)} steps).{needs} Say 'run {s.name}' and I'll do it.",
            "speak": True,
            "status": "completed",
        }
    )


async def _hook_recording_changed(_ui: dict) -> str | None:
    await hub.broadcast(_skills_payload())
    return None


async def _hook_headsup_changed(_ui: dict) -> str | None:
    await hub.broadcast(_headsup_payload())
    return None


async def _emit_headsup(s: headsup.Suggestion) -> None:
    await hub.broadcast(s.payload())


def _jarvis_busy() -> bool:
    """While Zuvo drives the screen itself, errors it causes are its own business."""
    return agent is not None and agent.busy


async def _finish_meeting(m: meeting.Meeting) -> str:
    """Summary, decisions and action items -> saved notes file + a card in the HUD."""
    assert agent is not None
    s = await asyncio.to_thread(meeting.summarize, agent.brain, m)
    mid, path = await asyncio.to_thread(meeting.save, m, s)
    await hub.broadcast({"type": "meeting", "state": "idle"})
    await hub.broadcast(
        {
            "type": "meeting_summary",
            "id": mid,
            "title": s["title"],
            "summary": s["summary"],
            "decisions": s["decisions"],
            "actions": s["action_items"],
            "path": str(path),
        }
    )
    actions = "\n".join(f"- {a['owner']}: {a['task']}" for a in s["action_items"]) or "(none)"
    return (
        f"Saved meeting #{mid} '{s['title']}' to {path}.\nSummary: {s['summary']}\nAction items:\n{actions}\n"
        "Tell the user briefly, and offer to track the action items (track_meeting_actions); don't do it unasked."
    )


async def _hook_meeting_stop(_ui: dict) -> str | None:
    assert meeting.COPILOT is not None
    m = await asyncio.to_thread(meeting.COPILOT.stop)
    if not m:
        return "No meeting was being recorded."
    return await _finish_meeting(m)


def _routines_payload() -> dict:
    return {
        "type": "routines",
        "items": [{**r, "describe": routines.describe_trigger(r)} for r in routines.all_routines()],
    }


def _workspaces_payload() -> dict:
    from .tools.automation import _all_workspaces

    return {
        "type": "workspaces",
        "items": [
            {"name": n, "windows": len(v["windows"]), "saved": v.get("saved")} for n, v in _all_workspaces().items()
        ],
    }


@asynccontextmanager
async def _bench_done() -> None:
    summary = await asyncio.to_thread(bench_mod.summary)
    await hub.broadcast({"type": "bench", "summary": summary})
    last = (summary.get("runs") or [{}])[-1]
    if last:
        await hub.broadcast({"type": "notice", "level": "info", "text": f"Benchmark done: {last.get('passed')}/{last.get('total')} tasks passed, {last.get('median_s')}s median."})


async def _proof_upkeep() -> None:
    """Old proof cards and leftover rehearsal folders go after a while (applied work stays in the undo journal)."""
    from . import proofs, sandbox

    while True:
        with contextlib.suppress(Exception):
            await asyncio.to_thread(proofs.prune)
            await asyncio.to_thread(sandbox.prune, proofs.KEEP_DAYS)
        await asyncio.sleep(6 * 3600)


async def lifespan(_app: FastAPI):
    global agent
    with contextlib.suppress(Exception):
        if "pytest" not in sys.modules:
            asyncio.get_running_loop().set_exception_handler(crashlog.asyncio_handler)
    if not AUTH_TOKEN:
        logger.warning(
            "AUTH IS OFF (JARVIS_ALLOW_NO_AUTH=1): any program on this PC can drive Zuvo. Remove that line to fix."
        )
    # A restore or erase you asked for runs now, before anything opens the stores (DATA-CARE.md).
    care = datacare.apply_pending()
    settings.load()
    agent = Agent(hub.broadcast)
    selfmodel.bind(agent)
    from . import hotpatch  # signed backend updates without a new installer (LAUNCH.md)

    # The program file was renamed Jarvis.exe -> Zuvo.exe in 4.0.0-beta.2: keep "Start with Windows" pointing at it.
    asyncio.get_running_loop().run_in_executor(None, settings.refresh_startup)
    if hotpatch.enabled():
        tasks.spawn(hotpatch.loop(hub.broadcast, lambda: bool(hub.clients)), name="hotpatch")
    global job_manager, engine
    job_manager = jobs.JobManager(hub.broadcast, agent.brain, on_finished=_job_finished)
    jobs.MANAGER = job_manager
    # Jobs that were running or queued when Zuvo stopped carry on from their checkpoints (jobstore.py).
    tasks.spawn(job_manager.recover(), name="jobs-recover")
    if "pytest" not in sys.modules:
        tasks.spawn(datacare.auto_loop(), name="daily-backup")
    if care:
        tasks.spawn(hub.broadcast({"type": "notice", "level": "warn" if care == "failed" else "info", "text": {
            "restored": "Your data was restored from the backup you chose. What was there before is in Backups.",
            "erased": "Your Zuvo data was erased, as you asked.",
            "restore-skipped": "The backup you chose couldn't be read, so nothing was restored.",
            "failed": "The restore or erase you asked for failed; your data was left as it was."}.get(care, care)}),
                    name="datacare-notice")
    global team_manager
    team_manager = team.TeamManager(hub.broadcast, agent.brain, on_finished=_team_finished)
    team.MANAGER = team_manager
    agent.hooks.update(
        {
            "start_job": _hook_start_job,
            "cancel_job": _hook_cancel_job,
            "stop_all_jobs": _hook_stop_all_jobs,
            "pause_job": _hook_pause_job,
            "resume_job": _hook_resume_job,
            "start_team": _hook_start_team,
            "cancel_team": _hook_cancel_team,
            "run_routine": _hook_run_routine,
            "routines_changed": _hook_routines_changed,
            "skills_changed": _hook_skills_changed,
            "office_changed": _hook_office_changed,
            "save_last_skill": _hook_save_last_skill,
            "recording_changed": _hook_recording_changed,
            "headsup_changed": _hook_headsup_changed,
            "meeting_stop": _hook_meeting_stop,
        }
    )
    engine = routines.Engine(_fire_routine)
    loop = asyncio.get_running_loop()
    tasks.install_loop_guard(loop)
    meeting.COPILOT = meeting.Copilot(lambda ev: loop.call_soon_threadsafe(tasks.spawn, hub.broadcast(ev)))
    from . import background  # "I need your screen for a second" from the input thread (BACKGROUND.md)

    background.NOTIFY = lambda text: loop.call_soon_threadsafe(
        tasks.spawn, hub.broadcast({"type": "notice", "level": "info", "text": text}))
    background.STOPPED = lambda: bool(getattr(agent, "_stopped", False))
    from .sales import contacts as sales_contacts, intake as sales_intake  # OFFICE-SALES.md
    from . import remote_hook

    sales_intake.set_brain(lambda: agent.brain if agent else None)
    try:  # autopilot for office work + task journal across restarts (SMALL-BUSINESS.md, CONTINUITY.md)
        from . import continuity
        from .smallbiz import autopilot

        continuity.startup()
        autopilot.start(lambda: agent.brain if agent else None)
    except Exception:
        logger.exception("autopilot/continuity failed to start")
    try:  # the diary: one entry per day, kept for good (DIARY.md)
        from . import diary

        diary.start()
    except Exception:
        logger.exception("diary failed to start")
    remote_hook.register(lambda: agent)  # REMOTE: the door a future relay will use (remote_hook.py)
    sales_contacts.NOTIFY = lambda payload: loop.call_soon_threadsafe(tasks.spawn, hub.broadcast(payload))
    meeting.COPILOT.on_finished = lambda m: asyncio.run_coroutine_threadsafe(_finish_meeting(m), loop)
    RECORDER.on_stop = lambda ev, name, goal, why: asyncio.run_coroutine_threadsafe(
        _finish_recording(ev, name, goal, why), loop
    )
    screenmem.READER.busy = _jarvis_busy  # while Zuvo drives the screen, what it shows is Zuvo's work
    headsup.WATCHER = headsup.Watcher(_emit_headsup, busy=_jarvis_busy, explain=headsup.make_explainer(agent.brain))
    try:  # click self-calibration (calibrate.py): a background thread that waits 45 s; never blocks start-up
        from . import calibrate

        from .agent import UI_POOL as _ui_pool

        calibrate.start(busy=lambda: "working on a request" if _jarvis_busy() else "", executor=_ui_pool)
    except Exception:
        logger.warning("click calibration couldn't start", exc_info=True)
    replay.prune_soon()  # retention for the replay log, on its own thread
    logger.info(
        "Zuvo online. Brains: %s | tools: %d | STT: %s | TTS: %s",
        ", ".join(f"{p['name']}({p['model']})" for p in agent.brain.status() if p["configured"]),
        len(agent.tools),
        voice.stt_engine_name(),
        config.TTS_VOICE if config.TTS_ENABLED else "off",
    )
    with contextlib.suppress(Exception):
        voice.preload()
    _install_trace_alerts(loop)
    # Open the trace store (recovery of interrupted steps + retention) off the event loop: never delays startup.
    loop.run_in_executor(None, tracing.store)
    from . import undo

    asyncio.get_running_loop().run_in_executor(None, undo.prune)
    asyncio.get_running_loop().run_in_executor(None, _prune_audit_log)
    # Each long-running loop is supervised: if one crashes it is logged and started again, instead of
    # (say) reminders silently never firing again for the rest of the session.
    sched = tasks.supervise("reminders", lambda: scheduler.run_scheduler(hub.broadcast, lambda: bool(hub.clients)))
    tasks.spawn(_load_integrations(), name="integrations")
    watcher = headsup.WATCHER
    background = [
        tasks.supervise("file inbox", lambda: inbox.run_inbox(agent, hub.broadcast)),
        tasks.supervise("routines", engine.run),
        tasks.supervise("activity tracker", activity.run_tracker),
        tasks.supervise("heads-up", watcher.run),
        tasks.supervise("clipboard history", cliphistory.run_watcher),
        tasks.supervise("memory upkeep", memories.run_upkeep),
        tasks.supervise("screen recall", screenmem.run_reader),
        tasks.supervise("nightly benchmark", lambda: bench_mod.nightly_loop(_bench_done)),
        tasks.supervise("proof upkeep", _proof_upkeep),
    ]
    # Intelligence monitor: checks watched sources in worker threads, never on this loop. Idle until a
    # connected service offers something to watch.
    from . import alerts as intel_alerts

    def _deliver_alert(payload: dict) -> None:  # called from the monitor's worker thread
        loop.call_soon_threadsafe(tasks.spawn, hub.broadcast(payload))

    intel_alerts.ALERTER = intel_alerts.Alerter(_deliver_alert)
    from concurrent.futures import ThreadPoolExecutor

    from . import correlate as intel_correlate

    def _start_fix_job(task: str, title: str) -> str:  # called from a worker thread when you approve a suggestion
        assert job_manager is not None
        job = asyncio.run_coroutine_threadsafe(
            job_manager.start(task, title, source="Intelligence (you approved)"), loop).result(15)
        return f"Started background job {job.id}. It will ask before changing any file."

    intel_correlate.START_JOB = _start_fix_job
    intel_correlate.CORRELATOR = intel_correlate.Correlator(
        _deliver_alert, ThreadPoolExecutor(max_workers=2, thread_name_prefix="intel-correlate"))
    # The alerter decides first; the correlator then adds calendar checks and failure diagnoses as suggestions.
    intel_monitor.MONITOR = intel_monitor.Monitor(
        handlers=[intel_alerts.ALERTER.handle, intel_correlate.CORRELATOR.handle, knowstore.LEARNER.handle])
    intel_monitor.MONITOR.on_tick.append(intel_alerts.ALERTER.tick)
    from . import watches as intel_watches

    try:
        await asyncio.to_thread(intel_watches.register_all)  # feeds and pages you asked Zuvo to watch
    except Exception:
        logger.exception("Watches couldn't be loaded; the rest of Zuvo starts anyway")
    background.append(tasks.supervise("intelligence monitor", intel_monitor.MONITOR.run))
    # Knowledge (Feeds page): events become facts with source and date, research runs in its own thread, and the
    # daily briefing is made once a day. A broken knowledge store must not stop the rest of Zuvo.
    try:
        _start_knowledge(loop, _deliver_alert, background)
    except Exception:
        logger.exception("Knowledge store couldn't start; the rest of Zuvo starts anyway")
    try:
        await mobile.startup()  # the phone port, if you switched it on in Settings > Phone
    except Exception:
        # The phone is an extra: a broken phone setup must not stop the PC's Zuvo from starting.
        logger.exception("Phone app failed to start; the PC HUD works without it")
    yield
    if _trace_alert_listener[0]:
        trace_detect.remove_listener(_trace_alert_listener[0])
    with contextlib.suppress(Exception):
        st = tracing.store()
        if st is not None:
            await asyncio.to_thread(st.close)
    await mobile.shutdown()
    if intel_monitor.MONITOR:
        intel_monitor.MONITOR.stop()
    for t in background:
        t.cancel()
    if team_manager:
        with contextlib.suppress(Exception):
            await team_manager.cancel_all()
    sched.cancel()
    integrations.shutdown()
    if meeting.COPILOT and meeting.COPILOT.recording:
        meeting.COPILOT.stop()
    if RECORDER.active:
        RECORDER.on_stop = None
        RECORDER.stop("Zuvo is shutting down")


_trace_alert_listener: list = [None]


def _install_trace_alerts(loop: asyncio.AbstractEventLoop) -> None:
    """Detector alerts (trace_detect.py) reach the HUD from whatever thread raised them."""

    def listener(alert: dict) -> None:
        payload = {"type": "trace_alert", "alert": alert}
        notice = {"type": "notice", "level": "warn" if alert.get("severity") == "warn" else "info", "text": alert.get("title", "")}

        def send() -> None:
            tasks.spawn(hub.broadcast(payload), name="trace-alert")
            if alert.get("severity") == "warn":
                tasks.spawn(hub.broadcast(notice), name="trace-alert-notice")

        try:
            loop.call_soon_threadsafe(send)
        except RuntimeError:  # the loop is closing
            pass

    if _trace_alert_listener[0]:
        trace_detect.remove_listener(_trace_alert_listener[0])
    _trace_alert_listener[0] = listener
    trace_detect.add_listener(listener)


def _prune_audit_log() -> None:
    from . import db

    try:
        removed = db.prune()
        if removed:
            logger.info("Audit log: removed %d old entries", removed)
    except Exception:
        logger.debug("audit log prune failed", exc_info=True)


async def _load_integrations() -> None:
    try:
        status = await asyncio.to_thread(integrations.load)
    except Exception:
        logger.exception("Integration loading failed")
        return
    extra = sum(s.get("tools", 0) for s in status if s["status"] == "connected")
    logger.info("Integrations: %d loaded, %d extra tools", len(status), extra)
    await hub.broadcast({"type": "integrations", "items": status})


app = FastAPI(title="Zuvo", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
_api_limiter = RateLimiter(capacity=6, refill_seconds=10.0)  # /api/command: scripts and shortcuts, not floods
app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost", "http://127.0.0.1", "null"],
    allow_methods=["GET", "POST"],
    allow_headers=["*"],
)


def _check_http_token(token: str | None) -> None:
    if not is_token_valid(token):
        raise HTTPException(status_code=401, detail="Invalid token")


# Outermost layer: wrong Host (DNS rebinding), website Origins on the WebSocket and oversized bodies are refused
# before any route runs. Added last so it wraps CORS too.
app.add_middleware(LocalOnlyMiddleware)
app.include_router(mobile.admin_router)
from . import intel_api  # noqa: E402  (Settings > Intelligence)

app.include_router(intel_api.router)
from . import knowledge_api  # noqa: E402  (the Feeds page)

app.include_router(knowledge_api.router)
from . import direction_api  # noqa: E402  (Direction: paths for students and anyone finding their way)

app.include_router(direction_api.router)


@app.get("/api/save-places")
async def save_places_list(x_jarvis_token: str | None = Header(default=None)) -> dict:
    """Settings > Save locations: where each kind of file Zuvo makes goes."""
    if not is_token_valid(x_jarvis_token):
        raise HTTPException(status_code=401, detail="Invalid token")
    from . import save_places

    return {"places": await asyncio.to_thread(save_places.listing)}


@app.post("/api/save-places")
async def save_places_set(request: Request, x_jarvis_token: str | None = Header(default=None)) -> dict:
    """{"id": "downloads", "path": "D:/Inbox"}; an empty path puts it back to the default."""
    if not is_token_valid(x_jarvis_token):
        raise HTTPException(status_code=401, detail="Invalid token")
    from . import save_places

    body = await request.json()
    try:
        await asyncio.to_thread(save_places.set_place, str(body.get("id", "")), str(body.get("path", ""))[:1024])
    except save_places.PlaceError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e
    return {"places": await asyncio.to_thread(save_places.listing)}  # /api/mobile: Settings > Phone (PC token, localhost only)


@app.websocket("/ws/agent")
async def agent_ws(websocket: WebSocket, token: str = ""):
    if not is_token_valid(token):
        logger.warning("Rejected WebSocket: invalid or missing token.")
        await websocket.close(code=status.WS_1008_POLICY_VIOLATION)
        return
    await websocket.accept()
    hub.clients.add(websocket)
    assert agent is not None
    limiter = RateLimiter(capacity=20, refill_seconds=5.0)

    # One broken part (a corrupt settings row, a missing optional package) must never stop the HUD connecting,
    # or the HUD just shows "offline" forever. Each part of the hello falls back on its own and is logged.
    try:
        greeting = await asyncio.to_thread(scheduler.build_greeting)
    except Exception:
        logger.exception("Greeting failed")
        greeting = ""
    await hub.send(
        websocket,
        {
            "type": "hello",
            "greeting": greeting,
            "busy": _safe(lambda: agent.busy, None, "busy"),
            "brains": _safe(lambda: agent.brain.status(), None, "brains"),
            "stt": _safe(lambda: voice.stt_engine_name(), None, "stt"),
            "language": config.LANGUAGE,
            "tts": config.TTS_VOICE if config.TTS_ENABLED else None,
            "tools": len(agent.tools),
            "user": config.USER_NAME,
            "name": config.ASSISTANT_NAME,
            "ui": config.UI_STYLE,
            "wake_aliases": _safe(wakeword.aliases, config.WAKE_ALIASES, "wake aliases"),
            "settings": _safe(lambda: settings.current(), None, "settings"),
            "integrations": _safe(lambda: integrations.current_status(), None, "integrations"),
            "connections": _safe(lambda: connectors.public_list(), None, "connections"),
            "activity": _safe(lambda: activity.enabled(), None, "activity"),
            "headsup": _safe(lambda: headsup.enabled(), None, "headsup"),
            "setup": _safe(lambda: onboarding.state(), None, "setup"),
            "profile": _safe(lambda: user_profile.public(), None, "profile"),
            "brain_setup": _safe(lambda: onboarding.providers_state(), None, "brain_setup"),
            "autonomy": _safe(lambda: autonomy.status(), None, "autonomy"),
            "lessons": _safe(lambda: learning.public_list(), None, "lessons"),
            "learning": _safe(lambda: _learning_view(), None, "learning"),
            "memories": _safe(lambda: memories.public_state(), None, "memories"),
            "skills": _safe(lambda: _skills_payload(), None, "skills"),
            "screen_recall": _safe(lambda: screenmem.stats(), None, "screen_recall"),
            "office": _safe(_office_payload, None, "office"),
            "meeting": _safe(
                lambda: {"title": meeting.COPILOT.meeting.title, "started": meeting.COPILOT.meeting.started}
                if meeting.COPILOT and meeting.COPILOT.meeting
                else None,
                None,
                "meeting",
            ),
        },
    )
    for part in (scheduler.reminders_payload, _routines_payload, _workspaces_payload, _headsup_payload):
        payload = _safe(part, None, part.__name__)
        if payload:
            await hub.send(websocket, payload)
    if job_manager:
        for j in _safe(job_manager.list, [], "jobs")[:6]:
            await hub.send(websocket, {"type": "job", "job": j})
    if team_manager:
        for t in _safe(team_manager.list, [], "teams")[:4]:
            await hub.send(websocket, {"type": "team", "team": t})

    try:
        while True:
            raw_text = await websocket.receive_text()
            if not limiter.allow():
                await hub.send(websocket, {"type": "rejected", "reason": "Rate limit exceeded - slow down."})
                continue
            try:
                msg = parse_client_message(json.loads(raw_text))
            except (json.JSONDecodeError, MessageValidationError) as e:
                detail = str(e) if isinstance(e, MessageValidationError) else "Malformed JSON."
                await hub.send(websocket, {"type": "rejected", "reason": detail})
                continue

            if isinstance(msg, ChatMessage | StartMessage | TalkMessage):
                # Slow work (waiting for the previous task, learning, the model) runs in order in the background,
                # so a Stop sent meanwhile is read and acted on at once instead of queueing behind it.
                _spawn_ordered(websocket, msg)
                continue
            try:
                await _dispatch(websocket, msg)
            except WebSocketDisconnect:
                raise
            except Exception as e:
                # A bug in one handler (a settings write, a reload) used to drop the whole connection; now it is
                # logged, the HUD gets one plain line, and the socket stays up for the next message.
                logger.exception("HUD message %s failed", type(msg).__name__)
                with contextlib.suppress(Exception):
                    await hub.send(websocket, {"type": "notice", "level": "warn", "text": f"That didn't work: {type(e).__name__}: {str(e)[:160]}"})
    except WebSocketDisconnect:
        logger.info("HUD disconnected.")
    finally:
        hub.clients.discard(websocket)


_ordered: dict = {}


def _spawn_ordered(websocket, msg) -> None:
    lock = _ordered.setdefault(id(websocket), asyncio.Lock())

    async def run() -> None:
        async with lock:
            try:
                await _dispatch(websocket, msg)
            except Exception as e:
                logger.exception("HUD message %s failed", type(msg).__name__)
                with contextlib.suppress(Exception):
                    await hub.send(websocket, {"type": "notice", "level": "warn", "text": f"That didn't work: {type(e).__name__}: {str(e)[:160]}"})

    tasks.spawn(run(), name="hud-message")


def _safe(fn, default, what: str = ""):
    try:
        return fn()
    except Exception:
        logger.exception("HUD hello: %s failed", what or getattr(fn, "__name__", "part"))
        return default


async def _dispatch(websocket: WebSocket, msg) -> None:
    """One HUD message, already validated by schemas.parse_client_message."""
    assert agent is not None
    if isinstance(msg, ChatMessage):
        await _handle_user_text(websocket, msg.text, msg.voice, msg.images, msg.files, allow_paths=True, trace_id=msg.trace_id)
    elif isinstance(msg, StartMessage):
        await _handle_user_text(websocket, msg.goal, False)
    elif isinstance(msg, StopMessage):
        _talk_queue[0] = None  # "stop" also drops a task waiting its turn
        await agent.stop()
        await _talk_stop(websocket)
    elif isinstance(msg, TalkMessage):
        await _talk_start(websocket, msg.text)
    elif isinstance(msg, TalkStopMessage):
        talk.prefetch_cancel()
        await _talk_stop(websocket)
    elif isinstance(msg, TalkPrefetchMessage):
        await _talk_prefetch(msg.text)
    elif isinstance(msg, ConfirmMessage):
        agent.resolve_confirm(msg.id, msg.approved)
        if job_manager:
            job_manager.resolve_confirm(msg.id, msg.approved)
        if team_manager:
            team_manager.resolve_confirm(msg.id, msg.approved)
    elif isinstance(msg, ActionMessage):
        tasks.spawn(_hud_action(websocket, msg.name, msg.args), name=f"hud:{msg.name}")
    elif isinstance(msg, SettingsMessage):
        cur = await asyncio.to_thread(settings.update, msg.changes)
        await hub.broadcast({"type": "settings", "settings": cur})
    elif isinstance(msg, CancelReminderMessage):
        memory.cancel_reminder(msg.id)
        await hub.broadcast(scheduler.reminders_payload())
    elif isinstance(msg, ReloadIntegrationsMessage):
        await hub.send(websocket, {"type": "notice", "level": "info", "text": "Reloading integrations..."})
        await _load_integrations()
    elif isinstance(msg, NewSessionMessage):
        await agent.stop(silent=True)
        agent.clear_session()
        talk_session.clear()
        await hub.send(websocket, {"type": "notice", "level": "info", "text": "Fresh conversation."})
    elif isinstance(msg, PingMessage):
        await hub.send(websocket, {"type": "pong", "busy": agent.busy})


@app.post("/stt")
async def stt(request: Request, mode: str = "", x_jarvis_token: str | None = Header(default=None)):
    _check_http_token(x_jarvis_token)
    audio = await request.body()
    if len(audio) > 15 * 1024 * 1024:
        raise HTTPException(413, "Audio too large")
    latency.mark("stt_start")
    purpose = mode if mode in ("talk", "dictate", "command", "barge", "wake") else "listen"
    # A spoken request's trace starts here; the HUD gets the trace_id back, and a voice chat that follows joins it.
    # Background listening (wake word, barge-in) is traced lazily: kept only if it turns into a request or fails.
    lazy = purpose in ("listen", "barge", "wake")
    with tracing.span(
        "speech to text", "stt", source="talk" if mode == "talk" else "voice", lazy=lazy, purpose=purpose, audio_bytes=len(audio)
    ) as sp:
        try:
            # Talk, dictation and a command you pressed the mic for use the most accurate engine available (hosted
            # Whisper when a Groq key is set). Wake-word listening and barge-in stay on this PC, so background speech
            # is never uploaded. JARVIS_COMMAND_STT=local keeps commands local too.
            if mode == "command" and (config._get("JARVIS_COMMAND_STT", "auto") or "auto").strip().lower() == "local":
                mode = ""
            # Native audio front end (optional Rust module): removes noise and drops clips that hold only other,
            # more distant voices, so they never reach speech-to-text. Without the module the clip passes unchanged.
            audio, heard = await asyncio.to_thread(tracing.bind(audio_front.clean), audio, mode)
            if not heard:
                latency.mark("stt_done")
                sp.set(heard=False)
                return {"text": "", "trace_id": sp.trace_id}
            if mode in ("talk", "dictate", "command"):
                text = await asyncio.to_thread(tracing.bind(voice.transcribe_for), audio, mode)
            else:
                text = await asyncio.to_thread(tracing.bind(voice.transcribe), audio)
            if purpose != "dictate":  # "Zoovo, open Chrome" -> "Zuvo, open Chrome" (wakeword.py); dictation untouched
                fixed = wakeword.canonical(text)
                if fixed != text:
                    sp.set(name_fixed=True)
                text = fixed
            latency.mark("stt_done")
            sp.set(heard=True, chars=len(text or ""), engine=voice.stt_engine_name())
        except Exception as e:
            logger.warning("STT failed: %s", e)
            sp.fail(type(e).__name__, e)
            raise HTTPException(503, str(e)) from e
    if text and purpose in ("command", "talk", "listen"):
        tracing.stt_done(sp.trace_id)
    return {"text": text, "trace_id": sp.trace_id}


@app.post("/tts")
async def tts(request: Request, x_jarvis_token: str | None = Header(default=None)):
    _check_http_token(x_jarvis_token)
    if not config.TTS_ENABLED:
        raise HTTPException(503, "TTS disabled")
    body = await request.json()
    text = str(body.get("text", ""))[:2000]
    preview_voice = body.get("voice") if body.get("voice") in {v["id"] for v in settings.VOICES} else None
    latency.mark("tts_start")
    # Speech for a reply joins that reply's trace (the HUD sends the trace_id it got in the reply event).
    tid = tracing.valid_trace_id(body.get("trace_id")) or (None if preview_voice else tracing.reply_trace())
    with tracing.span("text to speech", "tts", trace_id=tid, chars=len(text), preview=bool(preview_voice)) as sp:
        try:
            audio = await asyncio.wait_for(voice.synthesize(text, preview_voice, body.get("rate")), timeout=20)
            latency.mark("tts_first")
            latency.mark("tts_done")
            sp.set(audio_bytes=len(audio or b""))
        except Exception as e:
            logger.info("TTS unavailable (%s) - HUD will use the system voice.", e)
            sp.fail(type(e).__name__, e)
            raise HTTPException(503, "TTS unavailable") from e
    return Response(content=audio, media_type="audio/mpeg")


@app.get("/status")
def status_endpoint(x_jarvis_token: str | None = Header(default=None)):
    _check_http_token(x_jarvis_token)
    assert agent is not None
    return {
        "brains": agent.brain.status(),
        "busy": agent.busy,
        "stt": voice.stt_engine_name(),
        "tts": config.TTS_VOICE,
        "tools": sorted(agent.tools),
    }


@app.get("/perf")
def perf_endpoint(x_jarvis_token: str | None = Header(default=None)):
    """The last requests broken down by model calls, tools and self-check."""
    _check_http_token(x_jarvis_token)
    return {"runs": perf.recent()}


@app.get("/latency")
def latency_endpoint(x_jarvis_token: str | None = Header(default=None)):
    """The last spoken turns, stage by stage, so slow voice can be measured instead of guessed at."""
    _check_http_token(x_jarvis_token)
    return {"turns": latency.recent()}


@app.get("/api/traces")
def traces_endpoint(failures: bool = False, limit: int = 50, x_jarvis_token: str | None = Header(default=None)):
    """Recent request traces (newest first). ?failures=true keeps only the ones where something failed."""
    _check_http_token(x_jarvis_token)
    return trace_export.list_traces(limit, failures)


@app.get("/api/traces/metrics")
def trace_metrics_endpoint(x_jarvis_token: str | None = Header(default=None)):
    _check_http_token(x_jarvis_token)
    return {"metrics": tracing.metrics(), "alerts": trace_detect.recent()}


@app.get("/api/traces/{trace_id}")
def trace_endpoint(trace_id: str, x_jarvis_token: str | None = Header(default=None)):
    _check_http_token(x_jarvis_token)
    got = trace_export.get_trace(trace_id)
    if got is None:
        raise HTTPException(404, "No such trace")
    return got


@app.get("/api/traces/{trace_id}/export")
def trace_export_endpoint(trace_id: str, x_jarvis_token: str | None = Header(default=None)):
    """One trace as the JSON bundle (the same content as the HUD's Export button writes to a file)."""
    _check_http_token(x_jarvis_token)
    b = trace_export.bundle(trace_id)
    if b is None:
        raise HTTPException(404, "No such trace")
    return b


# ---------- record / replay (REPLAY.md) and the resilience score (CHAOS.md)


def _trace_id_or_400(trace_id: str) -> str:
    tid = tracing.valid_trace_id(trace_id)
    if not tid:
        raise HTTPException(400, "Not a trace id")
    return tid


@app.get("/api/replay")
def replay_runs_endpoint(limit: int = 50, x_jarvis_token: str | None = Header(default=None)):
    _check_http_token(x_jarvis_token)
    return {"runs": replay.runs(max(1, min(int(limit), 200))), "on": replay.on(), "stats": dict(replay.STATS)}


# ---------- your data: backups, restore, download, erase, support report (DATA-CARE.md)


@app.get("/api/data/backups")
def data_backups(x_jarvis_token: str | None = Header(default=None)):
    _check_http_token(x_jarvis_token)
    return {"backups": datacare.list_backups(), "pending": {
        n: (datacare._dir() / f"{n}-pending.json").exists() for n in ("restore", "erase")}}


@app.post("/api/data/backup")
async def data_backup(x_jarvis_token: str | None = Header(default=None)):
    _check_http_token(x_jarvis_token)
    return await asyncio.to_thread(datacare.backup)


@app.post("/api/data/restore")
def data_restore(body: dict, x_jarvis_token: str | None = Header(default=None)):
    _check_http_token(x_jarvis_token)
    return {"text": datacare.request_restore(str(body.get("name", "")))}


@app.post("/api/data/erase")
def data_erase(body: dict, x_jarvis_token: str | None = Header(default=None)):
    _check_http_token(x_jarvis_token)
    return {"text": datacare.request_erase(str(body.get("confirm", "")))}


@app.post("/api/data/cancel")
def data_cancel(x_jarvis_token: str | None = Header(default=None)):
    _check_http_token(x_jarvis_token)
    return {"cancelled": datacare.cancel_pending()}


@app.post("/api/data/export")
async def data_export(x_jarvis_token: str | None = Header(default=None)):
    _check_http_token(x_jarvis_token)
    return await asyncio.to_thread(datacare.export_data)


@app.post("/api/data/support")
async def data_support(x_jarvis_token: str | None = Header(default=None)):
    _check_http_token(x_jarvis_token)
    return await asyncio.to_thread(datacare.support_report)


@app.post("/api/replay/{trace_id}/run")
async def replay_run_endpoint(trace_id: str, x_jarvis_token: str | None = Header(default=None)):
    """Run the recorded request again against stubs, in a child process (nothing touches the desktop or a model)."""
    _check_http_token(x_jarvis_token)
    tid = _trace_id_or_400(trace_id)
    return await asyncio.get_running_loop().run_in_executor(None, replay.run_isolated, tid)


@app.post("/api/replay/{trace_id}/promote")
async def replay_promote_endpoint(trace_id: str, request: Request, x_jarvis_token: str | None = Header(default=None)):
    _check_http_token(x_jarvis_token)
    tid = _trace_id_or_400(trace_id)
    try:
        body = await request.json()
    except Exception:
        body = {}
    name = str((body or {}).get("name", ""))[:60] if isinstance(body, dict) else ""
    try:
        path = replay.promote(tid, name)
    except ValueError as e:
        raise HTTPException(404, str(e)) from e
    return {"ok": True, "path": str(path), "name": path.stem}


@app.get("/api/replay/{trace_id}/bundle")
def replay_bundle_endpoint(trace_id: str, x_jarvis_token: str | None = Header(default=None)):
    _check_http_token(x_jarvis_token)
    tid = _trace_id_or_400(trace_id)
    if not replay.events(tid):
        raise HTTPException(404, "Nothing was recorded for this request")
    return Response(content=replay.bundle(tid), media_type="application/zip",
                    headers={"Content-Disposition": f'attachment; filename="zuvo-replay-{tid[:8]}.zip"'})


@app.get("/api/learning")
def learning_endpoint(x_jarvis_token: str | None = Header(default=None)):
    """Everything Zuvo has learned, in one place: your rules, standing preferences, lessons, pitfalls from failures,
    compiled shortcuts, and the run numbers the intelligence benchmark reads (INTELLIGENCE-2.md)."""
    _check_http_token(x_jarvis_token)
    from . import constraints, experience, intel_bench, standing_prefs

    return {"rules": constraints.public_list(), "prefs": standing_prefs.all_prefs(), "lessons": learning.public_list(),
            "experience": experience.public(), "compiled": compiler.public_list(), "bench": intel_bench.last()}


@app.post("/api/learning")
async def learning_change(request: Request, x_jarvis_token: str | None = Header(default=None)):
    """{"op": "rule_off"|"rule_on"|"rule_delete"|"pitfall_off"|"pitfall_on"|"pitfall_delete"|"forget_all"|
    "set_pref", "id": "...", "key": "...", "value": "..."}. Editing is only from your own token (HUD/PC)."""
    _check_http_token(x_jarvis_token)
    body = await request.json()
    if not _learning_apply(body):
        raise HTTPException(status_code=400, detail="Nothing changed.")
    return learning_endpoint(x_jarvis_token)


def _learning_view() -> dict:
    from . import constraints, experience, intel_bench, standing_prefs

    xp = experience.public()
    return {"type": "learning", "rules": constraints.public_list(), "prefs": standing_prefs.all_prefs(),
            "pitfalls": xp["pitfalls"][:40], "tricks": xp.get("tricks", [])[:30], "runs": xp["runs"], "enabled": xp["enabled"], "bench": intel_bench.last()}


def _learning_apply(body: dict) -> bool:
    from . import constraints, experience, standing_prefs

    op, rid = str(body.get("op", "")), str(body.get("id", ""))[:64]
    ok = False
    if op in ("rule_off", "rule_on"):
        ok = constraints.set_on(rid, op == "rule_on")
    elif op == "rule_delete":
        ok = constraints.remove(rid)
    elif op in ("pitfall_off", "pitfall_on"):
        ok = experience.set_status(rid, "off" if op == "pitfall_off" else "active")
    elif op == "pitfall_delete":
        ok = experience.forget(rid) > 0
    elif op == "forget_all":
        experience.forget()
        ok = True
    elif op == "set_pref" and str(body.get("key")) in standing_prefs.DEFAULTS:
        standing_prefs.set(str(body["key"]), str(body.get("value", ""))[:60])
        ok = True
    elif op == "reset_session":
        constraints.reset_session()
        ok = True
    return ok


@app.post("/api/intel-bench/run")
async def intel_bench_run(x_jarvis_token: str | None = Header(default=None)):
    """The intelligence benchmark (intel_bench.py), in a child process with a throwaway data folder."""
    _check_http_token(x_jarvis_token)
    from . import intel_bench

    return await asyncio.get_running_loop().run_in_executor(None, intel_bench.run_isolated)


@app.get("/api/resilience")
def resilience_endpoint(x_jarvis_token: str | None = Header(default=None)):
    _check_http_token(x_jarvis_token)
    return chaos.last() or {"score": None}


@app.post("/api/resilience/run")
async def resilience_run_endpoint(x_jarvis_token: str | None = Header(default=None)):
    """The fault-injection harness, in a child process with a throwaway data folder (a few seconds)."""
    _check_http_token(x_jarvis_token)
    return await asyncio.get_running_loop().run_in_executor(None, chaos.run_isolated)


async def _talk_start(ws: WebSocket, text: str) -> None:
    """Talk mode: answer out loud, fast. A new message while Zuvo is speaking cuts the old reply off."""
    global talk_task
    assert agent is not None
    from . import speechcheck

    if echo.is_echo(text) or speechcheck.looks_like_noise(text):
        # Her own voice from the speakers, or noise: not something you said (on the PC she answered both).
        logger.info("Talk: ignored echo/noise %r", text[:120])
        await hub.send(ws, {"type": "talk_ignored", "text": text[:200]})
        return
    await _talk_stop(ws, quiet=True)

    async def emit(payload: dict) -> None:
        await hub.send(ws, payload)

    wants_undo = talk.is_undo(text)
    if wants_undo:
        # "Undo" on its own means the last change on the computer, not a chat reply like "Opened."
        text = "Undo the last thing you just did on my computer."

    talk_trace = tracing.adopt_stt()

    async def run() -> None:
        assert agent is not None
        with tracing.span("talk turn", "request", trace_id=talk_trace, source="talk", title=text) as sp:
            task = await talk.run_turn(agent.brain, talk_session, text, emit)
            sp.set(handed_to_agent=bool(task))
            await _talk_after(task)

    async def _talk_after(task) -> None:
        assert agent is not None
        if wants_undo:
            task = "Undo the last change you made on the computer (use undo_last_request), then say what you undid."
        if task:
            # The model decided this needs the computer. It runs as a normal agent run, with the normal
            # approval rules. It is deliberately not routed through _handle_user_text: the words came
            # from the model, not from the person, so they can never switch on work-without-asking.
            if agent.busy and not wants_undo:
                # Something is already running (say, commenting on posts). Talking, or a voice in the room, must
                # not cancel it: the new task waits its turn. Saying "stop" still stops it at once.
                _talk_queue[0] = task
                await hub.send(ws, {"type": "notice", "level": "info", "text": "I'll do that when the current task is done."})
                if _talk_queue[1] is None or _talk_queue[1].done():
                    _talk_queue[1] = tasks.spawn(_talk_run_queued(), name="talk-queued")
                return
            await agent.submit(task, voice=True)

    talk_task = tasks.spawn(run(), name="talk")


_talk_queue: list = [None, None]  # [the latest task asked for while busy, the waiter]


async def _talk_run_queued() -> None:
    """Start the task asked for in Talk once the running one has finished. Only the latest one is kept."""
    assert agent is not None
    while agent.busy:
        await asyncio.sleep(0.5)
    task, _talk_queue[0] = _talk_queue[0], None
    if task:
        await agent.submit(task, voice=True)


async def _talk_prefetch(text: str) -> None:
    """Start the spoken reply early, from the transcript of your first pause (used only if the words match)."""
    assert agent is not None
    from . import speechcheck

    if not text.strip():
        talk.prefetch_cancel()
        return
    if echo.is_echo(text) or speechcheck.looks_like_noise(text):
        return
    loop = asyncio.get_running_loop()
    with contextlib.suppress(Exception):
        await loop.run_in_executor(None, talk.prefetch_start, agent.brain, talk_session, text)


async def _talk_stop(ws: WebSocket, quiet: bool = False) -> None:
    global talk_task
    if talk_task is not None and not talk_task.done():
        talk_task.cancel()
        with contextlib.suppress(asyncio.CancelledError, Exception):
            await talk_task
        if not quiet:
            await hub.send(ws, {"type": "talk_state", "state": "idle"})
    talk_task = None


async def _handle_user_text(
    ws: WebSocket,
    text: str,
    voice: bool,
    images: list[str] | None = None,
    files: list[str] | None = None,
    allow_paths: bool = False,
    trace_id: str | None = None,
) -> None:
    """Something the person typed or said at the HUD.

    This is the ONLY place their own words can switch work-without-asking mode on or off. The inbound
    API, the file inbox, background jobs and anything a web page says never pass through here.
    """
    assert agent is not None
    latency.mark("text_in")
    from . import speechcheck

    if voice and echo.is_echo(text):
        # Zuvo's own reply coming back through the microphone: never act on it (it used to make up requests).
        logger.info("Ignored own-voice echo: %r", text[:120])
        return
    if voice and speechcheck.looks_like_noise(text):
        # Background noise heard as letters ("PYM JBZ"). Acting on it would stop the task that's running.
        await hub.send(ws, {"type": "notice", "level": "info", "text": f"Didn't catch that (heard \u201c{text}\u201d)."})
        return
    if not voice and not images and not files:
        # Typed requests get their typos fixed first ("opne gmial" -> "open gmail"), in code, so the fast path and
        # the right tools still find them (typofix.py). The HUD says what was read.
        from . import typofix

        fixed, changes = typofix.fix(text)
        if changes:
            text = fixed
            await hub.send(ws, {"type": "notice", "level": "info", "text": typofix.note(changes, fixed)})
    from . import constraints, standing_prefs

    control = _control_word(text)
    if control:
        # Stop / pause / continue never wait for the model (INTELLIGENCE-2.md, "real-time interruption").
        await _control(ws, control, voice)
        return
    for note in standing_prefs.learn(text):  # "use Chrome only", "talk in English": kept across restarts
        await hub.send(ws, {"type": "notice", "level": "info", "text": note})
    for rule in constraints.learn(text):  # explicit instructions become rules the code enforces
        await hub.send(ws, {"type": "notice", "level": "info",
                                "text": f"Rule{' for this task' if rule.scope == 'task' else ''}: {rule.describe()}"})
    if voice and getattr(agent, "busy", False) and not _interrupts(text):
        # Heard while a task runs and it isn't "stop" or a correction: a voice in the room, the TV, or the next
        # thing to do. It waits its turn instead of stopping the task (on the PC, misheard words kept stopping work).
        _talk_queue[0] = text
        await hub.send(ws, {"type": "notice", "level": "info",
                            "text": "I'll do that when the current task is done. Say \u201cstop\u201d to stop it now."})
        if _talk_queue[1] is None or _talk_queue[1].done():
            _talk_queue[1] = tasks.spawn(_talk_run_queued(), name="voice-queued")
        return
    cmd = autonomy.parse_command(text)
    if cmd:
        if cmd.action == "grant":
            autonomy.grant(cmd.minutes)
        else:
            autonomy.revoke()
        await hub.broadcast(autonomy.event())
        if autonomy.is_only_command(text):
            await hub.send(ws, {"type": "reply", "text": autonomy.acknowledgement(cmd), "speak": voice, "status": "ok"})
            return
    await _learn_from(text)
    await _learn_trick(ws, text)
    if getattr(agent, "busy", False) and not images and not files and getattr(agent, "steer", None) and agent.steer(text):
        # A message while a task runs steers it (STEERING.md): no "Stopped", no lost work. "Stop" still stops.
        return
    tid = tracing.claim_stt(trace_id) or (tracing.adopt_stt() if voice else None)
    joined = {"trace_id": tid} if tid else {}  # only when there is one: keeps submit()'s old call shape otherwise
    if files:
        await agent.submit(text, voice=voice, images=images, files=files, allow_paths=allow_paths, **joined)
    else:
        await agent.submit(text, voice=voice, images=images, **joined)


_HEY = r"^\W*(?:(?:hey|ok|okay|please|yo)\W+)?(?:(?:zuvo|jarvis|nova)\W+)?(?:please\W+)?"
_TAIL_WORDS = r"(?:\W+(?:the task|the work|this task|it|this|that|everything|all|now|right now|please|zuvo|jarvis|nova))*\W*$"
_CONTROL = {
    "stop": re.compile(_HEY + r"(stop|cancel|stop it|stop that|stop now|cancel that|abort|ruko|ruk jao|bas|bas karo|band karo|"
                       r"رکو|بس|بس کرو)" + _TAIL_WORDS, re.I),
    "pause": re.compile(_HEY + r"(pause|pause it|hold on|wait|ek minute|thehro)" + _TAIL_WORDS, re.I),
    "resume": re.compile(_HEY + r"(continue|resume|carry on|go on|keep going|jari rakho|chalo)" + _TAIL_WORDS, re.I),
}
_paused: dict = {"goal": ""}


def _control_word(text: str) -> str:
    for name, rx in _CONTROL.items():
        if rx.match(text or ""):
            if name == "resume" and not _paused["goal"]:
                return ""  # "continue" with nothing paused is an ordinary message
            if name in ("pause", "stop") and not getattr(agent, "busy", False) and name == "pause":
                return ""
            return name
    return ""


async def _control(ws, name: str, voice: bool) -> None:
    assert agent is not None
    if name in ("stop", "pause"):
        goal = getattr(agent, "current_goal", "") if agent.busy else ""
        _talk_queue[0] = None
        await agent.stop(silent=True)  # the task itself answers "Stopped": one message, not "Stopping." + "Stopped."
        await _talk_stop(ws)
        await hub.broadcast({"type": "speech_stop"})
        _paused["goal"] = goal if name == "pause" else ""
        if name == "pause":
            say = "Paused. Say \u201ccontinue\u201d to pick it up again." if goal else "Nothing is running."
            await hub.send(ws, {"type": "reply", "text": say, "speak": voice, "status": "ok"})
        return
    goal, _paused["goal"] = _paused["goal"], ""
    await agent.submit(f"Continue this task from where you stopped (check the screen first, don't redo finished "
                       f"steps): {goal}", voice=voice)


_INTERRUPT = re.compile(
    r"\b(stop|cancel|wait|no|not|don'?t|dont|never|wrong|instead|undo|nahi|nahin|mat|ruko|bas|band karo|chhodo)\b|"
    r"رکو|نہیں|بس", re.I)


def _interrupts(text: str) -> bool:
    """Words that should cut into a running task: a stop or a correction."""
    return bool(_INTERRUPT.search(text or ""))


_LEARN_IT = re.compile(
    r"\b(learn|remember|memori[sz]e|note|save|keep)\s+(it|this|that|this trick|that trick|how|what you (just )?did|"
    r"the thing you (have )?done( right now)?)\b|\byaad rakh\w*|\bseekh (lo|lein|le)\b", re.I)


async def _learn_trick(ws, text: str) -> None:
    """'Learn it so you don't waste my time': keep what just worked on this site (experience.py, tricks)."""
    if not _LEARN_IT.search(text or ""):
        return
    from . import experience

    steps = list(getattr(agent, "_recent_steps", None) or [])
    how = experience.describe_steps(steps)
    site = experience.current_site()
    if not how or not site:
        return
    trick = experience.note_trick(site, "what worked: " + how, source="you")
    if trick:
        await hub.send(ws, {"type": "notice", "level": "info", "text": f"Learned for {site}: {how}."})


async def _learn_from(text: str) -> None:
    """Pick up standing instructions and corrections from what the person said (HUD messages only)."""
    assert agent is not None
    try:
        if learning.capture_standing(text) is not None:
            await hub.broadcast({"type": "lessons", "items": learning.public_list()})
        elif learning.looks_like_correction(text) and agent.last_reply:
            previous = next((h["text"] for h in reversed(agent.history) if h["role"] == "user"), "")
            from . import experience

            tools = [n for n, _ in getattr(agent, "run_actions", [])]
            asyncio.get_running_loop().run_in_executor(None, experience.note_correction, previous, tools)
            tasks.spawn(_distill_correction(previous, agent.last_reply, text), name="learn")
    except Exception:
        logger.debug("learning from a message failed", exc_info=True)
    tasks.spawn(_remember_from(text), name="remember")


_last_extract = 0.0
EXTRACT_EVERY = 20.0  # seconds between model calls that pull memories out of what you said


async def _remember_from(text: str) -> None:
    """Long-term memory from what the person said (HUD messages only, never tool output or web pages):
    clear statements ("my sister's name is Sara", "remember that...") are kept straight away; other messages
    that sound like they're about you are given to the model, at most every EXTRACT_EVERY seconds, in the
    background, so the reply is never slower for it."""
    global _last_extract
    assert agent is not None
    try:
        if not memories.auto_enabled():
            return
        saved = await asyncio.to_thread(memories.capture, text)
        if saved is not None and saved.action != "refused":
            await _broadcast_memories()
            return
        now = time.monotonic()
        if memories.worth_extracting(text) and now - _last_extract >= EXTRACT_EVERY:
            _last_extract = now
            found = await asyncio.to_thread(memories.extract, agent.brain, text, agent.last_reply or "")
            if found:
                await _broadcast_memories()
    except Exception:
        logger.debug("remembering from a message failed", exc_info=True)


async def _broadcast_memories(ws: WebSocket | None = None, query: str = "", kind: str = "") -> None:
    if query or kind:
        state = await asyncio.to_thread(memories.list_all, query, kind)
        state.update({"embedder": memories.embedder_name(), "auto": memories.auto_enabled()})
    else:
        state = await asyncio.to_thread(memories.public_state)
    payload = {"type": "memories", **state}
    if ws is not None:
        await hub.send(ws, payload)
    else:
        await hub.broadcast(payload)


def _int_arg(raw) -> int | None:
    return raw if isinstance(raw, int) and not isinstance(raw, bool) else None


async def _distill_correction(previous: str, reply: str, correction: str) -> None:
    """In the background: turn 'no, I meant the other folder' into a lasting rule, if it is one."""
    assert agent is not None
    rule = await asyncio.to_thread(learning.distill_correction, agent.brain, previous, reply, correction)
    if rule and learning.add(rule, kind="correction", source="corrected") is not None:
        await hub.broadcast({"type": "lessons", "items": learning.public_list()})


async def _trace_action(ws, name: str, args: dict) -> None:
    """The Trace view (trace-ui.ts): list requests, open one step by step, export one, see and clear alerts."""
    if name == "trace_list":
        before = args.get("before")
        got = await asyncio.to_thread(
            trace_export.list_traces,
            _int_arg(args.get("limit")) or 50,
            args.get("failures_only") is True,
            float(before) if isinstance(before, int | float) and not isinstance(before, bool) else None,
        )
        await hub.send(ws, {"type": "traces", **got, "failures_only": args.get("failures_only") is True, "metrics": tracing.metrics()})
    elif name == "trace_get":
        got = await asyncio.to_thread(trace_export.get_trace, str(args.get("trace_id", ""))[:40])
        if got is None:
            await hub.send(ws, {"type": "notice", "level": "info", "text": "That trace isn't saved any more."})
        else:
            await hub.send(ws, {"type": "trace", **got})
    elif name == "trace_export":
        if hasattr(ws, "device_id"):
            raise PermissionError("Export traces at the PC.")
        res = await asyncio.to_thread(trace_export.export, str(args.get("trace_id", ""))[:40])
        await hub.send(ws, {"type": "trace_exported", **res})
        text = f"Saved the trace to {res['path']}" if res.get("ok") else res.get("error", "Couldn't export it.")
        await hub.send(ws, {"type": "notice", "level": "info" if res.get("ok") else "warn", "text": text})
    elif name in ("trace_alerts", "trace_alerts_ack"):
        if name == "trace_alerts_ack":
            st = tracing.store()
            if st is not None:
                await asyncio.to_thread(st.ack_alerts)
        await hub.send(ws, {"type": "trace_alerts", "items": await asyncio.to_thread(trace_export.alerts, 30)})


async def _proof_action(ws, name: str, args: dict) -> None:
    """Proof cards (proofs.py): list them, open one with every diff and picture, approve or reject one."""
    from . import proofs, proofwork
    from .agent import IO_POOL

    if name == "proof_list":
        items = await asyncio.to_thread(proofs.recent, 20)
        await hub.send(ws, {"type": "proofs", "items": [proofs.public(p) for p in items], "mode": proofwork.mode()})
        return
    pid = str(args.get("id", ""))[:60]
    if name == "proof_get":
        p = proofs.get(pid)
        if p:
            await hub.send(ws, {"type": "proof", "proof": proofs.public(p, full=True), "full": True})
        return
    who = f"phone {getattr(ws, 'name', '')}".strip() if hasattr(ws, "device_id") else "HUD"
    approved = args.get("approved") is True
    p = await asyncio.get_running_loop().run_in_executor(IO_POOL, proofs.decide, pid, approved, who)
    await hub.broadcast({"type": "proof", "proof": proofs.public(p)})
    note = proofwork.after_decision(p)
    if note and agent is not None:
        agent.pending_notes.append(note)
    text = {
        "committed": "Applied. The real files now match the proof (say 'undo that' to reverse it).",
        "rejected": "Rejected. Nothing was changed.",
        "failed": f"Couldn't apply it: {(p.get('result') or {}).get('error', 'unknown problem')}",
    }.get(str(p.get("status")), "")
    if text:
        await hub.broadcast({"type": "notice", "level": "warn" if p.get("status") == "failed" else "info", "text": text})


async def _office_action(ws: WebSocket, name: str, args: dict) -> None:
    """Settings > Office & sales buttons (office-ui.ts)."""
    from .office import business
    from .sales import appdrive, contacts, playbooks

    if name != "office_get" and hasattr(ws, "device_id"):
        raise PermissionError("Change Office & sales settings at the PC.")
    if name == "office_save_business":
        raw = args.get("changes")
        await asyncio.to_thread(business.update, raw if isinstance(raw, dict) else {})
    elif name == "office_places_key":
        key = str(args.get("key", "")).strip()[:200]
        from . import keystore

        await asyncio.to_thread(keystore.put, contacts.PLACES_KEY, key)
        if key:
            os.environ[contacts.PLACES_KEY] = key
        else:
            os.environ.pop(contacts.PLACES_KEY, None)
    elif name == "office_app_delete":
        await asyncio.to_thread(appdrive.delete, str(args.get("name", ""))[:80])
    elif name == "office_playbook_delete":
        await asyncio.to_thread(playbooks.delete, str(args.get("name", ""))[:80])
    elif name == "office_playbook_run":
        pname = str(args.get("name", ""))[:80]
        if agent is not None and playbooks.get(pname):
            await agent.submit(f"run {pname}")
    await hub.send(ws, await asyncio.to_thread(_office_payload))


async def _hud_action(ws: WebSocket, name: str, args: dict) -> None:
    """Buttons and toggles in the HUD that act directly, without a model call."""
    from .agent import IO_POOL, UI_POOL

    loop = asyncio.get_running_loop()
    try:
        if name == "pc_control":
            from . import remote_control

            act = str(args.get("action", ""))
            sub = args.get("args") if isinstance(args.get("args"), dict) else {}
            refusal = remote_control.check(act, sub)
            if act == "stop_all" and not refusal:
                if agent:
                    await agent.stop()
                if team_manager:
                    await team_manager.cancel_all()
                if job_manager:
                    await job_manager.stop_all()
                text = "Stopped everything."
            elif refusal:
                text = refusal
            else:
                who = getattr(ws, "name", "") or "HUD"
                text = await loop.run_in_executor(UI_POOL, remote_control.run, act, sub, f"phone {who}" if hasattr(ws, "device_id") else "HUD")
            await hub.send(ws, {"type": "notice", "level": "warn" if refusal else "info", "text": text, "control": act})
        elif name == "lock_jarvis":
            who = f"phone {getattr(ws, 'name', '')}".strip() if hasattr(ws, "device_id") else "HUD"
            st = policy.set_locked(True, by=who)
            await hub.broadcast({"type": "security", "policy": st})
            await hub.broadcast({"type": "notice", "level": "warn", "text": f"Zuvo is locked ({who}). Unlock it at the PC in Settings > Security."})
        elif name == "security_unlock":
            if hasattr(ws, "device_id"):  # belt and braces: phones can lock, only the PC can unlock
                raise PermissionError("Unlock Zuvo at the PC.")
            st = policy.set_locked(False, by="HUD")
            await hub.broadcast({"type": "security", "policy": st})
        elif name == "security_status":
            await hub.send(ws, {"type": "security", "policy": policy.status(), "log": audit.verify()})
        elif name in ("proof_list", "proof_get", "proof_decide"):
            await _proof_action(ws, name, args)
        elif name in ("trace_list", "trace_get", "trace_export", "trace_alerts", "trace_alerts_ack"):
            await _trace_action(ws, name, args)
        elif name in ("compiled_list", "compiled_toggle"):
            from . import compiler

            if name == "compiled_toggle":
                compiler.set_status(int(args.get("id", 0) or 0), args.get("on") is True)
            await hub.send(ws, {"type": "compiled", "items": compiler.public_list()})
        elif name in ("bench_summary", "bench_run"):
            from . import bench

            if name == "bench_run":
                if hasattr(ws, "device_id"):
                    raise PermissionError("Start the benchmark at the PC.")
                await hub.broadcast({"type": "notice", "level": "info", "text": bench.start()})
            await hub.send(ws, {"type": "bench", "summary": await asyncio.to_thread(bench.summary)})
        elif name == "security_check":
            from . import security_check

            lines = await loop.run_in_executor(IO_POOL, security_check.run)
            await hub.send(ws, {"type": "security", "policy": policy.status(), "checks": lines, "log": audit.verify()})
        elif name == "policy_rule":
            st = policy.set_rule(str(args.get("target", "")), str(args.get("action", "")))
            await hub.broadcast({"type": "security", "policy": st})
        elif name == "audit_recent":
            await hub.send(ws, {"type": "security", "policy": policy.status(), "log": audit.verify(), "recent": audit.recent(int(args.get("limit", 30) or 30))})
        elif name == "urgent_ack":
            uid = str(args.get("id", ""))[:20]
            dev = {"name": getattr(ws, "name", "HUD")}
            await mobile.acknowledge_urgent(uid, dev)
        elif name == "cancel_job" and job_manager:
            await job_manager.cancel(str(args.get("id", "")))
        elif name == "pause_job" and job_manager:
            await job_manager.pause(str(args.get("id", "")))
        elif name == "resume_job" and job_manager:
            await job_manager.resume(str(args.get("id", "")))
        elif name == "cancel_team" and team_manager:
            await team_manager.cancel(str(args.get("id", "")))
        elif name == "run_routine":
            await _hook_run_routine({"id": args.get("id")})
        elif name == "toggle_routine":
            routines.set_enabled(args.get("id"), bool(args.get("enabled")))
            await hub.broadcast(_routines_payload())
        elif name == "delete_routine":
            routines.delete(args.get("id"))
            await hub.broadcast(_routines_payload())
        elif name == "hotpatch_check":
            from . import hotpatch

            try:
                msg = await asyncio.to_thread(hotpatch.check_now)
            except Exception as e:
                msg = f"Couldn't check for updates: {e}"
            await hub.send(ws, {"type": "notice", "level": "info", "text": msg})
            await hub.send(ws, {"type": "settings", "settings": settings.current()})
        elif name == "set_activity":
            activity.set_enabled(bool(args.get("enabled")))
            await hub.broadcast({"type": "activity", "enabled": activity.enabled()})
        elif name == "setup_test_key":
            ok, text = await asyncio.to_thread(onboarding.test_gemini_key, str(args.get("key", "")))
            await hub.send(ws, {"type": "setup_result", "step": "key", "ok": ok, "message": text})
        elif name == "setup_save":
            assert agent is not None
            res = await asyncio.to_thread(onboarding.save, dict(args.get("values") or {}), agent.brain)
            await hub.send(ws, {"type": "setup_result", "step": args.get("step", ""), **res})
            if res["ok"]:
                await hub.broadcast({"type": "settings", "settings": settings.current()})
                if (args.get("values") or {}).get("brain_key"):
                    bs = onboarding.providers_state()
                    await hub.broadcast(
                        {"type": "brain_setup", "providers": bs["providers"], "order": bs["order"], "brains": agent.brain.status()}
                    )
        elif name == "profile_save":
            values = dict(args.get("values") or {})
            ident = {k: str(values.pop(k)) for k in ("user_name", "user_title", "city") if values.get(k) is not None}
            if ident:
                settings.update(ident)
                await hub.broadcast({"type": "settings", "settings": settings.current()})
            await asyncio.to_thread(user_profile.update, values)
            await hub.broadcast({"type": "profile", "profile": user_profile.public()})
        elif name == "set_language":
            # Talk's "I speak" switch: English, or Urdu and English mixed. Switches the speech model too.
            lang = str(args.get("lang", ""))
            ok = await asyncio.to_thread(voice.set_language, lang)
            await hub.send(ws, {"type": "language", "lang": config.LANGUAGE, "ok": ok, "stt": voice.stt_engine_name()})
        elif name == "warm_voice":
            voice.warm()
            if agent is not None:
                talk.prewarm(agent.brain)  # open the connection to the talk model while they are still speaking
        elif name in ("office_get", "office_save_business", "office_places_key", "office_app_delete",
                      "office_playbook_delete", "office_playbook_run"):
            await _office_action(ws, name, args)
        elif name == "learning_list":
            await hub.send(ws, await asyncio.to_thread(_learning_view))
        elif name == "learning_change":
            if hasattr(ws, "device_id"):
                raise PermissionError("Change what Zuvo has learned at the PC.")
            await asyncio.to_thread(_learning_apply, dict(args))
            await hub.broadcast(await asyncio.to_thread(_learning_view))
        elif name == "lesson_delete":
            raw = args.get("id")
            if isinstance(raw, int) and not isinstance(raw, bool):
                learning.delete(raw)
            await hub.broadcast({"type": "lessons", "items": learning.public_list()})
        elif name == "memory_list":
            await _broadcast_memories(ws, str(args.get("query", ""))[:200], str(args.get("kind", ""))[:20])
        elif name == "memory_add":
            saved = await asyncio.to_thread(
                memories.remember, str(args.get("text", ""))[:400], str(args.get("kind", "")), "said", bool(args.get("pinned"))
            )
            if saved.action == "refused":
                await hub.send(ws, {"type": "notice", "level": "warn", "text": f"Not saved: {saved.reason}."})
            await _broadcast_memories()
        elif name == "memory_update":
            mid = _int_arg(args.get("id"))
            if mid is not None:
                text = args.get("text")
                kind = args.get("kind")
                pinned = args.get("pinned")
                await asyncio.to_thread(
                    memories.update,
                    mid,
                    str(text)[:400] if isinstance(text, str) else None,
                    str(kind) if isinstance(kind, str) else None,
                    pinned if isinstance(pinned, bool) else None,
                )
            await _broadcast_memories()
        elif name == "memory_delete":
            mid = _int_arg(args.get("id"))
            if mid is not None:
                await asyncio.to_thread(memories.delete, mid)
            await _broadcast_memories()
        elif name == "memory_forget_all":
            if args.get("confirm") == "forget everything":  # the HUD asks twice before sending this
                n = await asyncio.to_thread(memories.forget_everything)
                await hub.send(ws, {"type": "notice", "level": "info", "text": f"Forgot {n} memories."})
            await _broadcast_memories()
        elif name == "memory_auto":
            memories.set_auto(bool(args.get("on")))
            await _broadcast_memories()
        elif name == "skill_list":
            await hub.send(ws, await asyncio.to_thread(_skills_payload))
        elif name == "skill_run":
            assert agent is not None
            # Through the agent, so the skill's approvals, the screen lock and Stop all work as usual.
            s = skills.find(str(args.get("name", ""))[:80])
            if s is None:
                await hub.send(ws, {"type": "notice", "level": "warn", "text": "That skill is gone."})
            elif agent.busy:
                await hub.send(ws, {"type": "notice", "level": "info", "text": "I'm busy; try again when I'm done."})
            else:
                values = {str(k)[:30]: str(v)[:200] for k, v in dict(args.get("params") or {}).items() if str(v).strip()}
                extra = f" with {json.dumps(values, ensure_ascii=False)}" if values else ""
                await agent.submit(f'Run the skill "{s.name}"{extra}.', voice=False)
        elif name == "skill_delete":
            await asyncio.to_thread(skills.delete, str(args.get("name", ""))[:80])
            await hub.broadcast(await asyncio.to_thread(_skills_payload))
        elif name == "skill_rename":
            try:
                await asyncio.to_thread(skills.rename, str(args.get("name", ""))[:80], str(args.get("to", ""))[:60])
            except skills.SkillError as e:
                await hub.send(ws, {"type": "notice", "level": "warn", "text": str(e)})
            await hub.broadcast(await asyncio.to_thread(_skills_payload))
        elif name == "skill_save_last":
            text = await _hook_save_last_skill({"name": str(args.get("name", ""))[:60]})
            await hub.send(ws, {"type": "notice", "level": "info", "text": text or "Saved."})
        elif name == "record_start":
            err = RECORDER.start(str(args.get("name", ""))[:60], "")
            if err:
                await hub.send(ws, {"type": "notice", "level": "warn", "text": err})
            await hub.broadcast(_skills_payload())
        elif name == "record_stop":
            await asyncio.to_thread(RECORDER.stop, "you pressed Stop")
            await hub.broadcast(_skills_payload())
        elif name == "recall_set":
            await asyncio.to_thread(screenmem.set_enabled, bool(args.get("on")))
            await hub.broadcast(await asyncio.to_thread(_recall_payload))
        elif name == "recall_exclude":
            raw = args.get("items")
            items = [str(x) for x in raw][:50] if isinstance(raw, list) else []
            await asyncio.to_thread(screenmem.set_excluded, items)
            await hub.broadcast(await asyncio.to_thread(_recall_payload))
        elif name == "recall_search":
            hits = await asyncio.to_thread(
                screenmem.search, str(args.get("query", ""))[:200], str(args.get("when", ""))[:20], "", 20
            )
            await hub.send(ws, {"type": "recall_results", "query": str(args.get("query", ""))[:200],
                                "items": [h.public() for h in hits]})
        elif name == "recall_clear":
            if args.get("confirm") == "forget everything":  # the HUD asks twice before sending this
                n = await asyncio.to_thread(screenmem.clear)
                await hub.send(ws, {"type": "notice", "level": "info", "text": f"Forgot {n} screen readings."})
            await hub.broadcast(await asyncio.to_thread(_recall_payload))
        elif name == "autonomy_set":
            if bool(args.get("on")):
                raw = args.get("minutes")
                minutes = float(raw) if isinstance(raw, int | float) and not isinstance(raw, bool) and raw > 0 else None
                autonomy.grant(minutes)
            else:
                autonomy.revoke()
            await hub.broadcast(autonomy.event())
        elif name in ("connection_enable", "connection_health", "connection_watch"):
            cid = str(args.get("id", ""))
            if name == "connection_enable":
                res = await asyncio.to_thread(connectors.set_enabled, cid, bool(args.get("on")))
            elif name == "connection_watch":
                res = await asyncio.to_thread(connectors.set_source_enabled, cid, str(args.get("source", "")),
                                              bool(args.get("on")))
            else:
                res = await asyncio.to_thread(connectors.health, cid)
            await hub.send(ws, {"type": "connection_result", "id": cid, **res})
            await hub.broadcast({"type": "connections", "items": connectors.public_list()})
        elif name in ("connection_save", "connection_test", "connection_disconnect", "connection_signin"):
            cid = str(args.get("id", ""))
            values = {str(k): str(v) for k, v in dict(args.get("values") or {}).items() if isinstance(v, str | int)}
            if name == "connection_save":
                res = await asyncio.to_thread(connectors.save, cid, values)
            elif name == "connection_signin":
                await hub.send(ws, {"type": "connection_result", "id": cid, "ok": True, "pending": True,
                                    "message": "Finish signing in in the browser tab that just opened..."})
                res = await asyncio.to_thread(connectors.google_sign_in, values)
            elif name == "connection_test":
                res = await asyncio.to_thread(connectors.test, cid)
            else:
                res = await asyncio.to_thread(connectors.disconnect, cid)
            await hub.send(ws, {"type": "connection_result", "id": cid, **res})
            await hub.broadcast({"type": "connections", "items": connectors.public_list()})
        elif name == "settings_checkup":
            from . import checkup

            await hub.send(ws, {"type": "checkup", "running": True})
            res = await asyncio.to_thread(checkup.run)
            await hub.send(ws, {"type": "checkup", "running": False, **res})
            await hub.broadcast({"type": "connections", "items": connectors.public_list()})
        elif name == "provider_test":
            pid = str(args.get("provider", ""))
            res = await asyncio.to_thread(
                onboarding.check_provider,
                pid,
                str(args.get("key", "")),
                str(args.get("model", "")),
                str(args.get("base", "")),
            )
            await hub.send(
                ws,
                {
                    "type": "provider_result",
                    "kind": "test",
                    "provider": pid,
                    "ok": res["ok"],
                    "message": res["message"],
                    "models": res["installed"],
                    "catalog": res["catalog"],
                    "model": res["model"],
                },
            )
        elif name == "provider_models":
            # The Settings model picker: free and paid models, live from the provider when it can be asked.
            pid = str(args.get("provider", ""))
            cat = await asyncio.to_thread(
                onboarding.catalog, pid, str(args.get("key", "")), str(args.get("base", ""))
            )
            await hub.send(ws, {"type": "provider_result", "kind": "models", "provider": pid, "ok": True, "message": "", "catalog": cat})
        elif name == "provider_save":
            assert agent is not None
            res = await asyncio.to_thread(onboarding.save_providers, dict(args.get("values") or {}), agent.brain)
            await hub.send(ws, {"type": "provider_result", "kind": "save", **res})
            if res["ok"]:
                await hub.broadcast(
                    {
                        "type": "brain_setup",
                        "providers": res["providers"],
                        "order": res["order"],
                        "brains": agent.brain.status(),
                    }
                )
        elif name == "meeting_start":
            assert meeting.COPILOT is not None
            text = await asyncio.to_thread(meeting.COPILOT.start, str(args.get("title", "")))
            await hub.send(ws, {"type": "notice", "level": "info", "text": text})
        elif name == "meeting_stop":
            await hub.send(ws, {"type": "notice", "level": "info", "text": "Writing the meeting notes..."})
            text = await _hook_meeting_stop({})
            if text and text.startswith("No meeting"):
                await hub.send(ws, {"type": "notice", "level": "info", "text": text})
        elif name == "meeting_track":
            text = await asyncio.to_thread(meeting.track_actions, int(args.get("id") or 0) or None)
            await hub.send(ws, {"type": "notice", "level": "info", "text": text})
            await hub.broadcast(scheduler.reminders_payload())
        elif name == "open_meeting_notes":
            rec = meeting.get(int(args.get("id") or 0) or None)
            if rec and rec.get("path"):
                import os

                await asyncio.to_thread(os.startfile, rec["path"])  # type: ignore[attr-defined]
        elif name == "set_headsup":
            headsup.set_enabled(bool(args.get("enabled")))
            await hub.broadcast(_headsup_payload())
        elif name == "headsup_mute":
            headsup.set_muted(str(args.get("app", "")), bool(args.get("mute", True)))
            await hub.broadcast(_headsup_payload())
        elif name == "clear_activity":
            n = await asyncio.to_thread(activity.clear)
            await hub.send(ws, {"type": "notice", "level": "info", "text": f"Activity history cleared ({n} entries)."})
        elif name == "restore_workspace":
            from .tools.automation import restore_workspace

            out = await loop.run_in_executor(UI_POOL, restore_workspace, str(args.get("name", "")))
            await hub.send(ws, {"type": "notice", "level": "info", "text": out})
        elif name == "delete_workspace":
            from .tools.automation import delete_workspace

            delete_workspace(str(args.get("name", "")))
            await hub.broadcast(_workspaces_payload())
        elif name == "grab_selection":
            sel = await loop.run_in_executor(UI_POOL, textactions.grab_selection)
            await hub.send(ws, {"type": "selection", **sel})
        elif name == "text_action":
            assert agent is not None
            text = await loop.run_in_executor(
                IO_POOL,
                textactions.run_action,
                agent.brain,
                str(args.get("action", "explain")),
                str(args.get("text", ""))[:20000],
                str(args.get("lang", "")),
                str(args.get("instruction", "")),
            )
            await hub.send(
                ws,
                {
                    "type": "text_action_result",
                    "action": args.get("action"),
                    "text": text,
                    "replaceable": args.get("action") in textactions.REPLACEABLE,
                },
            )
        elif name == "dictate":
            # Dictation anywhere (Ctrl+Alt+D): the HUD already turned speech into text.
            text = dictate.clean(str(args.get("text", ""))[:20000])
            if text:
                await loop.run_in_executor(UI_POOL, dictate.type_into_focused_app, text)
            await hub.send(ws, {"type": "dictated", "text": text})
        elif name == "paste_back":
            await loop.run_in_executor(
                UI_POOL, textactions.paste_back, int(args.get("hwnd") or 0), str(args.get("text", ""))
            )
        elif name == "undo":
            from . import undo

            msg = await loop.run_in_executor(UI_POOL, undo.undo_entry, int(args.get("id") or 0))
            await hub.send(ws, {"type": "notice", "level": "info", "text": msg})
            await hub.send(ws, {"type": "undone", "id": args.get("id")})
        elif name == "refresh":
            await hub.send(ws, _routines_payload())
            await hub.send(ws, _workspaces_payload())
    except Exception as e:
        logger.exception("HUD action %s failed", name)
        why = e.args[0] if isinstance(e, KeyError) and e.args else e  # KeyError's str() wraps it in quotes
        await hub.send(ws, {"type": "notice", "level": "warn", "text": f"{name.replace('_', ' ').capitalize()} failed: {why}"})


# ------------------------------------------------------------------ security


@app.get("/api/security/check")
async def api_security_check(x_jarvis_token: str | None = Header(default=None)):
    """The security self-test (security_check.py), for scripts and the installer's health check."""
    _check_http_token(x_jarvis_token)
    from . import security_check

    lines = await asyncio.to_thread(security_check.run)
    return {"ok": not any(ln["ok"] is False for ln in lines), "checks": lines}


@app.get("/api/calibration")
async def api_calibration(x_jarvis_token: str | None = Header(default=None)):
    """Settings > Clicks: the screen setup Zuvo sees and how well its clicks were measured to land."""
    _check_http_token(x_jarvis_token)
    from . import calibrate, grounding

    st = await asyncio.to_thread(grounding.status)
    return {**st, "mode": calibrate.mode(), "running": calibrate.running(), "last": calibrate.last()}


@app.post("/api/calibration/run")
async def api_calibration_run(x_jarvis_token: str | None = Header(default=None)):
    """Settings > Clicks > "Check click accuracy": run the 3-second click test now, on the GUI thread."""
    _check_http_token(x_jarvis_token)
    from . import calibrate
    from .agent import UI_POOL

    if calibrate.mode() == "off":
        return {"ok": False, "ran": False, "reason": "click calibration is off (JARVIS_CALIBRATE=off in .env)", "mode": "off"}
    out = await asyncio.get_running_loop().run_in_executor(UI_POOL, calibrate.run, True)
    return {**out, "mode": calibrate.mode()}


@app.post("/api/security/lock")
async def api_security_lock(request: Request, x_jarvis_token: str | None = Header(default=None)):
    """Lock or unlock Zuvo from the HUD (Settings > Security). Phones can only lock, over their own port."""
    _check_http_token(x_jarvis_token)
    body = await request.json()
    on = bool(isinstance(body, dict) and body.get("locked"))
    st = policy.set_locked(on, by="HUD")
    await hub.broadcast({"type": "security", "policy": st})
    return st


@app.get("/api/proofs")
async def api_proofs(limit: int = 20, x_jarvis_token: str | None = Header(default=None)):
    """Proof cards: rehearsed work with the independent checker's verdict (proofs.py)."""
    _check_http_token(x_jarvis_token)
    from . import proofs

    return {"items": [proofs.public(p) for p in proofs.recent(max(1, min(limit, 50)))]}


@app.get("/api/proofs/{pid}")
async def api_proof(pid: str, x_jarvis_token: str | None = Header(default=None)):
    _check_http_token(x_jarvis_token)
    from . import proofs

    p = proofs.get(pid)
    if not p:
        raise HTTPException(404, "No such proof.")
    return proofs.public(p, full=True)


@app.post("/api/proofs/{pid}/decide")
async def api_proof_decide(pid: str, request: Request, x_jarvis_token: str | None = Header(default=None)):
    _check_http_token(x_jarvis_token)
    from . import proofs

    body = await request.json()
    approved = isinstance(body, dict) and body.get("approved") is True
    if not proofs.get(pid):
        raise HTTPException(404, "No such proof.")

    class _Api:
        name = "API"

    await _proof_action(_Api(), "proof_decide", {"id": pid, "approved": approved})
    return proofs.public(proofs.get(pid) or {"id": pid})


@app.get("/api/security/audit")
async def api_security_audit(limit: int = 50, x_jarvis_token: str | None = Header(default=None)):
    _check_http_token(x_jarvis_token)
    return {"verify": audit.verify(), "recent": audit.recent(limit), "policy": policy.status()}


# ------------------------------------------------------------------ inbound API
# Lets other tools drive Zuvo: phone shortcuts, Stream Deck, n8n, scripts, cron.
#   curl -X POST http://127.0.0.1:8000/api/command -H "X-Jarvis-Token: ..." \
#        -H "Content-Type: application/json" -d '{"text": "lock my pc", "wait": true}'


@app.post("/api/command")
async def api_command(request: Request, x_jarvis_token: str | None = Header(default=None)):
    _check_http_token(x_jarvis_token)
    assert agent is not None
    if not _api_limiter.allow():
        raise HTTPException(429, "Too many commands - slow down.")
    body = await request.json()
    if not isinstance(body, dict):
        raise HTTPException(400, "Expected a JSON object")
    text = str(body.get("text", "")).strip()[:4000]
    if not text:
        raise HTTPException(400, "Missing 'text'")
    await hub.broadcast({"type": "external", "text": text, "source": str(body.get("source", "API"))[:40]})
    await agent.submit(text, voice=bool(body.get("speak", False)))
    if body.get("wait"):
        try:
            if agent.task:
                await asyncio.wait_for(asyncio.shield(agent.task), timeout=float(body.get("timeout", 120)))
        except TimeoutError:
            return {"accepted": True, "done": False}
        return {"accepted": True, "done": True, "reply": agent.last_reply}
    return {"accepted": True}


# Hand a big task to a team of agents that work at the same time:
#   curl -X POST http://127.0.0.1:8000/api/team -H "X-Jarvis-Token: ..." -H "Content-Type: application/json" \
#        -d '{"goal": "compare Notion, Obsidian and Logseq and draft a recommendation"}'


@app.post("/api/team")
async def api_team(request: Request, x_jarvis_token: str | None = Header(default=None)):
    _check_http_token(x_jarvis_token)
    assert team_manager is not None
    body = await request.json()
    goal = str(body.get("goal", "")).strip()[:6000]
    if not goal:
        raise HTTPException(400, "Missing 'goal'")
    parts = body.get("parts") if isinstance(body.get("parts"), list) else None
    t = await team_manager.start(goal, str(body.get("title", ""))[:60], parts, source=str(body.get("source", "API"))[:40])
    return {"accepted": True, "team": t.public()}


@app.get("/api/teams")
def api_teams(x_jarvis_token: str | None = Header(default=None)):
    _check_http_token(x_jarvis_token)
    return {"teams": team_manager.list() if team_manager else []}


@app.post("/api/teams/{team_id}/cancel")
async def api_team_cancel(team_id: str, x_jarvis_token: str | None = Header(default=None)):
    _check_http_token(x_jarvis_token)
    ok = bool(team_manager and await team_manager.cancel(team_id))
    return {"cancelled": ok}


@app.post("/api/notify")
async def api_notify(request: Request, x_jarvis_token: str | None = Header(default=None)):
    """Make Zuvo announce something (e.g. 'Build finished', 'Someone is at the door')."""
    _check_http_token(x_jarvis_token)
    body = await request.json()
    text = str(body.get("text", "")).strip()[:1000]
    if not text:
        raise HTTPException(400, "Missing 'text'")
    await hub.broadcast({"type": "reminder", "kind": "notify", "text": text, "speak": bool(body.get("speak", True))})
    return {"delivered": len(hub.clients)}


@app.get("/api/integrations")
def api_integrations(x_jarvis_token: str | None = Header(default=None)):
    _check_http_token(x_jarvis_token)
    return {"integrations": integrations.current_status()}


@app.get("/api/intel/status")
def api_intel_status(x_jarvis_token: str | None = Header(default=None)):
    """The monitor's sources (interval, last check, errors, pause) and event counts. No event content."""
    _check_http_token(x_jarvis_token)
    mon = intel_monitor.MONITOR
    return mon.status() if mon else {"running": False, "sources": [], "counts": intel_events.counts()}


@app.get("/api/intel/events")
def api_intel_events(limit: int = 50, source: str = "", min_priority: int = 0,
                     x_jarvis_token: str | None = Header(default=None)):
    """Recent events, newest first. Their text came from outside: it is data for display, never an instruction."""
    _check_http_token(x_jarvis_token)
    return {"events": [e.public() for e in intel_events.recent(limit, source, min_priority)]}


@app.get("/health")
def health():
    return {"status": "ok"}
