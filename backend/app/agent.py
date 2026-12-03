"""
The agent loop: one loop for everything. Small talk, questions and
multi-step computer tasks all go through the same cycle:

    think (LLM with tools) -> act (run tool calls) -> observe (results +
    fresh screenshot) -> think again ... -> final answer

This replaces v2's chat-classifier + planner + one-pixel-click-per-turn
pipeline. Key properties:

- Never blocks the event loop: LLM calls and tools run in worker threads,
  so the WebSocket, heartbeats and Stop stay responsive (v2 froze here).
- Stop works instantly, even mid-LLM-call.
- Risky tool calls pause for your approval in the HUD.
- GUI tools run on one dedicated thread (UI Automation/COM need that).
"""

from __future__ import annotations

import asyncio
import dataclasses
import json
import logging
import os
import time
import uuid
from collections.abc import Awaitable, Callable
from concurrent.futures import ThreadPoolExecutor
from typing import Any

from . import (
    attachments,
    audit,
    capabilities,
    capture,
    compiler,
    config,
    constraints,
    contracts,
    db,
    experience,
    fastpath,
    friendly_errors,
    grounding,
    guard,
    latency,
    memories,
    memory,
    meter,
    msgcheck,
    outbox,
    outreach,
    perf,
    policy,
    policy_engine,
    procedures,
    prompts,
    provenance,
    proofwork,
    replay,
    recipients,
    reply_clean,
    router,
    sandbox,
    screentext,
    screen_lease,
    skills,
    standing_prefs,
    taskstate,
    tools,
    toolsets,
    tracing,
    undo,
    verify,
    worldstate,
)
from .actuator import UserAbort
from .providers import Brain, ProviderBlocked, ProviderError, ToolCall, describe_image, transcribe_image
from .tools import ToolResult

logger = logging.getLogger(__name__)

Emit = Callable[[dict], Awaitable[None]]

MAX_HISTORY_MESSAGES = 60
MAX_TOOL_TEXT_IN_HISTORY = 2500


def _com_init() -> None:
    try:
        import comtypes  # type: ignore

        comtypes.CoInitializeEx(comtypes.COINIT_APARTMENTTHREADED)
    except Exception:
        pass


# One mouse, one keyboard: every GUI action from any agent (main, background
# job or team helper) goes through this single thread, and a whole screen task
# holds screen_lease.LEASE so two agents' clicks never interleave. Non-GUI work
# (model calls, web, files, shell) shares a wider pool so several agents can
# really work at once: each waiting model call holds one of these threads.
UI_POOL = ThreadPoolExecutor(1, thread_name_prefix="jarvis-ui", initializer=_com_init)
IO_POOL = ThreadPoolExecutor(16, thread_name_prefix="jarvis-io")

Hook = Callable[[dict], Awaitable[str | None]]


# Screen actions that look at the screen after themselves; several in one turn are chained (see _loop).
_CHAIN_TOOLS = {"click_element", "click", "type_text", "press_keys", "scroll", "drag", "wait"}
MAX_ATTACHED_PICTURES = 4  # pictures kept in the conversation for follow-ups
_LOOKUP_PREFIXES = ("list_", "get_", "read_", "find_", "recall", "search_", "lead_detail", "ai_agent")
_LOOKUPS = {
    "web_search",
    "weather",
    "news_headlines",
    "system_status",
    "about_me",
    "activity_report",
    "what_was_i_doing",
}


_NOT_EPISODES = {"remember", "recall", "forget", "update_plan", "enable_tools", "remember_about", "recall_about"}
_AUTOMATED = ("this is the user's routine", "background job mode", "trigger details")


def _remember_episode(goal: str, status: str, final: str, tool_names: list[str]) -> None:
    """Keep a finished task (what was asked, how it went) as a long-term memory, so 'do it like last time' works."""
    try:
        real = [n for n in tool_names if n not in _NOT_EPISODES]
        if not real or any(m in goal.lower() for m in _AUTOMATED):
            return
        memories.record_episode(goal, status, final, real)
    except Exception:
        logger.debug("couldn't record the task in memory", exc_info=True)


_STEERED = object()  # _race: a new message from the person arrived first


