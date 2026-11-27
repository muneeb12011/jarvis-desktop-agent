"""Background tasks are kept alive, logged on failure, and supervised loops restart after a crash."""

import asyncio
import logging

from app import tasks


def test_spawn_logs_failures_and_releases_the_task(caplog):
    async def boom():
        raise ValueError("bad")

    async def main():
        t = tasks.spawn(boom(), name="boom")
        assert tasks.live_count() >= 1
        await asyncio.sleep(0)
        await asyncio.sleep(0)
        return t

    with caplog.at_level(logging.ERROR, logger="app.tasks"):
        t = asyncio.run(main())
    assert t.done()
    assert any("boom" in r.getMessage() for r in caplog.records)


def test_disconnects_are_not_reported(caplog):
    class WebSocketDisconnect(Exception):
        pass

    async def gone():
        raise WebSocketDisconnect()

    async def main():
        tasks.spawn(gone(), name="ws")
        await asyncio.sleep(0)
        await asyncio.sleep(0)

    with caplog.at_level(logging.ERROR, logger="app.tasks"):
        asyncio.run(main())
    assert not caplog.records


def test_supervised_loop_restarts_with_backoff_then_finishes():
    runs = []
    waits = []

    async def flaky():
        runs.append(1)
        if len(runs) < 3:
            raise RuntimeError("crash")

    async def fake_sleep(s):
        waits.append(s)

    async def main():
        t = tasks.supervise("flaky", flaky, first_delay=1, sleep=fake_sleep)
        await asyncio.wait_for(t, 2)

    asyncio.run(main())
    assert len(runs) == 3
    assert waits == [1, 2]


def test_supervised_loop_stops_when_cancelled():
    async def forever():
        await asyncio.sleep(3600)

    async def main():
        t = tasks.supervise("forever", forever)
        await asyncio.sleep(0)
        t.cancel()
        try:
            await t
        except asyncio.CancelledError:
            return True
        return False

    assert asyncio.run(main())


def test_backoff_caps():
    assert tasks.backoff(1) == 5
    assert tasks.backoff(2) == 10
    assert tasks.backoff(50) == 300


def test_loop_guard_swallows_connection_resets_only():
    seen = []

    async def main():
        loop = asyncio.get_running_loop()
        loop.set_exception_handler(lambda _l, ctx: seen.append(ctx.get("exception")))
        tasks.install_loop_guard(loop)
        loop.call_exception_handler({"message": "x", "exception": ConnectionResetError(10054, "reset")})
        loop.call_exception_handler({"message": "y", "exception": KeyError("real")})

    asyncio.run(main())
    assert len(seen) == 1 and isinstance(seen[0], KeyError)
