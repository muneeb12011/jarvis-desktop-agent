"""
The intelligence monitor: one background loop that checks every watched source and feeds new events to handlers.

    sources  = event sources of connected, switched-on connections (connectors.active_sources())
               + extra sources registered here (RSS and website watching plug in this way)
    each tick: check the sources that are due (at most CONCURRENCY at once, each in a worker thread with a time limit),
               store what they found (events.py dedupes), then hand new events to the handlers.

Why it is built this way:
- It never blocks the agent loop or the desktop: checks run in threads, at most a few at a time, and a slow service
  is abandoned after POLL_TIMEOUT (the result is discarded if it arrives later).
- It never hammers a service: each source has its own interval (user can lengthen it, never go below the source's
  minimum), honours what the service asked (Retry-After, rate-limit reset, X-Poll-Interval), and failures back off
  exponentially with jitter. A rejected key pauses that source until the connection works again.
- Only one monitor runs, even if two backends start: it holds a lease in events.db and renews it every tick.
- Handlers are plain functions that get an Event; most events need no model call at all. A handler that raises
  makes the event retry later (events.fail), it never stops the loop.
- Everything an event carries came from outside and stays data (provenance untrusted). Secrets are scrubbed from
  event text before it is stored.
"""

from __future__ import annotations

import asyncio
import concurrent.futures as cf
import inspect
import logging
import random
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from . import connectors, events
from .connectors.base import EventSource, PollResult
from .connectors.http import ApiError

logger = logging.getLogger(__name__)

CONCURRENCY = 3
POLL_TIMEOUT = 45.0
HANDLER_TIMEOUT = 30.0
DISPATCH_BUDGET = 10.0  # seconds of handling per round at most; the rest waits for the next round
TICK = 5.0
LEASE = "intelligence-monitor"
PRUNE_EVERY = 3600.0
FAIL_BASE, FAIL_CAP = 30.0, 3600.0
NEEDS_SIGN_IN = "needs_sign_in"

Handler = Callable[[events.Event], Any]

_extra: dict[str, EventSource] = {}  # "rss:<id>" -> source; added by later modules (RSS, website watching)


def register_source(key: str, src: EventSource) -> None:
    events.register_source(key)
    _extra[key] = src


def unregister_source(key: str) -> None:
    _extra.pop(key, None)


@dataclass
class _Due:
    key: str
    cid: str  # connection id, "" for extra sources
    src: EventSource