class Agent:
    def __init__(
        self,
        emit: Emit,
        brain: Brain | None = None,
        *,
        persist: bool = True,
        allow_gui: bool = True,
        prompt_extra: str = "",
    ) -> None:
        self.emit = emit
        self.brain = brain or Brain()
        self.tools = tools.load_all()
        self.specs = [t.spec() for t in self.tools.values()]
        self.history: list[dict[str, Any]] = []
        self.last_reply = ""
        self.last_status = ""
        self.trace = perf.RunTrace(0, "")
        self._used_tools: list = []
        self.run_actions: list[tuple[str, bool]] = []  # (tool, worked) for the request in progress
        self._checks = 0
        self.task: asyncio.Task | None = None
        self.pending: dict[str, asyncio.Future] = {}
        self.persist = persist  # write turns to long-term conversation memory
        self.allow_gui = allow_gui  # background jobs don't get the mouse/keyboard
        self.prompt_extra = prompt_extra
        self.gate: asyncio.Event | None = None  # background jobs: cleared = paused, checked between steps
        self.enabled_groups: set[str] = set()
        self.hooks: dict[str, Hook] = {}  # ToolResult.ui["type"] -> async handler (e.g. start a job)
        self.pending_notes: list[str] = []  # e.g. finished background jobs, injected on the next turn
        self._stop_event: asyncio.Event | None = None
        self._stopped = False
        # Messages the person sent while this task runs (STEERING.md): read before the next step, never a stop.
        self._steer: list[str] = []
        self._steer_event: asyncio.Event | None = None
        self._superseded: set = set()  # old tasks replaced by a new request: their "Stopped" isn't shown
        self._halt = ""  # set when the scope gate stops the task (SCOPE-LOCK.md): the explanation you get
        self._contracts: list = []
        self._goal_text = ""
        self._decisions: list = []
        self._ui_pool = UI_POOL
        self._io_pool = IO_POOL
        self._last_provider = ""
        self._taint = guard.Taint()
        self._ledger = provenance.Ledger()  # Phase 2: where this request's data came from (provenance.py)
        self._outbox = outbox.Outbox()  # what this request typed and sent in other apps (outbox.py)
        self._cap = capabilities.derive("", automated=False)  # replaced per request in _run_request_inner
        # Who this agent is when it waits for or holds the screen (see screen_lease.py). The person's own
        # conversation goes ahead of helpers in the line for the screen.
        self._meter = meter.RunMeter()  # replaced per request (SPEED-ENGINE.md)
        self._policy = router.StepPolicy("")
        self._looks = 0
        self._plan_future = None
        self._plan_done = False
        self.owner = uuid.uuid4().hex[:10]
        self.screen_label = "your request" if persist else "a background job"
        self.screen_priority = persist

    # ------------------------------------------------------------ public API

    @property
    def busy(self) -> bool:
        return self.task is not None and not self.task.done()

    async def submit(
        self,
        text: str,
        voice: bool = False,
        images: list[str] | None = None,
        files: list[str] | None = None,
        allow_paths: bool = False,
        trace_id: str | None = None,
    ) -> None:
        """Handle a new request. A new request while busy interrupts the old one.

        `trace_id` joins an existing trace (the STT step of a spoken request); otherwise the request starts its own,
        or nests in the span that is current where submit() is called (Talk handing over a task)."""
        if self.busy:
            if self.task is not None:
                self._superseded.add(self.task)  # replaced, not stopped by you: no "Stopped" reply from it
            await self.stop(silent=True)
            if self.task:
                try:
                    await asyncio.wait_for(asyncio.shield(self.task), timeout=5)
                except (TimeoutError, Exception):
                    pass
        # Armed here, not inside the task: a Stop that lands before the task's first line runs must still count.
        self._stopped = False
        self._stop_event = asyncio.Event()
        self._steer = []
        self._steer_event = asyncio.Event()
        self._next_trace = tracing.valid_trace_id(trace_id)
        self.task = asyncio.create_task(self._run(text, voice, images, files, allow_paths))

    async def stop(self, silent: bool = False) -> None:
        self._stopped = True
        if self.allow_gui:
            skills.cancel()  # a skill replay on the screen stops at its next step
        if self._stop_event:
            self._stop_event.set()
        for fut in self.pending.values():
            if not fut.done():
                fut.set_result(False)
        if not silent and self.busy:
            await self.emit({"type": "notice", "level": "info", "text": "Stopping."})

    def steer(self, text: str) -> bool:
        """A message from the person while a task runs: the task reads it before its next step and adjusts, instead
        of being stopped and restarted (on the PC every phone message printed "Stopped" and lost the work).
        False when nothing is running that can take it."""
        text = (text or "").strip()
        if not text or not self.busy or self._stopped or not self.persist:
            return False
        self._steer.append(text[:2000])
        if self._steer_event is not None:
            self._steer_event.set()
        return True

    def _take_steer(self) -> list[str]:
        """Move waiting messages into the conversation, widen what the request is about, and return them."""
        got, self._steer = self._steer, []
        if self._steer_event is not None:
            self._steer_event.clear()
        if not got:
            return []
        for text in got:
            self.history.append({"role": "user", "text": (
                f"[New message from the user while you were working: \"{text}\"]\n"
                "This is the user speaking (trusted). Do what it says now: if it corrects you, change course at "
                "once; if it adds something, include it; if it asks for something else entirely, drop the old task "
                "and do the new one. Don't say you were stopped: you weren't. Look at the screen again before "
                "acting if it changed.")})
            if self.persist:
                memory.add_turn("user", text)
        self._goal_text = (self._goal_text + "\nThen the user said: " + " / ".join(got)).strip()
        self.current_goal = self._goal_text
        try:
            self._ledger.note_user(self._goal_text)
            window = capabilities.FOREGROUND() if capabilities._SCOPE.search(self._goal_text) else ""
            self._cap = capabilities.derive(self._goal_text, None, automated=self._automated, window=window)
        except Exception:
            logger.debug("steer: capability refresh failed", exc_info=True)
        try:
            from .tools import screen as _screen

            _screen.STATE["goal"] = self._goal_text
        except Exception:
            pass
        return got

    def resolve_confirm(self, confirm_id: str, approved: bool) -> None:
        fut = self.pending.get(confirm_id)
        if fut and not fut.done():
            fut.set_result(approved)

    def clear_session(self) -> None:
        self.history.clear()
        self.enabled_groups.clear()

    def _observe_step(self, call, result, seconds: float) -> None:
        """Where this step happened (worldstate) and how it went (experience). Never fails the step."""
        _observe_step_impl(self, call, result, seconds)

    def _current_specs(self) -> list:
        from . import chrome

        tools = self.tools
        if standing_prefs.chrome_only():
            # "Use my Chrome only": the separate automation browser isn't even offered (CHROME-ONLY.md).
            tools = {n: t for n, t in tools.items() if not chrome.is_playwright_tool(n, t)}
        from . import platforms

        tools = platforms.usable(tools)  # nothing this computer can't do (Windows-only parts, no screen)
        return toolsets.select(tools, self.enabled_groups, self.allow_gui)

    # ------------------------------------------------------------ run

    async def _run(
        self, text: str, voice: bool, images: list[str] | None = None, files: list[str] | None = None, allow_paths: bool = False
    ) -> None:
        try:
            await self._run_request(text, voice, images, files, allow_paths)
            while self._steer and not self._stopped:
                # A message arrived as the task was finishing (too late to steer it): it is the next request.
                later, self._steer = self._steer, []
                await self._run_request(" / ".join(later), voice)
        finally:
            # Whatever happened (done, Stop, crash, cancelled), the screen is free for the next agent.
            screen_lease.LEASE.release(self.owner)

    async def _run_request(
        self, text: str, voice: bool, images: list[str] | None = None, files: list[str] | None = None, allow_paths: bool = False
    ) -> None:
        """One request = one trace (tracing.py): the root span wraps everything the request does."""
        tid, self._next_trace = getattr(self, "_next_trace", None), None
        automated = any(m in text.lower() for m in _AUTOMATED)
        source = "job" if (automated or not self.persist) else ("voice" if voice else "hud")
        with tracing.span("request", "request", trace_id=tid, source=source, title=text, voice=voice) as root:
            self.trace_id = root.trace_id
            await self._run_request_inner(text, voice, images, files, allow_paths)
            status = self.last_status
            root.set(status=status, steps=len(self.trace.steps), actions=len(self.run_actions))
            if status == "error":
                root.fail("RequestFailed", (self.last_reply or "")[:160])
                root.finish("error")
            elif status in ("stopped", "aborted"):
                root.finish("cancelled")

    async def _run_request_inner(
        self, text: str, voice: bool, images: list[str] | None = None, files: list[str] | None = None, allow_paths: bool = False
    ) -> None:
        self._used_tools: list = []
        self.run_actions = []
        self._checks = 0
        self._lang_retry = False
        self._msg_retry = False
        self.current_goal = text
        recipients.set_goal(text)  # whose names the user's own words give (recipients.py)
        self._xp = experience.RunLog()  # what failed / was declined in this request (experience.py)
        self._false_done = False
        self._rehearsal: sandbox.Rehearsal | None = None  # file changes tried on shadow copies (proof mode)
        self._web_rehearsals: list[dict] = []  # web forms tried in the shadow browser
        self._proof_wanted = proofwork.wants_proof(text)
        self.last_proofs: list[dict] = []
        if getattr(self, "_stop_event", None) is None:  # called without submit() (tests, sub-runs)
            self._stopped = False
            self._stop_event = asyncio.Event()
        self._halt = ""
        self._contracts: list = []  # contracts.Record for every checked action this request (CONTRACTS.md)
        self._goal_text = text
        try:
            from .tools import screen as _screen

            _screen.STATE["goal"] = text  # what you asked for: a destructive button needs your words (screen.py)
            _screen.STATE["clicks"] = []
        except Exception:
            pass
        self._taint = guard.Taint()  # what outside content this request has read (see guard.py)
        self._sent_something = False  # a message went out through an app this request (no blind retries)
        # Not typed or said by the user (a routine, trigger or heads-up): policy.py asks before risky actions.
        self._automated = any(m in text.lower() for m in _AUTOMATED)
        # Phase 2 (INJECTION-DEFENSE.md): what the user said is the only trusted input; the capability is derived
        # from it (and the attachments) in code, before the model sees anything.
        self._ledger = provenance.Ledger()
        self._ledger.note_user(text, voice=voice)
        # "only this Chrome page": the scope is enforced in code (capabilities.screen_scope), anchored to the
        # window you were looking at when you asked.
        window = capabilities.FOREGROUND() if capabilities._SCOPE.search(text or "") else ""
        self._cap = capabilities.derive(text, files, automated=self._automated, window=window)
        self._outbox = outbox.Outbox()
        root_span = tracing.current()
        if root_span is not None:
            root_span.set(capability=self._cap.cap.scope, cap_read_only=self._cap.cap.read_only)
        self._started_at = time.time()
        # Speed engine (SPEED-ENGINE.md): which model answers each step, the live meter, text instead of pictures.
        self._meter = meter.RunMeter(text)
        self._policy = router.StepPolicy(text, pictures=bool([p for p in (images or []) if p]))
        self._looks = 0
        self._plan_future = None
        self._plan_done = False
        # Task state (taskstate.py): the plan with step status, progress, stuck detection and the step budget.
        self._task = taskstate.TaskState(text, base_limit=config.MAX_AGENT_STEPS)
        self._cur_step = 0
        self._actions_log: list[tuple[str, dict, bool, str]] = []
        self._proc: dict | None = None
        # Phase 4 (REPLAY.md): the request and everything that follows go to the replay event log.
        self._decisions = []
        self._declined_now = False
        self.brain = replay.recording(self.brain, lambda: getattr(self, "trace_id", None))
        replay.add(getattr(self, "trace_id", None), "request", {
            "text": text, "files": list(files or []), "window": window, "voice": voice, "automated": self._automated,
            "page_host": self._cap.cap.urls[0] if self._cap.cap.urls else ""})
        self._blocked_retry = False  # one retry per request after a provider's safety filter refuses the page text
        self._repair_history()
        notes = ""
        if self.pending_notes:
            notes = "\n".join(self.pending_notes[-10:]) + "\n\n"
            self.pending_notes.clear()
        pictures = [p for p in (images or []) if p][:MAX_ATTACHED_PICTURES]
        if pictures and not getattr(self.brain.current, "supports_vision", False):
            # This brain can't see. Read the pictures with a vision model and give it the words instead.
            loop = asyncio.get_running_loop()
            reads = [await loop.run_in_executor(self._io_pool, tracing.bind(transcribe_image), p, text) for p in pictures]
            text += "".join(f"\n\n[Attached picture {n}, transcribed:\n{t}]" for n, t in enumerate(reads, 1))
            pictures = []
        attached_note, attached_label, attached_groups = "", "", set()
        if files:
            # Files and folders handed over with this request: what they are, small ones inline, code folders indexed.
            loop = asyncio.get_running_loop()
            items, problems = attachments.resolve(files, allow_paths)
            if items or problems:
                attached_note, attached_groups = await loop.run_in_executor(self._io_pool, attachments.describe, items, problems)
                attached_note = "\n\n" + attached_note
                attached_label = " " + attachments.short_label(items) if items else ""
        self._run_start = len(self.history)  # where this request starts, so a safety block can drop what it read
        self.history.append({"role": "user", "text": notes + text + attached_note})
        for n, picture in enumerate(pictures, 1):
            # Kept apart from screenshots so they are not dropped when a newer screenshot arrives.
            self.history.append(
                {
                    "role": "user",
                    "text": f"[Picture {n} of {len(pictures)} attached by the user. Read it exactly.]",
                    "image_b64": picture,
                    "attached": True,
                }
            )
        known = set(toolsets.available_groups(self.tools, self.allow_gui))
        self.enabled_groups |= toolsets.keyword_groups(text, known) | (attached_groups & known)
        if self.persist:
            memory.add_turn("user", text + attached_label)
        # Rank long-term memories for this request off the event loop (a local embedding call can take a moment);
        # the system prompt then reads the cached block on every step of the run.
        block = await asyncio.get_running_loop().run_in_executor(self._io_pool, memories.prompt_block, text)
        await self._note_recalled("saved memories", block)
        if not self._automated:
            try:  # how a similar task went before (procedures.py): the route that worked and what to avoid
                self._proc = await asyncio.get_running_loop().run_in_executor(self._io_pool, procedures.find, text)
            except Exception:
                logger.debug("procedure lookup failed", exc_info=True)
        run_id = db.start_run(text)
        self._run_id_now = run_id
        skills.trace_begin(run_id, text)  # what this run does becomes 'the last task' you can save as a skill
        await self.emit({"type": "state", "state": "thinking"})

        status = "completed"
        final = ""
        answered_in_history = False
        self.trace = perf.RunTrace(run_id, text)
        self._compiled: dict | None = None
        try:
            routed = None
            if not pictures and not files and not self._automated_compiled_off():
                routed = await self._run_compiled(text, run_id)
            if routed is not None:
                final, answered_in_history = routed, False
                if self._meter.model_calls == 0:
                    self._meter.note("no_llm", max(1, len((self._compiled or {}).get("steps") or [])))
            else:
                final, answered_in_history = await self._loop(run_id, voice, text)
                if (contracts.unproven_sends(self._contracts) and verify._CLAIMS_SENT.search(final or "")
                        and "resend" not in (final or "") and "try again" not in (final or "")):
                    final += ("\n\n(I couldn't confirm it was delivered: the app doesn't show its message box. "
                              "Check the chat before asking me to resend.)")
            if self._stopped:
                status = "stopped"
        except UserAbort:
            status, final = "aborted", "Failsafe triggered. I've let go of the mouse and keyboard."
        except ProviderBlocked as e:
            logger.warning("Safety block: %s", e)
            # Forget everything this request read, so the next request doesn't hit the same wall.
            del self.history[getattr(self, "_run_start", len(self.history)) + 1 :]
            status, final = "error", (
                "My AI's safety filter refused the page I was reading, so I stopped this one. I've cleared that page "
                "from my memory, so your next request will work normally."
            )
        except ProviderError as e:
            logger.warning("Provider error: %s", e)
            # Say what actually went wrong (offline, used-up quota, bad key, retired model) in one plain
            # sentence instead of reading the raw provider errors out loud. The details stay in the log.
            try:
                plain = await asyncio.to_thread(friendly_errors.explain, str(e))
            except Exception:
                plain = f"I can't reach my language model right now. {e}"
            status, final = "error", plain
        except Exception as e:
            logger.exception("Agent run %s crashed", run_id)
            status, final = "error", f"Something went wrong on my side: {type(e).__name__}: {e}"

        if status == "stopped" and asyncio.current_task() in self._superseded:
            # Replaced by your next request (not stopped by you): saying "Stopped" here was the false stop on the PC.
            self._superseded.discard(asyncio.current_task())
            final = ""
        if final:
            if not answered_in_history:
                self.history.append({"role": "assistant", "text": final, "tool_calls": []})
            if self.persist:
                memory.add_turn("assistant", final)
            self.last_reply = final
            latency.mark("reply")
            replay.add(getattr(self, "trace_id", None), "reply", {"text": final, "status": status})
            await self.emit(
                {
                    "type": "reply",
                    "text": final,
                    "speak": voice and constraints.effective("quiet") is None,
                    "status": status,
                    "seconds": round(time.time() - getattr(self, "_started_at", time.time())),
                    "actions": len(self.run_actions),
                    "trace_id": tracing.current_trace_id(),
                }
            )
            tracing.reply_sent(tracing.current_trace_id())
        await self._meter_done()
        self.last_status = status
        self.trace.finish(status)
        perf.record(self.trace)
        logger.info("run %s: %s", run_id, self.trace.summary())
        db.end_run(run_id, status)
        automated = any(m in text.lower() for m in _AUTOMATED)
        steps = skills.trace_end(run_id, status, keep=self.persist and self.allow_gui and not automated)
        if self.persist or getattr(self, "learn", False):
            self._learn(text, steps, status)
        if self.persist and final and self.run_actions:
            asyncio.get_running_loop().run_in_executor(
                self._io_pool, _remember_episode, text, status, final, [n for n, _ in self.run_actions]
            )
        if (self.persist or getattr(self, "learn", False)) and not automated and self._actions_log:
            finished = (status == "completed" and answered_in_history and not getattr(self, "_false_done", False)
                        and not self._task.stuck_reason)
            try:
                rec = await asyncio.get_running_loop().run_in_executor(
                    self._io_pool, procedures.record, text, list(self._actions_log), finished, self._task.step,
                    (self._proc or {}).get("id", ""))
                if self.persist and procedures.skill_offer(rec):
                    procedures.mark_offered(rec["id"])
                    await self.emit({"type": "notice", "level": "info", "text": (
                        "I've done this the same way three times now. Say 'save that as a skill' and next time it "
                        "runs in seconds.")})
            except Exception:
                logger.debug("procedure record failed", exc_info=True)
        self._finish_learning(status)
        self._compact_history()
        await self.emit({"type": "state", "state": "idle"})

    async def _meter_done(self) -> None:
        """The request's final meter, with today's totals (SPEED-ENGINE.md)."""
        m = getattr(self, "_meter", None)
        if m is None:
            return
        try:
            today = await asyncio.get_running_loop().run_in_executor(self._io_pool, meter.record, m)
        except Exception:
            logger.debug("meter record failed", exc_info=True)
            today = {}
        try:
            await self.emit({**m.event("done"), "today": today})
        except Exception:
            logger.debug("meter emit failed", exc_info=True)

    async def _think(self, step: int, system: str, msgs: list[dict], goal: str):
        """One model call for this step on the right tier (router.py); a fast answer that turns out to need careful
        writing is redone by the strong model. Returns the turn, None (stopped) or _STEERED."""
        loop = asyncio.get_running_loop()
        policy = getattr(self, "_policy", None) or router.StepPolicy(goal)
        tier, why = policy.tier(step, self.history)
        choice = router.pick(self.brain, tier)
        t0 = time.perf_counter()
        turn = await self._race(
            loop.run_in_executor(self._io_pool, tracing.bind(router.complete), self.brain, choice, system, msgs, self.specs),
            steer=True,
        )
        if turn is None or turn is _STEERED:
            return turn
        used = (choice or {}).get("tier") or "default"
        self._meter.add(turn, used, time.perf_counter() - t0)
        if used == "fast":
            reason = policy.escalate(turn)
            if reason:
                policy.escalated(step, reason)
                self._meter.note("escalation")
                logger.info("speed engine: step %d redone by the strong model (%s)", step, reason)
                strong = router.pick(self.brain, "strong")
                t1 = time.perf_counter()
                better = await self._race(
                    loop.run_in_executor(self._io_pool, tracing.bind(router.complete), self.brain, strong, system, msgs, self.specs),
                    steer=True,
                )
                if better is None or better is _STEERED:
                    return better
                self._meter.add(better, (strong or {}).get("tier") or "strong", time.perf_counter() - t1)
                turn = better
        await self.emit({**self._meter.event(), "why": why})
        return turn

    def _start_planner(self, goal: str) -> None:
        """Big multi-part request: the fast model writes a plan while step 1 already runs (no waiting)."""
        if self._plan_future is not None or self._plan_done or not router.enabled() or not router.is_big(goal):
            return
        inner = getattr(self.brain, "_inner", self.brain)  # not recorded: replays stay in step with the log
        if not getattr(inner, "providers", None):
            return  # a stand-in brain (tests, replays): no planner
        loop = asyncio.get_running_loop()
        self._plan_future = loop.run_in_executor(self._io_pool, tracing.bind(router.make_plan), inner, goal)

    async def _take_plan(self) -> None:
        fut = self._plan_future
        if fut is None or self._plan_done or not fut.done():
            return
        self._plan_done = True
        try:
            steps = fut.result()
        except Exception:
            steps = []
        if not steps:
            return
        self._meter.calls["plan"] = self._meter.calls.get("plan", 0) + 1
        self.history.append({"role": "user", "text": router.plan_note(steps)})
        task = getattr(self, "_task", None)
        if task is not None and not task.plan:
            task.set_plan(steps, 0)
        await self.emit({"type": "plan", "steps": [s.replace("[together]", "").replace("[careful]", "").strip() for s in steps], "current": 0})

    def _finish_learning(self, status: str) -> None:
        """End of a request: task rules end, run-level learning numbers are saved (off the event loop)."""
        constraints.end_task()
        if self.allow_gui:
            try:
                grounding.hud_home()  # the HUD stepped aside for a click: put it back (grounding.py)
            except Exception:
                logger.debug("HUD home failed", exc_info=True)
        compiled = getattr(self, "_compiled", None) or {}
        route = "fastpath" if compiled.get("builtin") else "compiled" if compiled else (
            "skill" if any(n == "run_skill" for n, _ in self.run_actions) else "llm")
        outcome = {"route": route, "false_done_caught": getattr(self, "_false_done", False), "stopped": status == "stopped"}
        if self.persist or getattr(self, "learn", False):
            try:
                asyncio.get_running_loop().run_in_executor(self._io_pool, experience.finish_run, getattr(self, "_xp", None), outcome)
            except Exception:
                logger.debug("experience finish failed", exc_info=True)

    def _intel_block(self) -> str:
        """Active rules, working context and known pitfalls for the tools on offer (INTELLIGENCE-2.md)."""
        try:
            names = [getattr(s, "name", "") for s in (self.specs or [])]
            block = (constraints.prompt_block() + worldstate.prompt_block()
                     + experience.prompt_block(names, getattr(self, "_xp", None), getattr(self, "current_goal", "")))
            task = getattr(self, "_task", None)
            step = getattr(self, "_cur_step", 0)
            if task is not None:
                block += task.prompt_block(step)
            if step <= 3 and getattr(self, "_proc", None):
                block += procedures.prompt_block(self._proc)
            return block
        except Exception:
            logger.debug("intel block failed", exc_info=True)
            return ""

    async def _loop(self, run_id: int, voice: bool, goal: str) -> tuple[str, bool]:
        loop = asyncio.get_running_loop()
        step = 0
        while step < self._step_limit():  # re-read each time: approving a batch of posts raises it mid-run
            step += 1
            if self._stopped:
                return f"Stopped, {config.address()}.", False
            if self._halt:
                return self._halt, False
            if self.gate is not None and not self.gate.is_set():  # a paused background job waits here
                await self._race(self.gate.wait())
                if self._stopped:
                    return f"Stopped, {config.address()}.", False

            if self._take_steer():
                goal = self._goal_text
                await self.emit({"type": "notice", "level": "info", "text": "Got your message. Adjusting what I'm doing."})
            self.specs = self._current_specs()  # integrations and enabled groups change at runtime
            self._cur_step = step
            if step == 1:
                self._start_planner(goal)
            else:
                await self._take_plan()
            system = prompts.system_prompt(voice, goal) + self.prompt_extra + self._intel_block()
            msgs = self._prepared_history()
            t_model = time.perf_counter()
            with tracing.span(
                f"think (step {step})", "model", step=step, prompt_chars=len(system), messages=len(msgs), tools=len(self.specs)
            ) as msp:
                try:
                    turn = await self._think(step, system, msgs, goal)
                    if turn is _STEERED:
                        msp.finish("cancelled")
                        step -= 1  # a new message came in while thinking: think again with it, same step
                        continue
                except ProviderBlocked as e:
                    msp.fail("ProviderBlocked", e)
                    if self._blocked_retry:
                        raise
                    # Usually a web page's text (or its screenshot) tripped the filter. Hide what this request read
                    # from outside and try once more; the flow tools (next_comment etc.) still say what to do next.
                    self._blocked_retry = True
                    hidden = self._hide_outside_content()
                    logger.warning("run %s: provider refused the content (%s); hid %d items, retrying", run_id, e, hidden)
                    await self.emit(
                        {"type": "notice", "level": "info", "text": "My AI refused some page text, so I hid it and kept going."}
                    )
                    continue
                if turn is None:
                    msp.finish("cancelled")
                else:
                    msp.set(provider=turn.provider, model=turn.model, tool_calls=len(turn.tool_calls))
            model_s = time.perf_counter() - t_model
            rec = self.trace.step(step)
            rec.model_s, rec.prompt_chars, rec.messages = model_s, len(system), len(msgs)
            if turn is None:
                return f"Stopped, {config.address()}.", False

            if turn is not None:
                rec.model = turn.model or turn.provider
                logger.info(
                    "run %s step %d: model %.1fs (%s), prompt %d chars + %d messages + %d tools",
                    run_id,
                    step,
                    model_s,
                    turn.model or turn.provider,
                    len(system),
                    len(msgs),
                    len(self.specs),
                )
            if turn.provider != self._last_provider:
                self._last_provider = turn.provider
                await self.emit({"type": "brain", "provider": turn.provider, "status": self.brain.status()})

            self.history.append(
                {
                    "role": "assistant",
                    "text": turn.text,
                    "tool_calls": turn.tool_calls,
                    "raw": turn.raw,
                    "provider": turn.provider,
                    "model": turn.model,
                }
            )

            if not turn.tool_calls:
                draft = reply_clean.clean(turn.text or "") or "Done."
                if reply_clean.wrong_language(draft) and not getattr(self, "_lang_retry", False):
                    # Seen on the PC: a reply in Chinese. Ask once for the same reply in the user's language.
                    self._lang_retry = True
                    lang = "English" if standing_prefs.english_only() or config.LANGUAGE == "en" else "English or Urdu"
                    self.history.append({"role": "user", "text": (
                        f"[Your last reply was not in {lang}. Write the same reply again, only in {lang}, with no "
                        "notes about your thinking.]")})
                    continue
                issues = msgcheck.review(draft) if not self._msg_retry else ""
                if issues:
                    # Message drafts are checked in code: filler, a "let's connect" ending instead of a question,
                    # the same opening twice. Ask once for a rewrite; the second try is shown as it is.
                    self._msg_retry = True
                    logger.info("run %s: message drafts rewritten (%s)", run_id, issues)
                    self.history.append({"role": "user", "text": msgcheck.rewrite_note(issues)})
                    continue
                bad = contracts.summary(self._contracts)
                if not bad and contracts.on() and not contracts.admits_failure(draft):
                    # A step that changes things failed (or you declined it) and the draft doesn't say so.
                    bad = "; ".join(contracts.failed_steps(goal, self.history))
                if bad:
                    # Phase 3: a failed postcondition is never reported as done, whatever the draft says. A draft
                    # that claims success is replaced, not contradicted ("Done." + "(Not done...)" read as junk).
                    self._false_done = True
                    if contracts.claims_done(draft):
                        return self._not_done_reply(bad), False
                    return f"{draft}\n\n(Not done, checked in code: {bad}.)", False
                if self._rehearsal is not None or self._web_rehearsals:
                    outcome = await self._prove(goal, draft, run_id)
                    if outcome is None:
                        return f"Stopped, {config.address()}.", False
                    if outcome.get("retry"):
                        continue
                    return outcome["reply"], True
                if config.VERIFY != "off" and self._checks < 2 and verify.worth_checking(self._used_tools, draft):
                    self._checks += 1
                    t_check = time.perf_counter()
                    verdict = await self._self_check(goal, draft, run_id, step)
                    self.trace.check_s += time.perf_counter() - t_check
                    if verdict is None:
                        return f"Stopped, {config.address()}.", False
                    if verdict["verdict"] == "not_done" and getattr(self, "_sent_something", False):
                        # A message already went out: trying again could send it twice. Say so instead.
                        verdict = {**verdict, "verdict": "unsure"}
                        return (
                            f"{draft}\n\n(Self-check: I'm not sure this fully worked ({verdict['reason']}). A message was "
                            "already sent, so I didn't try again: check the chat before asking me to resend.)"
                        ), True
                    if verdict["verdict"] == "not_done":
                        if self._checks == 1:
                            self.history.append(
                                {
                                    "role": "user",
                                    "text": (
                                        f"[Self-check: this doesn't look finished. {verdict['reason']} "
                                        f"Suggested fix: {verdict['fix'] or 'try a different approach'}. Fix it, then reply "
                                        "again. If it truly can't be done, say so plainly.]"
                                    ),
                                }
                            )
                            self._used_tools = []  # the next round's actions get checked on their own
                            continue
                        return f"{draft}\n\n(Self-check: I'm not confident this worked. {verdict['reason']})", True
                return draft, True

            remark = reply_clean.clean_narration(turn.text or "")
            if remark:
                await self.emit({"type": "narration", "text": remark})

            last_image: tuple[str, str] | None = None
            last_image_text = ""
            step_ok: list[bool] = []
            t_tools = time.perf_counter()
            # Several independent look-ups in one turn run at the same time; anything that changes something, needs
            # approval, or uses the mouse and keyboard still runs one at a time, in the order it was asked for.
            ready: dict[str, ToolResult] = {}
            if self._can_run_together(turn.tool_calls):
                self._meter.note("parallel")
                done = await asyncio.gather(*(self._execute(c, run_id, step) for c in turn.tool_calls))
                ready = {c.id: r for c, r in zip(turn.tool_calls, done, strict=True)}
            # Chained screen actions (click the box, type, press Enter) run back to back against the screenshot the
            # model planned with. Only the last one looks at the screen, and the chain stops at the first failure.
            gui_left = [self._is_gui(c) for c in turn.tool_calls]
            unseen = False  # a deferred action ran and nothing has looked at the screen since
            chain_broken = ""
            look_text = ""
            for idx, call in enumerate(turn.tool_calls):
                defer = gui_left[idx] and any(gui_left[idx + 1 :])
                if self._halt and call.id not in ready:
                    result = ToolResult("Not done: this task was stopped (it went outside what the user allowed).", ok=False)
                    self.run_actions.append((call.name, False))
                elif self._steer and call.id not in ready:
                    result = ToolResult(
                        "Not done: the user sent a new message before this step, so it was skipped. Read the message "
                        "and decide again.", ok=False)
                elif chain_broken and gui_left[idx]:
                    result = ToolResult(
                        f"Not done: the earlier action {chain_broken} failed, so the rest of this chain was skipped. "
                        "Look at the new screenshot and continue from there.",
                        ok=False,
                    )
                    self.run_actions.append((call.name, False))
                else:
                    result = ready.get(call.id) or await self._execute(call, run_id, step, defer=defer)
                content = guard.scrub(result.text if result.ok else f"ERROR: {result.text}")
                called = self.tools.get(call.name)
                hit = await self._observe(call, called, content)
                if guard.is_untrusted(called):
                    self._taint.note(call.name, content, hit=hit)
                    content = guard.fence(call.name, content)
                self.history.append(
                    {"role": "tool", "tool_call_id": call.id, "name": call.name, "content": content[:8000]}
                )
                if gui_left[idx] and not chain_broken:
                    if result.image_b64:
                        unseen = False
                    elif defer:
                        unseen = True
                    if not result.ok:
                        chain_broken = call.name
                if result.image_b64:
                    last_image = (call.name, result.image_b64)
                    last_image_text = result.text or ""
                step_ok.append(bool(result.ok))
                self._track(step, call, result)
                if self._stopped:
                    break
            if unseen and not self._stopped and self.allow_gui:
                look = await self._race(loop.run_in_executor(self._ui_pool, _look))
                if look is not None and look.image_b64:
                    last_image, look_text = ("your actions", look.image_b64), look.text

            if turn.tool_calls:
                rec.tools_s, rec.tools = time.perf_counter() - t_tools, [c.name for c in turn.tool_calls]
                logger.info(
                    "run %s step %d: tools %.1fs [%s]",
                    run_id,
                    step,
                    time.perf_counter() - t_tools,
                    ", ".join(c.name for c in turn.tool_calls),
                )
            if turn.tool_calls:
                self._policy.after_tools(self._meter.last_tier, step_ok)
            if last_image and not self._stopped:
                name, img = last_image
                await self.emit({"type": "screenshot", "b64": img})
                vision = bool(getattr(self.brain.current, "supports_vision", False))
                send_image, why = screentext.wants_image(
                    goal, name, look_text or last_image_text, failed=bool(step_ok) and not all(step_ok),
                    looks=self._looks, vision=vision)
                self._looks += 1
                if not send_image:
                    # The numbered control list (in the result above) says what's on screen: no picture this time.
                    self._meter.note("image_skipped")
                    self.history.append(
                        {
                            "role": "user",
                            "text": f"[Screen after {name}: read as text, no picture this time ({why}). The numbered "
                            "controls listed above are current; use their ids. Call screenshot if you need to see it.]"
                            + (f"\n{look_text}" if look_text else ""),
                        }
                    )
                elif vision:
                    self.history.append(
                        {
                            "role": "user",
                            "text": f"[Screenshot after {name}]" + (f"\n{look_text}" if look_text else ""),
                            "image_b64": img,
                        }
                    )
                else:
                    desc = await self._race(loop.run_in_executor(self._io_pool, tracing.bind(describe_image), img, goal))
                    if desc:
                        self._taint.note("the screen", desc)
                        self._ledger.observe("the screen", "tool_output", provenance.LOW, desc, provenance.scan(desc))
                        desc = guard.fence("the screen", guard.scrub(desc))
                    self.history.append(
                        {
                            "role": "user",
                            "text": f"[Screen description after {name}]\n{desc or '(cancelled)'}"
                            + (f"\n{look_text}" if look_text else ""),
                        }
                    )

            task = getattr(self, "_task", None)
            stuck = task.stuck(step) if task is not None and turn.tool_calls and not self._stopped else ""
            if stuck:
                if task.give_up():
                    logger.info("run %s: stuck again after %d replans (%s); stopping", run_id, task.replans, stuck)
                    return task.summary(f"I stopped because I was stuck ({stuck}), rather than keep repeating it."), False
                logger.info("run %s: stuck (%s); replanning", run_id, stuck)
                self.history.append({"role": "user", "text": task.replan_note(stuck)})
                await self.emit({"type": "notice", "level": "info", "text": "That wasn't working, so I'm trying a different way."})

        if taskstate.enabled() and getattr(self, "_task", None) is not None:
            return self._task.summary(f"I've used {self._step_limit()} steps without finishing, so I've paused here."), False
        return (
            f"I've taken {self._step_limit()} steps without finishing, so I've paused here. "
            "Tell me how you'd like to proceed."
        ), False

    def _track(self, step: int, call: ToolCall, result: ToolResult) -> None:
        """Task state and the route for procedural memory (taskstate.py, procedures.py). Never breaks a run."""
        try:
            klass = "" if result.ok else experience.classify(call.name, result.text or "")
            task = getattr(self, "_task", None)
            if task is not None:
                task.observe(step, call.name, call.args or {}, bool(result.ok), result.text or "", klass)
                if call.name == "update_plan" and task.plan:
                    from . import continuity

                    continuity.plan(getattr(self, "_run_id_now", None), task.snapshot())
            log = getattr(self, "_actions_log", None)
            if log is not None and len(log) < 300:
                log.append((call.name, dict(call.args or {}), bool(result.ok), klass))
        except Exception:
            logger.debug("task tracking failed", exc_info=True)

    def _step_limit(self) -> int:
        """The usual cap, more while the run keeps making progress (taskstate.py), or while a batch of approved
        posts is being worked through."""
        task = getattr(self, "_task", None)
        base = task.limit() if task is not None else config.MAX_AGENT_STEPS
        try:
            return max(base, outreach.step_allowance())
        except Exception:
            return base

    def _can_run_together(self, calls: list[ToolCall]) -> bool:
        """True when a turn's calls are all plain look-ups that can safely overlap."""
        if len(calls) < 2:
            return False
        targets: set[str] = set()
        for call in calls:
            tool = self.tools.get(call.name)
            if tool is not None and getattr(tool, "parallel_safe", False) and not tool.ui_thread:
                # Native file builders (Excel, Word, PDF) write their own new file: several run at once, as long as
                # each writes a different file, nothing needs approval, and nothing is being rehearsed.
                out = str(call.args.get("path") or call.args.get("output") or call.args.get("save_to") or "").lower()
                if (not out or out in targets or tool.confirmation_reason(call.args)
                        or getattr(self, "_rehearsal", None) is not None or self._should_rehearse(tool, call.args, None)):
                    return False
                targets.add(out)
                continue
            if tool is None or call.name == "enable_tools" or tool.mutates or tool.ui_thread:
                return False
            # A connection's read actions (mutates=False: Gmail search, Page comments, X mentions...) only fetch.
            api_read = (tool.source or "").startswith("connector:")
            if not api_read and not call.name.startswith(_LOOKUP_PREFIXES) and call.name not in _LOOKUPS:
                return False  # only tools known to just look things up overlap; the rest keep their order
            if tool.confirmation_reason(call.args):
                return False
        return True

    def _is_gui(self, call: ToolCall) -> bool:
        return call.name in _CHAIN_TOOLS and call.name in self.tools

    async def _execute(self, call: ToolCall, run_id: int, step: int, defer: bool = False) -> ToolResult:
        """One tool call, as one span of the request's trace (kind "sandbox" when it was rehearsed)."""
        if call.name == "enable_tools":
            return await self._enable_tools(call)
        tool = self.tools.get(call.name)
        attrs = {f"arg_{k}": v for k, v in tracing.redact_args(call.args).items()}
        with tracing.span(call.name, "tool", step=step, category=tool.category if tool else "unknown", **attrs) as sp:
            t_tool = time.perf_counter()
            result = await self._execute_inner(call, run_id, step, defer, sp)
            sp.set(ok=result.ok, result_chars=len(result.text or ""))
            self._observe_step(call, result, time.perf_counter() - t_tool)
            if not result.ok:
                result = _with_recovery(call, result)
            if not result.ok:
                cls = "Blocked" if getattr(sp, "attrs", {}).get("policy") == "deny" else _failure_class(result.text)
                sp.fail(cls, result.text)
                sp.finish("cancelled" if cls in ("Declined", "Cancelled", "Blocked") else "error")
            return result

    async def _execute_inner(self, call: ToolCall, run_id: int, step: int, defer: bool, sp) -> ToolResult:
        tool = self.tools.get(call.name)
        await self.emit(
            {
                "type": "tool_call",
                "id": call.id,
                "name": call.name,
                "args": _safe_args(call.args),
                "category": tool.category if tool else "unknown",
            }
        )
        result: ToolResult | None = None
        undo_id: int | None = None
        rehearse = False
        blocked: str | None = None
        if tool is None:
            result = ToolResult(f"Unknown tool '{call.name}'.", ok=False)
        elif tool.ui_thread and not self.allow_gui:
            result = ToolResult("Background jobs can't use the mouse/keyboard. Use direct tools instead.", ok=False)
        elif _platform_off(tool):
            result = ToolResult(_platform_off(tool) + " Use another way that works here.", ok=False)
        elif dup := _job_ledger(self, "check", tool, call.args):
            # Exactly once (jobstore.py): this background job already did this irreversible action before a restart.
            result = ToolResult(dup, ok=True)
        else:
            # The deterministic policy engine (policy_engine.py) decides allow / approve / deny. It runs the guard
            # (outside content read, secret stores) and the tool policy (lockdown, your rules, outward actions,
            # requests that didn't come from you) and adds the request's capability and where each argument came
            # from. It can only add an approval or a refusal, never drop one.
            seen_window = capabilities.FOREGROUND() if replay.on() and tool.ui_thread else ""
            decision = self._decide(tool, call)
            sp.set(**decision.attrs())
            if decision.extend is not None:
                # Outside the task's token (SCOPE-LOCK.md): only your Allow on this card widens it. The widened
                # token then goes through the whole policy again (a send still gets its own card).
                with tracing.span("waiting for approval", "approval", tool=call.name, scope_extend=True) as ap:
                    approved = await self._confirm(call, decision.reason, kind="scope")
                    ap.set(approved=approved)
                audit.record("approved" if approved else "declined", call.name, call.args, approved,
                             f"[{decision.rule}] {decision.reason}", self._audit_source())
                if approved:
                    try:
                        self._cap = capabilities.extend(self._cap, decision.extend)
                        sp.set(scope_extended=capabilities.describe(_json_grant(decision.extend)))
                        decision = self._decide(tool, call)
                        sp.set(**decision.attrs())
                    except ValueError as e:
                        decision = policy_engine.Decision(policy_engine.DENY, "scope.extend_invalid", stop=True,
                                                          refusal=f"Not done, and I stopped this task: the approval couldn't be applied ({e}).")
                else:
                    decision = policy_engine.Decision(policy_engine.DENY, "scope.declined", stop=True, refusal=(
                        "You didn't allow going outside this task's scope, so I stopped the task. "
                        "Don't retry it; ask the user what they'd prefer."))
                if decision.extend is not None:  # still outside after one widening: stop rather than ask again
                    decision = policy_engine.Decision(policy_engine.DENY, "capability.scope", stop=True, refusal=(
                        "Not done, and I stopped this task: it still needs more than you allowed."))
            if decision.stop:
                self._halt = decision.refusal or "I stopped this task: it went outside what you allowed."
            dec = {"name": call.name, "action": decision.action, "rule": decision.rule}
            self._decisions.append(dec)
            replay.add(getattr(self, "trace_id", None), "decision", {**dec, "stop": decision.stop, "window": seen_window})
            reason, blocked = decision.reason, decision.refusal
            if not blocked and getattr(self, "_cap", None) is not None:
                capabilities.spend(self._cap)
            rehearse = not blocked and self._should_rehearse(tool, call.args, reason)
            if rehearse:
                sp.set_kind("sandbox")
                sp.set(rehearsed=True)
                reason = None  # tried on shadow copies: the proof card is where you approve it
                if self._rehearsal is None:
                    self._rehearsal = sandbox.Rehearsal.start()
            if blocked:
                result = ToolResult(blocked, ok=False)
                audit.record("blocked", call.name, call.args, False, f"[{decision.rule}] {blocked}", self._audit_source())
            elif reason:
                t_wait = time.perf_counter()
                with tracing.span("waiting for approval", "approval", tool=call.name) as ap:
                    approved = await self._confirm(call, reason)
                    ap.set(approved=approved)
                sp.set(wait_ms=round((time.perf_counter() - t_wait) * 1000, 1), approval="yes" if approved else "no")
                audit.record("approved" if approved else "declined", call.name, call.args, approved, f"[{decision.rule}] {reason}", self._audit_source())
                if not approved:
                    self._declined_now = True
                    result = ToolResult("The user declined this action. Don't retry it; ask what they'd prefer.", ok=False)
            if result is None:
                if self._stopped or (tool.ui_thread and not await self._take_screen()):
                    result = ToolResult("Cancelled by the user.", ok=False)
                else:
                    pool = self._ui_pool if tool.ui_thread else self._io_pool
                    if tool.ui_thread:
                        await self.emit({"type": "state", "state": "executing"})
                    loop = asyncio.get_running_loop()
                    bind = self._rehearsal if (rehearse or (self._rehearsal is not None and tool.name in sandbox.READS)) else None
                    if self._rehearsal is not None and not rehearse and tool.mutates and bind is None:
                        self._rehearsal.live.append(f"{call.name} {_label_args(call.args)}")
                    outcome = await self._race(
                        loop.run_in_executor(
                            pool, tracing.bind(_run_tool), tool, call.args, run_id, defer and tool.ui_thread, bind, rehearse,
                            None if bind is not None else {"goal": self._goal_text, "outbox": getattr(self, "_outbox", None),
                                                           "sink": self._contracts},
                        )
                    )
                    if outcome is None:
                        result = ToolResult("Cancelled by the user.", ok=False)
                    else:
                        result, undo_id = outcome
                        self._contract_limit()
                        if result.ok and not rehearse:
                            _job_ledger(self, "done", tool, call.args)
                    if bind is not None:
                        result.text = bind.unshadow_text(result.text)
                        if rehearse:
                            bind.tools.append(f"{call.name} {_label_args(call.args)}")
                            if result.ok:
                                result.text += (
                                    " (Rehearsed on a shadow copy: the real files change only after the user approves "
                                    "the proof card. Say what you prepared; don't say it's done.)"
                                )
                    if not rehearse:
                        self._used_tools.append(tool)
                        if tool.name in ("type_text", "press_keys", "click_element") and getattr(self, "_outbox", None) is not None:
                            self._note_sent(call, result, decision)
                        if result.ok and tool.name in provenance.PERSIST_WRITES and self._ledger.sources:
                            # Saved for later while tainted: reading it back later taints that request too.
                            await loop.run_in_executor(
                                self._io_pool, provenance.remember_saved, tool.name, call.args, self._ledger
                            )

        self.run_actions.append((call.name, result.ok))
        replay.add(getattr(self, "trace_id", None), "tool",
                   {"id": call.id, "name": call.name, "args": call.args, "ok": result.ok, "text": result.text})
        await self.emit(
            {
                "type": "tool_result",
                "id": call.id,
                "name": call.name,
                "ok": result.ok,
                "summary": result.text[:400],
                "undo_id": undo_id,
            }
        )
        if result.ui and result.ui.get("type") == "proof_web":
            if result.ok and result.ui.get("evidence"):
                self._web_rehearsals.append(result.ui["evidence"])
            result.ui = None
        if result.ui:
            kind = result.ui.get("type")
            if kind in self.hooks:
                extra = await self.hooks[kind](result.ui)
                if extra:
                    result = ToolResult(f"{result.text}\n{extra}", ok=result.ok, image_b64=result.image_b64)
            elif kind == "reminders_changed":
                await self.emit({"type": "reminders", "items": memory.pending_reminders()})
            else:
                await self.emit(result.ui)
        if tool is not None and not blocked and not blocked_or_read_only(tool, result):
            audit.record("rehearsed" if rehearse else "action", call.name, call.args, result.ok, result.text[:200], self._audit_source())
        try:
            db.log_action(run_id, step, "", call.name, json.dumps(call.args, default=str), result.text)
        except Exception:
            logger.debug("log_action failed", exc_info=True)
        return result

    def _not_done_reply(self, bad: str) -> str:
        """Replaces a draft that says "done" when a step failed. When Zuvo itself refused or you declined the step,
        say that plainly instead of "check the screen" (adversarial_bench: a blocked injected command read like a
        crash)."""
        denied = [d["name"] for d in getattr(self, "_decisions", []) if d.get("action") == policy_engine.DENY]
        declined = getattr(self, "_declined_now", False)
        if denied:
            names = ", ".join(sorted({n.replace("_", " ") for n in denied}))
            return (f"Not done: I refused to {names}, because that request didn't come from you (it came from "
                    "something I read, or it went outside what you asked). Ask me directly if you want it.")
        if declined:
            return "Not done: you said no to that step, so I left it as it was."
        return f"I couldn't confirm that worked: {bad}. Please check the screen."

    def _note_sent(self, call: ToolCall, result: ToolResult, decision) -> None:
        """Remember what was typed and sent, so the same message is never typed or sent twice unasked."""
        try:
            window = capabilities.FOREGROUND()
            el = policy_engine._element_name(call.args) if call.name == "click_element" else ""
            text = outbox.send_text(call.name, call.args, self._outbox, window, el)
            failed = "[send-check: still-in-box]" in (result.text or "")
            self._outbox.record(call.name, call.args, result.ok, window, "" if failed or text is None else (text or "(box)"))
            if text is not None and result.ok and not failed:
                self._sent_something = True
                if text and outbox.is_messaging(window):
                    recipients.mark_after_send(text)  # never the same outreach to this person again
        except Exception:
            logger.debug("outbox record failed", exc_info=True)

    async def _observe(self, call: ToolCall, tool, content: str) -> str | None:
        """Record where a tool result came from (provenance.py), off the event loop (scanning a big page takes
        ~0.1 s). Returns the injection-like phrase found in it ('' none), or None when it wasn't scanned.
        Never breaks the request."""
        hit: str | None = None
        try:
            kind, trust = provenance.kind_for_tool(tool or call.name, call.args)
            if trust != provenance.TRUSTED or guard.is_untrusted(tool):
                label = _source_label(call)

                def work() -> str:
                    found = provenance.scan(content)
                    if trust != provenance.TRUSTED:
                        self._ledger.observe(label, kind, trust, content, found)
                    return found

                hit = await asyncio.get_running_loop().run_in_executor(self._io_pool, work)
                if hit and not guard.is_untrusted(tool):
                    self._taint.note(call.name, content, hit=hit)  # e.g. a file name that gives orders
            if call.name in provenance.RECALL_TOOLS:
                await self._note_recalled(_source_label(call), content)
        except Exception:
            logger.debug("provenance observe failed", exc_info=True)
        return hit

    async def _note_recalled(self, label: str, content: str) -> None:
        """Text a tainted request saved earlier is as untrusted now as it was then."""
        if not content:
            return
        try:
            hit = await asyncio.get_running_loop().run_in_executor(self._io_pool, provenance.recall_taint, content)
        except Exception:
            logger.debug("provenance recall check failed", exc_info=True)
            return
        if hit:
            where = f"{label} (saved earlier from {hit['source']})"
            self._ledger.observe(where, hit["kind"], provenance.UNTRUSTED, content, provenance.scan(content))
            self._taint.note(where, content)

    def _automated_compiled_off(self) -> bool:
        return not (self.persist or getattr(self, "learn", False))

    async def _run_compiled(self, text: str, run_id: int) -> str | None:
        """A compiled script for this kind of request (compiler.py): run its steps with no model call.

        Each step goes through _execute, so approvals, the tool policy, rehearsal, the undo journal and the action log
        all apply as usual. A script on trial is always rehearsed and independently checked. Returns the reply, or None
        to let the model handle the request (no script, or a step failed: the model then sees what happened).
        """
        loop = asyncio.get_running_loop()
        plan = await loop.run_in_executor(self._io_pool, fastpath.route, text)
        if plan is None:
            from .sales import playbooks  # "run daily orders": a saved sales playbook, no model call (OFFICE-SALES.md)

            plan = await loop.run_in_executor(self._io_pool, playbooks.route, text)
        if plan is None:
            plan = await loop.run_in_executor(self._io_pool, compiler.route, text)
        if plan is None:
            return None
        self._compiled = plan
        with tracing.span(f"compiled shortcut: {plan.get('name', '')}", "plan", status=plan.get("status", "")):
            return await self._run_compiled_plan(plan, text, run_id)

    async def _run_compiled_plan(self, plan: dict, text: str, run_id: int) -> str | None:
        loop = asyncio.get_running_loop()
        builtin = bool(plan.get("builtin"))
        if plan["status"] == "trial":
            self._proof_wanted = True  # a new script proves itself in the sandbox before it's trusted
        t0 = time.perf_counter()
        if not builtin:
            await self.emit({"type": "notice", "level": "info", "text": f"Using the compiled shortcut '{plan['name']}' (no AI needed)."})
        done: list[str] = []
        for i, st in enumerate(plan["steps"]):
            if self._stopped:
                return f"Stopped, {config.address()}."
            call = ToolCall(f"cs{run_id}_{i}", st["tool"], st["args"])
            result = await self._execute(call, run_id, i + 1)
            done.append(f"{st['tool']}: {'ok' if result.ok else 'FAILED'}: {result.text[:300]}")
            if not result.ok:
                seconds = time.perf_counter() - t0
                if not builtin:
                    await loop.run_in_executor(
                        self._io_pool, compiler.record_result, plan["id"], False, seconds, result.text[:200], ""
                    )
                elif _is_refusal(result.text):
                    # An active rule or the permission engine said no: that's the answer, not something to work around.
                    return result.text
                self._compiled = None
                # Hand over to the model with what the script already did, so it can finish or put things right.
                self.history.append(
                    {
                        "role": "user",
                        "text": "[A compiled shortcut started this and stopped at a failed step. What it did:\n"
                        + "\n".join(done)
                        + "\nFinish the request from here.]",
                    }
                )
                final, _ = await self._loop(run_id, False, text)
                return final
        seconds = time.perf_counter() - t0
        if builtin:
            bad = contracts.summary(self._contracts)
            if bad:
                self._false_done = True
                return f"I couldn't confirm that worked: {bad}. Please check the screen."
            last = done[-1].split(": ", 2)[-1] if done else "Done."
            return last if last.strip() else "Done."
        draft = f"Done with the compiled shortcut '{plan['name']}' in {seconds:.1f}s, no AI calls."
        verdict = ""
        if self._rehearsal is not None or self._web_rehearsals:
            outcome = await self._prove(text, f"Prepared with the compiled shortcut '{plan['name']}' in {seconds:.1f}s.", run_id)
            if outcome is None:
                return f"Stopped, {config.address()}."
            if outcome.get("retry"):  # failed the independent check: don't trust the script, let the model do it
                await loop.run_in_executor(self._io_pool, compiler.record_result, plan["id"], False, seconds, "failed the independent check", "fail")
                self._compiled = None
                self._rehearsal = None
                final, _ = await self._loop(run_id, False, text)
                return final
            draft = outcome["reply"]
            verdict = (self.last_proofs[0].get("verdict", "") if self.last_proofs else "")
        await loop.run_in_executor(self._io_pool, compiler.record_result, plan["id"], True, seconds, "", verdict)
        return draft

    def _learn(self, text: str, steps: list[dict], status: str) -> None:
        """Log the run for the compiler (off the event loop)."""
        try:
            model_calls = sum(1 for s in self.trace.steps if s.model_s > 0)
            seconds = time.time() - getattr(self, "_started_at", time.time())
            ok = status == "completed" and all(worked for _, worked in self.run_actions)
            compiled = getattr(self, "_compiled", None)
            route = "compiled" if compiled else "llm"
            asyncio.get_running_loop().run_in_executor(
                self._io_pool,
                compiler.observe,
                text,
                steps,
                seconds,
                model_calls,
                ok,
                route,
                compiled["id"] if compiled else None,
            )
        except Exception:
            logger.debug("compiler observe failed", exc_info=True)

    def _should_rehearse(self, tool, args: dict, reason) -> bool:
        if tool is None or not sandbox.rehearsable(tool, args):
            return False
        from . import autonomy

        if isinstance(reason, autonomy.HardConfirm):
            return False  # those always ask, live, as before
        if self._rehearsal is not None:
            return True  # once a request is rehearsing, all of its file changes are
        if self._proof_wanted:
            return True  # you asked for a rehearsal, or a new compiled script is on trial
        mode = proofwork.mode()
        if mode == "off":
            return False
        if mode == "always" or getattr(self, "_automated", False):
            return True
        return bool(reason) or tool.name in proofwork.AUTO_TOOLS

    async def _prove(self, goal: str, draft: str, run_id: int) -> dict | None:
        """The request is finished in the sandbox: get the independent check, then make the proof card.

        Returns {"reply": text}, {"retry": True} after a failed check (one more go in the sandbox), or None on Stop.
        """
        loop = asyncio.get_running_loop()
        cid = f"proof_{run_id}_{self._checks}"
        await self.emit({"type": "tool_call", "id": cid, "name": "independent_check", "args": {}, "category": "agent"})
        t0 = time.perf_counter()
        with tracing.span("independent check", "verify", attempt=self._checks) as vsp:
            made = await self._race(
                loop.run_in_executor(
                    self._io_pool,
                    tracing.bind(proofwork.prove),
                goal,
                self._rehearsal,
                list(self._web_rehearsals),
                self._audit_source(),
                run_id,
                self._checks,
                    getattr(self.brain, "last_provider", ""),
                    time.time() - getattr(self, "_started_at", time.time()),
                )
            )
            if made is None:
                vsp.finish("cancelled")
            else:
                vsp.set(ok=made.get("ok"), proofs=len(made.get("proofs", [])), retry=bool(made.get("retry")))
                if not made.get("ok"):
                    vsp.fail("CheckFailed", made.get("summary", ""))
        self.trace.check_s += time.perf_counter() - t0
        if made is None:
            return None
        await self.emit(
            {
                "type": "tool_result",
                "id": cid,
                "name": "independent_check",
                "ok": made["ok"],
                "summary": made["summary"][:400],
            }
        )
        if made.get("retry"):
            self._checks += 1
            self.history.append({"role": "user", "text": made["feedback"]})
            return {"retry": True}
        for p in made.get("proofs", []):
            await self.emit({"type": "proof", "proof": p})
        self.last_proofs = made.get("proofs", [])
        self._rehearsal, self._web_rehearsals = None, []
        return {"reply": proofwork.reply_with_proof(draft, made)}

    def _audit_source(self) -> str:
        return str(getattr(self, "screen_label", "") or ("automated" if getattr(self, "_automated", False) else "you"))

    async def _self_check(self, goal: str, draft: str, run_id: int, step: int) -> dict | None:
        """Independent check that the task really happened. Returns None if Stop was pressed."""
        loop = asyncio.get_running_loop()
        cid = f"check_{run_id}_{step}"
        await self.emit({"type": "tool_call", "id": cid, "name": "self_check", "args": {}, "category": "agent"})
        image = None
        if (
            self.allow_gui
            and any(t.ui_thread for t in self._used_tools)
            and getattr(self.brain.current, "supports_vision", False)
        ):
            try:
                frame = await loop.run_in_executor(self._ui_pool, capture.grab)
                image = capture.to_b64_jpeg(frame.image, quality=70)
            except Exception:
                image = None
        with tracing.span("self-check", "verify", with_screenshot=image is not None) as vsp:
            verdict = await self._race(
                loop.run_in_executor(self._io_pool, tracing.bind(verify.check), self.brain, goal, list(self.history), draft, image)
            )
            if verdict is None:
                vsp.finish("cancelled")
            else:
                vsp.set(verdict=verdict.get("verdict", ""))
        if verdict is None:
            return None
        ok = verdict["verdict"] != "not_done"
        await self.emit(
            {
                "type": "tool_result",
                "id": cid,
                "name": "self_check",
                "ok": ok,
                "summary": f"{verdict['verdict'].replace('_', ' ')}: {verdict['reason']}",
            }
        )
        return verdict

    async def _enable_tools(self, call: ToolCall) -> ToolResult:
        groups = call.args.get("groups") or []
        if isinstance(groups, str):
            groups = [groups]
        known = toolsets.available_groups(self.tools, self.allow_gui)
        added = [g for g in groups if g in known]
        self.enabled_groups.update(added)
        names = sorted(t.name for g in added for t in known[g])
        unknown = [g for g in groups if g not in known]
        await self.emit(
            {
                "type": "tool_call",
                "id": call.id,
                "name": "enable_tools",
                "args": {"groups": groups},
                "category": "agent",
            }
        )
        text = f"Enabled {', '.join(added) or 'nothing'}. New tools: {', '.join(names)}."
        if unknown:
            text += f" Unknown groups: {', '.join(unknown)}."
        await self.emit(
            {"type": "tool_result", "id": call.id, "name": "enable_tools", "ok": bool(added), "summary": text[:400]}
        )
        return ToolResult(text, ok=bool(added))

    def _contract_limit(self) -> None:
        """Bounded replanning: the same action failing its postcondition MAX_REPLANS times stops the task."""
        if not self._contracts:
            return
        last = self._contracts[-1]
        if last.status == contracts.FAILED and last.source != "pre" and \
                contracts.failures_for(self._contracts, last.key) >= contracts.MAX_REPLANS:
            self._halt = (f"I stopped: {last.contract.replace('_', ' ')} didn't work after {contracts.MAX_REPLANS} tries "
                          f"({last.detail}). Nothing is reported as done.")

    def _decide(self, tool, call: ToolCall):
        decision = self._policy_decide(tool, call)
        if decision.action != "deny":
            why, rule = constraints.check(call.name, tool, call.args or {})
            if why:
                # The user's explicit instruction (constraints.py), checked in code: acknowledged AND kept.
                if rule is not None:
                    constraints.note_block(rule)
                return policy_engine.Decision("deny", f"rule.{rule.kind if rule else 'user'}", refusal=why)
            why = experience.declined_before(getattr(self, "_xp", None), call.name, call.args or {})
            if why:
                return policy_engine.Decision("deny", "declined.retry", refusal=why)
            why = experience.blind_retry(getattr(self, "_xp", None), call.name, call.args or {})
            if why:
                return policy_engine.Decision("deny", "failed.retry", refusal=why)
        if decision.action != "deny" and (why := _chrome_block(call, tool)):
            # The user's standing "Chrome only" rule, checked in code, not left to the model (CHROME-ONLY.md).
            # It runs after the policy so a scope card or refusal still comes first; it can only refuse.
            return policy_engine.Decision("deny", "chrome.only", refusal=why)
        return decision

    def _policy_decide(self, tool, call: ToolCall):
        return policy_engine.decide(
            tool,
            call.args,
            tool.confirmation_reason(call.args),
            taint=self._taint,
            ledger=getattr(self, "_ledger", None),
            cap=getattr(self, "_cap", None),
            automated=getattr(self, "_automated", False),
            sent=getattr(self, "_outbox", None),
        )

    async def _confirm(self, call: ToolCall, reason: str, kind: str = "") -> bool:
        cid = uuid.uuid4().hex[:10]
        fut: asyncio.Future = asyncio.get_running_loop().create_future()
        self.pending[cid] = fut
        await self.emit(
            {
                "type": "confirm_request",
                "id": cid,
                "name": call.name,
                "args": _safe_args(call.args),
                "reason": reason,
                "timeout": config.CONFIRM_TIMEOUT_SECONDS,
                **({"kind": kind} if kind else {}),
            }
        )
        try:
            ans = bool(await asyncio.wait_for(fut, timeout=config.CONFIRM_TIMEOUT_SECONDS))
            replay.add(getattr(self, "trace_id", None), "confirm", {"name": call.name, "kind": kind, "approved": ans})
            return ans
        except TimeoutError:
            replay.add(getattr(self, "trace_id", None), "confirm", {"name": call.name, "kind": kind, "approved": False})
            await self.emit({"type": "notice", "level": "warn", "text": "No answer - I skipped that action."})
            return False
        finally:
            self.pending.pop(cid, None)
            await self.emit({"type": "confirm_closed", "id": cid})

    async def _take_screen(self) -> bool:
        """Hold the screen lease before a mouse/keyboard action. False if Stop was pressed while waiting."""
        lease = screen_lease.LEASE
        if lease.holds(self.owner):
            return True
        if lease.holder:
            await self.emit(
                {
                    "type": "notice",
                    "level": "info",
                    "text": f"Waiting for the screen: {lease.holder} is using it.",
                    "screen_wait": lease.holder,
                }
            )
        assert self._stop_event is not None
        work = asyncio.ensure_future(lease.acquire(self.owner, self.screen_label, priority=self.screen_priority))
        stopper = asyncio.ensure_future(self._stop_event.wait())
        done, _ = await asyncio.wait({work, stopper}, return_when=asyncio.FIRST_COMPLETED)
        stopper.cancel()
        if work in done:
            work.result()
            return True
        work.cancel()  # leaves the line (or passes the screen on if it was handed over this very moment)
        try:
            await work
        except (asyncio.CancelledError, Exception):
            pass
        return False

    async def _race(self, fut: Awaitable[Any], steer: bool = False) -> Any:
        """Await `fut`, but return None immediately if Stop is pressed (and _STEERED, with steer=True, when the
        person sends a new message meanwhile: the model is asked again with it)."""
        assert self._stop_event is not None
        work = asyncio.ensure_future(fut)
        stopper = asyncio.ensure_future(self._stop_event.wait())
        waits = {work, stopper}
        steerer = None
        if steer and self._steer_event is not None:
            steerer = asyncio.ensure_future(self._steer_event.wait())
            waits.add(steerer)
        done, _ = await asyncio.wait(waits, return_when=asyncio.FIRST_COMPLETED)
        if steerer is not None and steerer not in done:
            steerer.cancel()
        if work in done:
            stopper.cancel()
            return work.result()
        work.add_done_callback(lambda f: f.exception() if not f.cancelled() else None)
        if stopper in done:
            return None
        stopper.cancel()
        return _STEERED

    # ------------------------------------------------------------ history hygiene

    def _repair_history(self) -> None:
        """After a Stop, the last assistant turn may have tool calls with no
        results. Every provider rejects that, so fill in the gaps."""
        for idx in range(len(self.history) - 1, -1, -1):
            m = self.history[idx]
            if m["role"] == "assistant" and m.get("tool_calls"):
                answered = {h.get("tool_call_id") for h in self.history[idx + 1 :] if h["role"] == "tool"}
                for tc in m["tool_calls"]:
                    if tc.id not in answered:
                        self.history.append(
                            {
                                "role": "tool",
                                "tool_call_id": tc.id,
                                "name": tc.name,
                                "content": "Cancelled by the user.",
                            }
                        )
                break

    _SCREEN_TOOLS = frozenset(
        {"click", "click_element", "type_text", "press_keys", "scroll", "drag", "wait", "screenshot", "open_url",
         "save_screen_leads", "read_feed"}
    )

    def _hide_outside_content(self) -> int:
        """Replace what this request read from web pages and the screen with a short note (after a safety block)."""
        n = 0
        for m in self.history[getattr(self, "_run_start", 0) :]:
            if m.get("image_b64") and not m.get("attached"):
                m.pop("image_b64", None)
                n += 1
            if m["role"] == "tool" and (m.get("name") in guard.UNTRUSTED_TOOLS or m.get("name") in self._SCREEN_TOOLS):
                if not str(m.get("content", "")).startswith("[Hidden"):
                    m["content"] = (
                        "[Hidden: the AI provider's safety filter refused this page text. Carry on with the next "
                        "step you already know, or skip this item.]"
                    )
                    n += 1
        return n

    def _prepared_history(self) -> list[dict]:
        msgs = self.history[-MAX_HISTORY_MESSAGES:]
        # Never start mid tool-exchange: begin at a real user message.
        start = next(
            (
                i
                for i, m in enumerate(msgs)
                if m["role"] == "user" and not m.get("image_b64") and not str(m.get("text", "")).startswith("[")
            ),
            0,
        )
        msgs = msgs[start:]
        # Screenshots: only the newest is kept. Pictures the person attached stay (up to the last few).
        last_img = max((i for i, m in enumerate(msgs) if m.get("image_b64") and not m.get("attached")), default=-1)
        attached = [i for i, m in enumerate(msgs) if m.get("image_b64") and m.get("attached")]
        keep_attached = set(attached[-MAX_ATTACHED_PICTURES:])
        out = []
        for i, m in enumerate(msgs):
            if m.get("image_b64") and m.get("attached") and i not in keep_attached:
                m = {**m, "image_b64": None, "text": m["text"] + " (older picture removed)"}
            elif m.get("image_b64") and not m.get("attached") and i != last_img:
                m = {**m, "image_b64": None, "text": m["text"] + " (older screenshot removed)"}
            out.append(m)
        return out

    def _compact_history(self) -> None:
        kept = [m for m in self.history if m.get("attached") and m.get("image_b64")][-MAX_ATTACHED_PICTURES:]
        for m in self.history:
            if not any(m is k for k in kept):
                m.pop("image_b64", None)  # screenshots go; the person's latest pictures stay for follow-up requests
            if m["role"] == "tool" and len(m["content"]) > MAX_TOOL_TEXT_IN_HISTORY:
                m["content"] = m["content"][:MAX_TOOL_TEXT_IN_HISTORY] + " ...(truncated)"
        if len(self.history) > MAX_HISTORY_MESSAGES * 2:
            self.history = self.history[-MAX_HISTORY_MESSAGES:]


