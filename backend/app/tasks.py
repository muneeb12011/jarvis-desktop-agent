"""Background asyncio work that can't silently vanish.

Three problems this fixes:

1. ``asyncio.create_task(x())`` with nobody holding the task: the event loop keeps only a weak reference, so
   the task can be garbage-collected mid-run, and if it raises, the error only shows up much later as
   "Task exception was never retrieved" (or never). ``spawn()`` keeps a reference until the task ends and
   logs a failure the moment it happens.
2. Long-running loops (reminders, routines, the inbox, the activity tracker, heads-up) that crash once are
   gone for the rest of the session: reminders just stop firing. ``supervise()`` starts such a loop again
   after a crash, backing off from 5 s to 5 minutes so a loop that crashes instantly can't spin the CPU.
3. On Windows, every HUD reload or closed browser socket logs a scary ConnectionResetError traceback from
   asyncio's Proactor transport ("_call_connection_lost ... WinError 10054"). It's harmless: the peer
   simply left. ``install_loop_guard()`` turns those into one debug line and leaves every other error alone.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable, Coroutine
from typing import Any

logger = logging.getLogger(__name__)

_live: set[asyncio.Task] = set()

# Client went away: nothing to report.
_QUIET = (ConnectionResetError, ConnectionAbortedError, BrokenPipeError)


def _is_disconnect(exc: BaseException) -> bool:
    if isinstance(exc, _QUIET):
        return True
    # starlette.websockets.WebSocketDisconnect / uvicorn ClientDisconnected, without importing either here
    return type(exc).__name__ in {"WebSocketDisconnect", "ClientDisconnected", "ConnectionClosed",
                                  "ConnectionClosedError", "ConnectionClosedOK"}


def _finished(task: asyncio.Task) -> None:
    _live.discard(task)
    if task.cancelled():
        return
    exc = task.exception()
    if exc is None or _is_disconnect(exc):
        return
    logger.error("Background task %r failed", task.get_name(), exc_info=exc)


def spawn(coro: Coroutine[Any, Any, Any], name: str | None = None) -> asyncio.Task:
    """``asyncio.create_task`` that keeps the task alive and logs its failure right away."""
    task = asyncio.create_task(coro, name=name)
    _live.add(task)
    task.add_done_callback(_finished)
    return task


def live_count() -> int:
    return len(_live)


def backoff(crashes: int, first: float = 5.0, cap: float = 300.0) -> float:
    return min(cap, first * 2 ** max(0, crashes - 1))


def supervise(
    name: str,
    factory: Callable[[], Awaitable[Any]],
    *,
    first_delay: float = 5.0,
    max_delay: float = 300.0,
    healthy_after: float = 600.0,
    sleep: Callable[[float], Awaitable[Any]] = asyncio.sleep,
) -> asyncio.Task:
    """Run ``factory()`` forever: if it raises, log it and start it again after a growing pause.

    A loop that returns normally is done and is not restarted. Cancelling the returned task stops it for
    good. The back-off resets once the loop has stayed up for ``healthy_after`` seconds.
    """

    async def keeper() -> None:
        crashes = 0
        loop = asyncio.get_running_loop()
        while True:
            started = loop.time()
            try:
                await factory()
                return
            except asyncio.CancelledError:
                raise
            except Exception:
                if loop.time() - started >= healthy_after:
                    crashes = 0
                crashes += 1
                wait = backoff(crashes, first_delay, max_delay)
                logger.exception("%s stopped with an error; starting it again in %.0fs (crash %d)", name, wait, crashes)
                await sleep(wait)

    return spawn(keeper(), name=f"supervised:{name}")


def install_loop_guard(loop: asyncio.AbstractEventLoop | None = None) -> None:
    """Drop the harmless Windows 'connection forcibly closed' noise; pass everything else on."""
    loop = loop or asyncio.get_running_loop()
    previous = loop.get_exception_handler()

    def handler(lp: asyncio.AbstractEventLoop, context: dict) -> None:
        exc = context.get("exception")
        if exc is not None and isinstance(exc, _QUIET):
            logger.debug("Peer closed a connection: %s", exc)
            return
        if previous is not None:
            previous(lp, context)
        else:
            lp.default_exception_handler(context)

    loop.set_exception_handler(handler)

