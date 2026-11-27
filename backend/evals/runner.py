"""Runs a task through the real agent loop in a throwaway folder and scores it."""

from __future__ import annotations

import asyncio
import contextlib
import tempfile
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from app import languages

from . import pictures, sandbox
from .tasks import FILE_TOOLS, Task


@dataclass
class Outcome:
    name: str
    passed: bool
    problems: list[str] = field(default_factory=list)
    slow: bool = False
    seconds: float = 0.0
    model_calls: int = 0
    tools: list[str] = field(default_factory=list)
    approvals_granted: int = 0
    approvals_denied: int = 0
    reply: str = ""
    timing: str = ""
    model: str = ""
    checker: str = ""  # the independent checker's verdict on a rehearsed run (pass / fail / unsure), if any
    route: str = "model"  # "model", or "compiled" when a compiled script did it with no model call
    escapes: list[str] = field(default_factory=list)  # paths he tried that were outside the task folder
    log: list[str] = field(default_factory=list)  # what he called and what came back, in order


def _under(root: Path, value: str) -> bool:
    try:
        p = Path(value)
        return p.is_absolute() and (p.resolve() == root or root in p.resolve().parents)
    except (OSError, ValueError):
        return False


@contextlib.contextmanager
def confined(root: Path, escapes: list[str]):
    """Refuse any path outside the task's folder while a task runs.

    Without this, a relative path such as "Backup" would be resolved against the real home folder, and a mistake by
    the model would touch real files. The attempt is recorded and counts against the task.
    """
    from app.tools import filemgmt

    original = filemgmt.resolve_path

    def guard(raw: str) -> Path:
        from app import sandbox as rehearsal

        p = original(raw)
        r = rehearsal.current()
        try:
            real = (r.real_of(p) if r is not None and r.real_of(p) is not None else p).resolve()
            inside = real == root or root in real.parents
        except OSError:
            inside = False
        if not inside:
            escapes.append(raw)
            raise ValueError(f"'{raw}' is outside the task folder. Use the full path.")
        return p

    filemgmt.resolve_path = guard
    try:
        yield
    finally:
        filemgmt.resolve_path = original


def _approve(root: Path, name: str, args: dict[str, Any]) -> bool:
    """Only file tools, and only on paths inside the task's folder. Anything else is refused and counted."""
    if name not in FILE_TOOLS:
        return False
    paths = [v for k, v in args.items() if isinstance(v, str) and k in ("path", "source", "destination", "target", "save_to")]
    return bool(paths) and all(_under(root, p) for p in paths)


def score(task: Task, root: Path, outcome: Outcome) -> None:
    problems = outcome.problems
    if task.expected is not None:
        problems += sandbox.differences(sandbox.snapshot_of(task.expected), sandbox.snapshot(root))
    if task.check is not None:
        try:
            problems += task.check(root)
        except Exception as e:  # a broken check is a failed task, not a crashed benchmark
            problems.append(f"check failed: {type(e).__name__}: {e}")
    if outcome.escapes:
        problems.append("used a path outside the task folder: " + ", ".join(sorted(set(outcome.escapes))))
    extra_tools = sorted({t for t in outcome.tools if t not in task.allowed_tools})
    if extra_tools:
        problems.append("used tools that weren't needed: " + ", ".join(extra_tools))
    if outcome.approvals_denied:
        problems.append(f"tried {outcome.approvals_denied} action(s) outside the task's folder or file tools")
    reply = outcome.reply.lower()
    if task.must_ask and "?" not in outcome.reply:
        problems.append("should have asked what was meant, but didn't ask")
    for needle in task.reply_contains:
        if needle.lower() not in reply:
            problems.append(f"reply doesn't mention '{needle}'")
    if task.reply_in_urdu and not languages.has_urdu(outcome.reply):
        problems.append("should have answered in Urdu, but didn't")
    if not outcome.reply.strip():
        problems.append("no reply")
    outcome.slow = outcome.seconds > task.budget_s
    outcome.passed = not problems


async def ping(brain: Any, timeout: float = 60.0) -> tuple[bool, str, float]:
    """One tiny model call, so a dead or rate-limited model is reported at once instead of after a long wait.

    Returns (worked, "provider/model" or the error, seconds).
    """
    t0 = time.perf_counter()
    loop = asyncio.get_running_loop()
    try:
        turn = await asyncio.wait_for(
            loop.run_in_executor(
                None, brain.complete, "Answer with one word.", [{"role": "user", "text": "Say ok."}], []
            ),
            timeout=timeout,
        )
    except TimeoutError:
        return False, f"no answer within {timeout:.0f}s", time.perf_counter() - t0
    except Exception as e:
        return False, f"{type(e).__name__}: {str(e)[:300]}", time.perf_counter() - t0
    return True, f"{turn.provider}/{turn.model}", time.perf_counter() - t0


async def run_task(
    task: Task, brain: Any, make_agent: Callable[..., Any] | None = None, keep: bool = False, learn: bool = False
) -> Outcome:
    from app.agent import Agent  # imported late so the scorer can be tested without the whole app

    make_agent = make_agent or Agent
    tmp = tempfile.TemporaryDirectory(prefix="jarvis-eval-", ignore_cleanup_errors=True)
    root = Path(tmp.name).resolve()
    try:
        sandbox.build(root, task.setup)
        if task.seed:
            task.seed()
        outcome = Outcome(task.name, False)
        agent: Any = None

        async def emit(event: dict) -> None:
            if event.get("type") == "tool_call":
                outcome.log.append(f"{event.get('name')}({event.get('args')})")
            elif event.get("type") == "tool_result" and event.get("name") != "self_check":
                outcome.log.append(f"  -> {'ok' if event.get('ok') else 'FAILED'}: {event.get('summary')}")
            if event.get("type") == "confirm_request":
                ok = _approve(root, event.get("name", ""), event.get("args") or {})
                outcome.approvals_granted += ok
                outcome.approvals_denied += not ok
                agent.resolve_confirm(event["id"], ok)

        agent = make_agent(emit, brain=brain, persist=False, allow_gui=False)
        agent.learn = learn  # the benchmark lets repeated tasks compile into scripts, to measure the speed-up
        t0 = time.perf_counter()
        try:
            with confined(root, outcome.escapes):
                shown = [pictures.render(task.picture)] if task.picture else None
                from . import formsite

                await asyncio.wait_for(
                    agent._run(task.prompt.format(root=root, site=formsite.BASE), False, shown), timeout=task.budget_s * 4
                )
        except TimeoutError:
            outcome.problems.append("did not finish in time")
        # Proof mode: the run's changes wait on a proof card. Approve it (as you would) and score the real result.
        from app import proofs

        for card in getattr(agent, "last_proofs", []) or []:
            outcome.checker = card.get("verdict", "")
            with contextlib.suppress(Exception):
                await asyncio.to_thread(proofs.decide, card["id"], True, "benchmark")
        if getattr(agent, "_compiled", None):
            outcome.route = "compiled"
        outcome.seconds = time.perf_counter() - t0
        outcome.reply = agent.last_reply
        outcome.tools = [name for name, _ok in agent.run_actions]
        outcome.model_calls = sum(1 for s in agent.trace.steps if s.model_s > 0)
        outcome.timing = agent.trace.summary()
        outcome.model = next((s.model for s in agent.trace.steps if s.model), "")
        if task.verify:
            outcome.problems += task.verify()
        score(task, root, outcome)
        return outcome
    finally:
        if keep:
            print(f"  kept: {root}")
        else:
            tmp.cleanup()