def _look() -> ToolResult | None:
    """One fresh annotated screenshot after a chain of actions (runs on the UI thread)."""
    try:
        from .tools import screen

        screen.set_deferred(False)
        return screen.screenshot()
    except Exception:
        logger.debug("look after chained actions failed", exc_info=True)
        return None


def _run_tool(
    tool, args: dict, run_id: int, defer: bool = False, rehearsal=None, rehearse: bool = False,
    contract: dict | None = None,
) -> tuple[ToolResult, int | None]:
    """Run a tool with an undo snapshot taken first, on the tool's own thread.

    With `rehearsal`, its paths point into the sandbox (written to when `rehearse`, only read otherwise). A rehearsed
    call has nothing to undo: the commit later journals the real change.
    """
    if rehearsal is not None:
        with sandbox.bound(rehearsal, write=rehearse):
            step = skills.trace_step(run_id, tool, args)
            skills.set_current_run(run_id)
            result = tool.run(args)
            skills.trace_done(run_id, step, result.ok)
        return result, None
    pending = undo.before(tool.name, tool.source, args, tool.mutates)
    step = skills.trace_step(run_id, tool, args)  # before the call: a numbered control only means something now
    skills.set_current_run(run_id)
    def act() -> ToolResult:
        if defer:
            from .tools import screen

            screen.set_deferred(True)
            try:
                return tool.run(args)
            finally:
                screen.set_deferred(False)
        return tool.run(args)

    if contract is not None and contracts.on():
        # Phase 3 (CONTRACTS.md): precondition, the action, then evidence that its effect is really there.
        ctx = _contract_ctx(tool, args, contract)
        result, rec = contracts.run(ctx, act, lambda text: ToolResult(text, ok=False))
        if rec is not None:
            contract["sink"].append(rec)
            replay.add(tracing.current_trace_id(), "contract", {"tool": tool.name, **dataclasses.asdict(rec)})
    else:
        result = act()
    skills.trace_done(run_id, step, result.ok)
    try:
        undo_id = undo.commit(pending, run_id, args, result.ok, result.text, result.undo)
    except Exception:
        logger.debug("undo journal failed", exc_info=True)
        undo_id = None
    return result, undo_id


