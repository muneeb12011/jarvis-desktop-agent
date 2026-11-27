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
import json
import logging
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
    db,
    friendly_errors,
    guard,
    latency,
    memories,
    memory,
    outbox,
    outreach,
    perf,
    policy,
    policy_engine,
    prompts,
    provenance,
    proofwork,
    sandbox,
    screen_lease,
    skills,
    tools,
    toolsets,
    tracing,
    undo,
    verify,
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
        self._ui_pool = UI_POOL
        self._io_pool = IO_POOL
        self._last_provider = ""
        self._taint = guard.Taint()
        self._ledger = provenance.Ledger()  # Phase 2: where this request's data came from (provenance.py)
        self._outbox = outbox.Outbox()  # what this request typed and sent in other apps (outbox.py)
        self._cap = capabilities.derive("", automated=False)  # replaced per request in _run_request_inner
        # Who this agent is when it waits for or holds the screen (see screen_lease.py). The person's own
        # conversation goes ahead of helpers in the line for the screen.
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
            await self.stop(silent=True)
            if self.task:
                try:
                    await asyncio.wait_for(asyncio.shield(self.task), timeout=5)
                except (TimeoutError, Exception):
                    pass
        # Armed here, not inside the task: a Stop that lands before the task's first line runs must still count.
        self._stopped = False
        self._stop_event = asyncio.Event()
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

    def resolve_confirm(self, confirm_id: str, approved: bool) -> None:
        fut = self.pending.get(confirm_id)
        if fut and not fut.done():
            fut.set_result(approved)

    def clear_session(self) -> None:
        self.history.clear()
        self.enabled_groups.clear()

    def _current_specs(self) -> list:
        return toolsets.select(self.tools, self.enabled_groups, self.allow_gui)

    # ------------------------------------------------------------ run

    async def _run(
        self, text: str, voice: bool, images: list[str] | None = None, files: list[str] | None = None, allow_paths: bool = False
    ) -> None:
        try:
            await self._run_request(text, voice, images, files, allow_paths)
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
        self._rehearsal: sandbox.Rehearsal | None = None  # file changes tried on shadow copies (proof mode)
        self._web_rehearsals: list[dict] = []  # web forms tried in the shadow browser
        self._proof_wanted = proofwork.wants_proof(text)
        self.last_proofs: list[dict] = []
        if getattr(self, "_stop_event", None) is None:  # called without submit() (tests, sub-runs)
            self._stopped = False
            self._stop_event = asyncio.Event()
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
        run_id = db.start_run(text)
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
            else:
                final, answered_in_history = await self._loop(run_id, voice, text)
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

        if final:
            if not answered_in_history:
                self.history.append({"role": "assistant", "text": final, "tool_calls": []})
            if self.persist:
                memory.add_turn("assistant", final)
            self.last_reply = final
            latency.mark("reply")
            await self.emit(
                {
                    "type": "reply",
                    "text": final,
                    "speak": voice,
                    "status": status,
                    "seconds": round(time.time() - getattr(self, "_started_at", time.time())),
                    "actions": len(self.run_actions),
                    "trace_id": tracing.current_trace_id(),
                }
            )
            tracing.reply_sent(tracing.current_trace_id())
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
        self._compact_history()
        await self.emit({"type": "state", "state": "idle"})

    async def _loop(self, run_id: int, voice: bool, goal: str) -> tuple[str, bool]:
        loop = asyncio.get_running_loop()
        step = 0
        while step < self._step_limit():  # re-read each time: approving a batch of posts raises it mid-run
            step += 1
            if self._stopped:
                return f"Stopped, {config.address()}.", False
            if self.gate is not None and not self.gate.is_set():  # a paused background job waits here
                await self._race(self.gate.wait())
                if self._stopped:
                    return f"Stopped, {config.address()}.", False

            self.specs = self._current_specs()  # integrations and enabled groups change at runtime
            system = prompts.system_prompt(voice, goal) + self.prompt_extra
            msgs = self._prepared_history()
            t_model = time.perf_counter()
            with tracing.span(
                f"think (step {step})", "model", step=step, prompt_chars=len(system), messages=len(msgs), tools=len(self.specs)
            ) as msp:
                try:
                    turn = await self._race(
                        loop.run_in_executor(self._io_pool, tracing.bind(self.brain.complete), system, msgs, self.specs)
                    )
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
                draft = turn.text or "Done."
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

            if turn.text:
                await self.emit({"type": "narration", "text": turn.text})

            last_image: tuple[str, str] | None = None
            t_tools = time.perf_counter()
            # Several independent look-ups in one turn run at the same time; anything that changes something, needs
            # approval, or uses the mouse and keyboard still runs one at a time, in the order it was asked for.
            ready: dict[str, ToolResult] = {}
            if self._can_run_together(turn.tool_calls):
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
                if chain_broken and gui_left[idx]:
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
            if last_image and not self._stopped:
                name, img = last_image
                await self.emit({"type": "screenshot", "b64": img})
                if getattr(self.brain.current, "supports_vision", False):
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

        return (
            f"I've taken {self._step_limit()} steps without finishing, so I've paused here. "
            "Tell me how you'd like to proceed."
        ), False

    def _step_limit(self) -> int:
        """The usual cap, or more while a batch of approved posts is being worked through."""
        try:
            return max(config.MAX_AGENT_STEPS, outreach.step_allowance())
        except Exception:
            return config.MAX_AGENT_STEPS

    def _can_run_together(self, calls: list[ToolCall]) -> bool:
        """True when a turn's calls are all plain look-ups that can safely overlap."""
        if len(calls) < 2:
            return False
        for call in calls:
            tool = self.tools.get(call.name)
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
            result = await self._execute_inner(call, run_id, step, defer, sp)
            sp.set(ok=result.ok, result_chars=len(result.text or ""))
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
        else:
            # The deterministic policy engine (policy_engine.py) decides allow / approve / deny. It runs the guard
            # (outside content read, secret stores) and the tool policy (lockdown, your rules, outward actions,
            # requests that didn't come from you) and adds the request's capability and where each argument came
            # from. It can only add an approval or a refusal, never drop one.
            decision = policy_engine.decide(
                tool,
                call.args,
                tool.confirmation_reason(call.args),
                taint=self._taint,
                ledger=getattr(self, "_ledger", None),
                cap=getattr(self, "_cap", None),
                automated=getattr(self, "_automated", False),
                sent=getattr(self, "_outbox", None),
            )
            sp.set(**decision.attrs())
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
                            pool, tracing.bind(_run_tool), tool, call.args, run_id, defer and tool.ui_thread, bind, rehearse
                        )
                    )
                    if outcome is None:
                        result = ToolResult("Cancelled by the user.", ok=False)
                    else:
                        result, undo_id = outcome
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
        plan = await loop.run_in_executor(self._io_pool, compiler.route, text)
        if plan is None:
            return None
        self._compiled = plan
        with tracing.span(f"compiled shortcut: {plan.get('name', '')}", "plan", status=plan.get("status", "")):
            return await self._run_compiled_plan(plan, text, run_id)

    async def _run_compiled_plan(self, plan: dict, text: str, run_id: int) -> str | None:
        loop = asyncio.get_running_loop()
        if plan["status"] == "trial":
            self._proof_wanted = True  # a new script proves itself in the sandbox before it's trusted
        t0 = time.perf_counter()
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
                await loop.run_in_executor(
                    self._io_pool, compiler.record_result, plan["id"], False, seconds, result.text[:200], ""
                )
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

    async def _confirm(self, call: ToolCall, reason: str) -> bool:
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
            }
        )
        try:
            return bool(await asyncio.wait_for(fut, timeout=config.CONFIRM_TIMEOUT_SECONDS))
        except TimeoutError:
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

    async def _race(self, fut: Awaitable[Any]) -> Any:
        """Await `fut`, but return None immediately if Stop is pressed."""
        assert self._stop_event is not None
        work = asyncio.ensure_future(fut)
        stopper = asyncio.ensure_future(self._stop_event.wait())
        done, _ = await asyncio.wait({work, stopper}, return_when=asyncio.FIRST_COMPLETED)
        if work in done:
            stopper.cancel()
            return work.result()
        work.add_done_callback(lambda f: f.exception() if not f.cancelled() else None)
        return None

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
    tool, args: dict, run_id: int, defer: bool = False, rehearsal=None, rehearse: bool = False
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
    if defer:
        from .tools import screen

        screen.set_deferred(True)
        try:
            result = tool.run(args)
        finally:
            screen.set_deferred(False)
    else:
        result = tool.run(args)
    skills.trace_done(run_id, step, result.ok)
    try:
        undo_id = undo.commit(pending, run_id, args, result.ok, result.text, result.undo)
    except Exception:
        logger.debug("undo journal failed", exc_info=True)
        undo_id = None
    return result, undo_id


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
