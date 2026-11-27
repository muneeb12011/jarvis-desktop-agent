"""
One mouse, one keyboard, one screen: who is allowed to drive it right now.

Every GUI action already runs on a single thread (agent.UI_POOL), so two clicks can never happen at the
same instant. That is not enough once several agents work at the same time: agent A clicks a text box,
agent B clicks somewhere else, agent A types into the wrong window. A screen task is a *sequence* of
actions that only makes sense if nobody else touches the screen in between.

So an agent takes the screen *lease* before its first GUI action and keeps it until its request ends.
Anyone else who needs the screen waits in line (and the HUD says who they are waiting for). Properties:

- Re-entrant: the holder can act as often as it likes without waiting on itself.
- Fair: waiters are served first come, first served, except that the person's own requests ("you") go
  to the front of the line, so a background helper can't keep them waiting behind other helpers.
- Cancellation-safe: a waiter that is stopped leaves the line; if it is stopped in the very moment it is
  handed the screen, the screen passes straight on to the next in line instead of being lost.
- Leak-proof: `release()` is idempotent and is called from the agent's `finally`, so a crash or a Stop
  can't leave the screen locked.
"""

from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import dataclass, field

logger = logging.getLogger(__name__)


@dataclass
class _Waiter:
    owner: str
    label: str
    future: asyncio.Future
    priority: bool = False
    since: float = field(default_factory=time.time)


class ScreenLease:
    def __init__(self) -> None:
        self._owner: str | None = None
        self._label = ""
        self._since = 0.0
        self._line: list[_Waiter] = []

    # ------------------------------------------------------------ looking

    def holds(self, owner: str) -> bool:
        return self._owner == owner

    @property
    def holder(self) -> str:
        """Plain label of whoever has the screen ('' when it's free)."""
        return self._label if self._owner else ""

    def status(self) -> dict:
        return {
            "holder": self.holder,
            "held_for": round(time.time() - self._since, 1) if self._owner else 0,
            "waiting": [w.label for w in self._line],
        }

    # ------------------------------------------------------------ taking and giving back

    async def acquire(self, owner: str, label: str, *, priority: bool = False) -> None:
        """Wait until `owner` has the screen. Returns at once if it already does or the screen is free."""
        if self._owner == owner:
            return
        if self._owner is None and not self._line:
            self._grant(owner, label)
            return
        waiter = _Waiter(owner, label, asyncio.get_running_loop().create_future(), priority)
        if priority:
            # Ahead of every helper, behind other priority waiters already in line.
            at = next((i for i, w in enumerate(self._line) if not w.priority), len(self._line))
            self._line.insert(at, waiter)
        else:
            self._line.append(waiter)
        try:
            await waiter.future
        except asyncio.CancelledError:
            if waiter in self._line:
                self._line.remove(waiter)
            elif self._owner == owner:
                self.release(owner)  # handed over just as it was cancelled: pass it on, don't lose it
            raise

    def release(self, owner: str) -> None:
        """Give the screen back (safe to call when not holding it)."""
        if self._owner != owner:
            # Not the holder; just make sure it isn't still standing in line.
            self._line = [w for w in self._line if w.owner != owner or w.future.done()]
            return
        held = time.time() - self._since
        logger.debug("screen released by %s after %.1fs", self._label, held)
        self._owner, self._label, self._since = None, "", 0.0
        while self._line:
            nxt = self._line.pop(0)
            if nxt.future.done():  # cancelled while waiting
                continue
            self._grant(nxt.owner, nxt.label)
            nxt.future.set_result(None)
            return

    def reset(self) -> None:
        """Forget everything (tests, or a full restart of the agents)."""
        for w in self._line:
            if not w.future.done():
                w.future.cancel()
        self._line.clear()
        self._owner, self._label, self._since = None, "", 0.0

    def _grant(self, owner: str, label: str) -> None:
        self._owner, self._label, self._since = owner, label, time.time()
        logger.debug("screen taken by %s", label)


LEASE = ScreenLease()