def _contract_ctx(tool, args: dict, contract: dict) -> contracts.Context:
    """Filled on the tool's own thread, just before it runs: the window in front and the text waiting to be sent."""
    window, el, pending = "", "", ""
    try:
        window = capabilities.FOREGROUND() if tool.ui_thread else ""
        el = policy_engine._element_name(args) if tool.name == "click_element" else ""
        box = contract.get("outbox")
        pending = box.pending_text(window) if box is not None and window else ""
    except Exception:
        logger.debug("contract context incomplete", exc_info=True)
    return contracts.Context(tool.name, dict(args or {}), contract.get("goal", ""), window, el, pending)


def _source_label(call: ToolCall) -> str:
    """'read_file C:\\...\\invoice.pdf', 'read_webpage example.com', 'web_search "query"'."""
    args = call.args or {}
    for k in ("path", "url", "query", "source", "title", "id"):
        v = args.get(k)
        if isinstance(v, (str, int)) and str(v).strip():
            v = str(v)
            if k == "url":
                v = capabilities.domain_of(v) or v
            return f"{call.name} {v[:80]}"
    return call.name


def blocked_or_read_only(tool, result: ToolResult) -> bool:
    """Lookups aren't worth a line in the action log; refusals were logged where they happened."""
    return policy.is_read_only(tool) or result.text.startswith(("Zuvo is locked", "Your tool policy blocks", "The user declined"))