class Monitor:
    def __init__(
        self,
        handlers: list[Handler] | None = None,
        *,
        concurrency: int = CONCURRENCY,
        poll_timeout: float = POLL_TIMEOUT,
        tick: float = TICK,
        clock: Callable[[], float] = time.time,
        rng: random.Random | None = None,
        on_new: Callable[[list[events.Event]], Any] | None = None,
    ) -> None:
        self.handlers: list[Handler] = list(handlers or [])
        self.concurrency = max(1, concurrency)
        self.poll_timeout = poll_timeout
        self.tick = tick
        self.clock = clock
        self.rng = rng or random.Random()
        self.on_new = on_new  # e.g. tell the HUD something arrived; called with the batch of new events
        self.on_tick: list[Callable[[float], Any]] = []  # run in a thread after each round (alerts' quiet-hours digest)
        self.owner = events.lease_owner()
        self._stop = asyncio.Event() if _has_loop() else None
        self._sem: asyncio.Semaphore | None = None
        self._last_prune = 0.0
        self._running = False
        self.holds_lease = False
        # Own small thread pool: a hung service can hold at most these threads, never the app's shared pool.
        self._pool = cf.ThreadPoolExecutor(max_workers=self.concurrency * 2, thread_name_prefix="intel-poll")
        self._inflight: set[str] = set()  # sources whose last check hasn't come back yet (even after a timeout)
        self.stats = {"polls": 0, "poll_errors": 0, "new_events": 0, "duplicates": 0, "handled": 0, "handler_errors": 0}

    # ------------------------------------------------------------ public

    def on_event(self, handler: Handler) -> None:
        self.handlers.append(handler)

    def stop(self) -> None:
        if self._stop is not None:
            self._stop.set()
        self._pool.shutdown(wait=False, cancel_futures=True)

    async def run(self) -> None:
        """The supervised loop (tasks.supervise restarts it after a crash)."""
        if self._running:
            logger.warning("monitor already running; not starting a second loop")
            return
        self._running = True
        self._stop = asyncio.Event()
        if getattr(self._pool, "_shutdown", False):  # stopped earlier and started again
            self._pool = cf.ThreadPoolExecutor(max_workers=self.concurrency * 2, thread_name_prefix="intel-poll")
        try:
            await asyncio.to_thread(events.recover)
            while not self._stop.is_set():
                self.holds_lease = await asyncio.to_thread(events.acquire_lease, LEASE, self.owner, max(90.0, self.tick * 6))
                if self.holds_lease:
                    await self.run_once()
                else:
                    logger.info("another Zuvo is already monitoring; this one waits")
                try:
                    await asyncio.wait_for(self._stop.wait(), timeout=self.tick if self.holds_lease else 60.0)
                except TimeoutError:
                    pass
        finally:
            self._running = False
            if self.holds_lease:
                await asyncio.to_thread(events.release_lease, LEASE, self.owner)
                self.holds_lease = False

    async def run_once(self) -> dict:
        """Check every due source once, then process ready events. Returns what happened (for tests and status)."""
        now = self.clock()
        due = self.due(now)
        if self._sem is None:
            self._sem = asyncio.Semaphore(self.concurrency)
        results = await asyncio.gather(*(self._poll(d) for d in due), return_exceptions=True)
        for d, r in zip(due, results, strict=True):
            if isinstance(r, BaseException) and not isinstance(r, asyncio.CancelledError):
                logger.warning("monitor: checking %s crashed: %s", d.key, r)
        handled = await self.dispatch()
        for fn in self.on_tick:
            try:
                await asyncio.wait_for(asyncio.to_thread(fn, now), timeout=HANDLER_TIMEOUT)
            except Exception:
                logger.warning("monitor: after-round hook failed", exc_info=True)
        if now - self._last_prune >= PRUNE_EVERY:
            self._last_prune = now
            await asyncio.to_thread(events.prune, now)
        return {"checked": [d.key for d in due], "handled": handled}

    def sources(self) -> list[_Due]:
        out: list[_Due] = []
        for key, conn, src in connectors.active_sources():
            events.register_source(conn.id)
            out.append(_Due(key, conn.id, src))
        out += [_Due(k, "", s) for k, s in _extra.items()]
        return out

    def due(self, now: float) -> list[_Due]:
        out = []
        for d in self.sources():
            st = events.source_state(d.key)
            if st["paused"] == NEEDS_SIGN_IN:
                # Paused until the connection works again: a successful Test/Connect clears its error.
                if d.cid and connectors._state.get(d.cid, {}).get("reconnect"):
                    continue
                events.save_source_state(d.key, paused="", next_run=0.0)
                st["next_run"] = 0.0
            if st["next_run"] <= now and d.key not in self._inflight:
                out.append(d)
        return out

    def interval_of(self, d: _Due) -> float:
        st = events.source_state(d.key)
        chosen = st.get("interval") or d.src.interval
        return max(float(d.src.min_interval), float(chosen))

    def status(self) -> dict:
        srcs = []
        for d in self.sources():
            st = events.source_state(d.key)
            srcs.append({
                "key": d.key, "name": d.src.name, "interval": self.interval_of(d), "next_run": st["next_run"],
                "last_ok": st["last_ok"], "last_error": st["last_error"], "failures": st["failures"],
                "paused": st["paused"], "polls": st["polls"],
            })
        return {"running": self._running, "holds_lease": self.holds_lease, "sources": srcs,
                "counts": events.counts(), "stats": dict(self.stats)}

    # ------------------------------------------------------------ polling

    async def _poll(self, d: _Due) -> None:
        assert self._sem is not None
        async with self._sem:
            st = events.source_state(d.key)
            cursor = dict(st["cursor"] or {})
            started = self.clock()
            self.stats["polls"] += 1
            try:
                fut = asyncio.get_running_loop().run_in_executor(self._pool, d.src.poll, cursor)
                self._inflight.add(d.key)
                fut.add_done_callback(lambda f, k=d.key: (self._inflight.discard(k), f.cancelled() or f.exception()))
                res = await asyncio.wait_for(asyncio.shield(fut), timeout=self.poll_timeout)
                if not isinstance(res, PollResult):
                    raise TypeError(f"{d.key}: poll returned {type(res).__name__}, not PollResult")
            except TimeoutError:
                self._failed(d, st, f"No answer within {int(self.poll_timeout)} s.", started)
                return
            except ApiError as e:
                msg = connectors.redact(str(e))
                if e.reconnect:
                    if d.cid:
                        connectors._mark_error(d.cid, msg, reconnect=True)
                    events.save_source_state(d.key, paused=NEEDS_SIGN_IN, last_error=msg, polls=st["polls"] + 1)
                    self.stats["poll_errors"] += 1
                    logger.info("monitor: %s paused until it is reconnected", d.key)
                    return
                self._failed(d, st, msg, started, wait=e.retry_after)
                return
            except Exception as e:  # a bug in one source must not stop the others
                self._failed(d, st, connectors.redact(f"{type(e).__name__}: {e}"), started)
                return
            new = self._store(d, res, started)
            events.save_source_state(
                d.key, cursor=res.cursor or cursor, failures=0, last_ok=started, last_error="",
                next_run=started + max(self.interval_of(d), float(res.wait or 0)), polls=st["polls"] + 1,
            )
            if new and self.on_new:
                try:
                    r = self.on_new(new)
                    if asyncio.iscoroutine(r):
                        await r
                except Exception:
                    logger.warning("monitor: new-event listener failed", exc_info=True)

    def _failed(self, d: _Due, st: dict, msg: str, started: float, wait: float = 0.0) -> None:
        failures = st["failures"] + 1
        delay = max(float(wait or 0), events.backoff(failures, FAIL_BASE, FAIL_CAP, self.rng))
        delay = max(delay, min(self.interval_of(d), FAIL_CAP))
        events.save_source_state(d.key, failures=failures, last_error=msg, next_run=started + delay, polls=st["polls"] + 1)
        self.stats["poll_errors"] += 1
        logger.info("monitor: %s failed (%s); next try in %.0f s", d.key, msg, delay)

    def _store(self, d: _Due, res: PollResult, now: float) -> list[events.Event]:
        new: list[events.Event] = []
        batch: list[events.Event] = []
        for raw in res.events[:500]:
            if not isinstance(raw, dict):
                continue
            try:
                ev = events.normalize(
                    d.key,
                    str(raw.get("type", "update")),
                    title=connectors.redact(str(raw.get("title", ""))),
                    content=connectors.redact(str(raw.get("content", ""))),
                    ref=str(raw.get("ref", "")),
                    url=str(raw.get("url", "")),
                    ts=raw.get("ts"),
                    external_id=str(raw.get("external_id", "")),
                    priority=raw.get("priority", events.NORMAL),
                    ttl=raw.get("ttl"),
                    meta=raw.get("meta") if isinstance(raw.get("meta"), dict) else None,
                    via=str(raw.get("via", "poll")),
                    now=now,
                )
            except ValueError as e:
                logger.info("monitor: dropped an event from %s: %s", d.key, e)
                continue
            batch.append(ev)
        for ev, stored in zip(batch, events.add_many(batch), strict=True):
            if stored:
                new.append(ev)
                self.stats["new_events"] += 1
            else:
                self.stats["duplicates"] += 1
        return new

    # ------------------------------------------------------------ handling

    async def dispatch(self, limit: int = 50, budget: float | None = None) -> int:
        """Hand ready events to the handlers, a batch at a time, until none are left or `budget` seconds pass
        (so a burst from many sources is worked off in one round instead of 50 per round)."""
        budget = DISPATCH_BUDGET if budget is None else budget
        started, total = time.monotonic(), 0
        while True:
            n = await self._dispatch_batch(limit)
            total += n
            if n < limit or time.monotonic() - started >= budget:
                return total

    def _chain(self, ev: events.Event) -> None:
        """Every handler for one event, then mark it done: one worker-thread hop per event instead of one per step."""
        for h in self.handlers:
            h(ev)
        events.finish(ev.id)

    async def _dispatch_batch(self, limit: int) -> int:
        batch = await asyncio.to_thread(events.claim, limit, self.clock())
        plain = not any(inspect.iscoroutinefunction(h) for h in self.handlers)
        for ev in batch:
            try:
                if plain:
                    await asyncio.wait_for(asyncio.to_thread(self._chain, ev),
                                           timeout=HANDLER_TIMEOUT * max(1, len(self.handlers)))
                    self.stats["handled"] += 1
                    continue
                for h in self.handlers:
                    r = await asyncio.wait_for(asyncio.to_thread(h, ev), timeout=HANDLER_TIMEOUT)
                    if asyncio.iscoroutine(r):
                        await asyncio.wait_for(r, timeout=HANDLER_TIMEOUT)
            except Exception as e:
                self.stats["handler_errors"] += 1
                await asyncio.to_thread(events.fail, ev.id, f"{type(e).__name__}: {e}", self.clock(), self.rng)
                continue
            await asyncio.to_thread(events.finish, ev.id)
            self.stats["handled"] += 1
        return len(batch)

    # ------------------------------------------------------------ settings

    def set_interval(self, key: str, seconds: float) -> float:
        """The user's chosen gap for one source, never below that source's minimum. Returns what was saved."""
        d = next((x for x in self.sources() if x.key == key), None)
        if d is None:
            raise KeyError(key)
        value = max(float(d.src.min_interval), float(seconds))
        events.save_source_state(key, interval=value)
        return value


def _has_loop() -> bool:
    try:
        asyncio.get_running_loop()
        return True
    except RuntimeError:
        return False


MONITOR: Monitor | None = None