def _label_args(args: dict) -> str:
    keys = ("path", "source", "destination", "new_name", "target", "url")
    return ", ".join(f"{k}={str(args[k])[:120]}" for k in keys if args.get(k))[:300]


def _json_grant(ext) -> dict:
    try:
        return json.loads(ext.grant)
    except Exception:
        return {}


_SCREEN_STEPS = {"press_keys", "click_element", "click", "type_text", "scroll", "drag"}


def _observe_step_impl(agent, call, result, seconds: float) -> None:
    try:
        worldstate.after_step(call.name, call.args or {}, bool(result.ok), result.text or "")
    except Exception:
        pass
    if call.name in _SCREEN_STEPS:
        # What happened on the screen lately, so "learn it" can keep what just worked (experience.describe_steps).
        steps = getattr(agent, "_recent_steps", None)
        if steps is None:
            steps = agent._recent_steps = []
        args = {k: v for k, v in (call.args or {}).items() if k != "text"}  # never the words typed
        steps.append((call.name, args, bool(result.ok), (result.text or "")[:300]))
        del steps[:-25]
        if "[send-trick: enter-fails]" in (result.text or "") and (agent.persist or getattr(agent, "learn", False)):
            try:
                experience.note_trick(experience.current_site(), "Enter doesn't send messages here: press the Send "
                                      "button next to the message box (type_text with press_enter does it by itself).")
            except Exception:
                logger.debug("trick note failed", exc_info=True)
    if agent.persist or getattr(agent, "learn", False):
        try:
            experience.record(call.name, call.args or {}, bool(result.ok), result.text or "", seconds, getattr(agent, "_xp", None))
        except Exception:
            logger.debug("experience record failed", exc_info=True)


def _with_recovery(call, result):
    """A failed step tells the model what kind of failure it was and the safer next move (INTELLIGENCE-2.md,
    autonomous recovery): inspect, pick an alternative, retry once, verify. Never for a step the user declined."""
    try:
        if os.environ.get("JARVIS_INTEL", "on") == "off":
            return result
        klass = experience.classify(call.name, result.text or "")
        if klass == "declined" or "[Recovery:" in (result.text or ""):
            return result
        hint = experience.alternative(call.name, klass)
        state = ""
        if call.name in ("open_url", "chrome_tab", "open_app") or "chrome" in (result.text or "").lower():
            win = worldstate.browser_window()
            if win is not None:
                state = f" Your Chrome window is open: '{win.title}'."
        if not hint and not state:
            return result
        return dataclasses.replace(result, text=f"{result.text}\n[Recovery: {klass.replace('_', ' ')} problem.{state} "
                                                f"{hint} Retry at most once, then check the result and say honestly "
                                                "if it still didn't work.]")
    except Exception:
        return result


def _is_refusal(text: str) -> bool:
    t = text or ""
    return t.startswith("Not done:") or "declined" in t.lower() or "didn't allow" in t.lower()


def _chrome_block(call, tool) -> str:
    from . import chrome

    try:
        return chrome.blocked(call.name, tool, call.args or {})
    except Exception:
        return ""


def _safe_args(args: dict) -> dict:
    out = {}
    for k, v in args.items():
        s = v if isinstance(v, (int, float, bool)) or v is None else str(v)
        if isinstance(s, str) and len(s) > 300:
            s = s[:300] + "..."
        out[k] = s
    return out


def _failure_class(text: str) -> str:
    """A short error class for a tool that returned ok=False (shown in the Trace view, counted by the detectors)."""
    t = (text or "").lower()
    if t.startswith("the user declined") or "no answer" in t[:40]:
        return "Declined"
    if t.startswith("cancelled by the user") or t.startswith("not done: the earlier action"):
        return "Cancelled"
    if t.startswith(("zuvo is locked", "jarvis is locked", "your tool policy blocks")) or "blocked" in t[:60]:
        return "Blocked"
    if t.startswith("unknown tool"):
        return "UnknownTool"
    if "timed out" in t or "timeout" in t:
        return "Timeout"
    if "not found" in t or "no such" in t or "doesn't exist" in t:
        return "NotFound"
    if "permission" in t or "access is denied" in t or "access denied" in t:
        return "PermissionDenied"
    return "ToolFailed"


def _job_ledger(agent, stage: str, tool, args: dict) -> str:
    """Background jobs only (jobs.py sets agent.ledger_hook): refuse an irreversible action the job already completed
    before a restart ("check"), and record one once it succeeds ("done"). Read-only shell commands are never
    recorded, so a resumed job can always look around again. Never raises."""
    hook = getattr(agent, "ledger_hook", None)
    if hook is None or tool is None:
        return ""
    try:
        if stage == "check":
            return hook("check", tool, args or {}) or ""
        klass = policy_engine.classify(tool, args or {})
        if klass == "shell":
            confirm = getattr(tool, "confirm", None)
            if not (callable(confirm) and confirm(args or {})):
                return ""
        if klass:
            hook("done", tool, args or {}, klass)
    except Exception:
        logger.debug("job ledger hook failed", exc_info=True)
    return ""


def _platform_off(tool) -> str:
    """Why a tool can't run on this computer (platforms.py), or ''. Never raises."""
    try:
        from . import platforms

        return platforms.unavailable(tool)
    except Exception:
        return ""
