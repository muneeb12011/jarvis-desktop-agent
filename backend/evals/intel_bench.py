"""
Intelligence benchmark (Phase 8). Runs against a throwaway data folder with fake sources: no network, no accounts.

    python -m evals.intel_bench            # from the backend folder
    python -m evals.intel_bench --quick    # smaller numbers, a few seconds

Measures the event store (store one by one vs in one transaction, duplicates, claim/finish), alert decisions with
rules, the meeting-time parser, and full monitor rounds with many sources (store -> alert -> correlate). Prints a
table and writes logs/intel_bench.json.
"""

from __future__ import annotations

import argparse
import asyncio
import datetime as dt
import json
import random
import statistics
import sys
import tempfile
import time
from pathlib import Path

from app import alerts, config, correlate, events, monitor
from app.connectors.base import EventSource, PollResult


def _timed(fn, *a, **k) -> tuple[float, object]:
    t = time.perf_counter()
    r = fn(*a, **k)
    return time.perf_counter() - t, r


def _evs(n: int, tag: str) -> list[events.Event]:
    return [events.normalize("test:bench", "workflow.failure", title=f"{tag} CI failed #{i}", content="x" * 200,
                             external_id=f"{tag}-{i}", priority=random.choice([0, 1, 2, 2, 3])) for i in range(n)]


def bench_store(n: int) -> dict:
    one = _evs(n, "one")
    t_one, _ = _timed(lambda: [events.add(e) for e in one])
    many = _evs(n, "many")
    t_many, _ = _timed(events.add_many, many)
    t_dup, stored = _timed(events.add_many, _evs(n, "many"))
    assert not any(stored), "duplicates were stored"
    t_claim, batch = _timed(events.claim, n)
    t_fin, _ = _timed(lambda: [events.finish(e.id, meta={"alert": "below"}) for e in batch])
    return {
        "events": n,
        "add_one_by_one_per_s": round(n / t_one),
        "add_many_per_s": round(n / t_many),
        "batch_speedup": round(t_one / t_many, 1),
        "duplicates_rejected_per_s": round(n / t_dup),
        "claim_ms": round(t_claim * 1000, 1),
        "finish_per_s": round(len(batch) / t_fin) if batch else 0,
    }


def bench_alerts(n: int, old_style: bool = False) -> dict:
    alerts.update({"rules": [{"source": f"svc{i}:*", "type": "x.*", "keywords": "deploy, prod", "action": "mute"}
                             for i in range(20)], "max_per_hour": 60, "quiet": {"on": False}})
    a = alerts.Alerter(None)
    real_settings = alerts.settings
    if old_style:
        alerts.settings = alerts.load  # re-read the file for every decision, as before
    evs = _evs(n, "al")
    for e in evs:
        e.title += " " + random.choice(["", "deploy", "prod outage", "docs"])
    t, decisions = _timed(lambda: [a.decide(e) for e in evs])
    lat = []
    for e in evs[:200]:
        t0 = time.perf_counter()
        a.decide(e)
        lat.append((time.perf_counter() - t0) * 1e6)
    kinds: dict[str, int] = {}
    for d, _p in decisions:
        kinds[d] = kinds.get(d, 0) + 1
    alerts.settings = real_settings
    return {"decisions_per_s": round(n / t), "p50_us": round(statistics.median(lat), 1),
            "p95_us": round(sorted(lat)[int(len(lat) * 0.95)], 1), "rules": 20, "decided": kinds}


def bench_parser(n: int) -> dict:
    base = dt.datetime(2026, 11, 28, 10, 0).astimezone()
    texts = ["Can we meet Tuesday at 3pm for 45 minutes?", "Lunch on Dec 3 at noon", "Quarterly numbers attached",
             "Call tomorrow 15:30?", "Newsletter: 10 tips " * 20]
    t, found = _timed(lambda: [correlate.find_meeting(texts[i % len(texts)], base) for i in range(n)])
    return {"emails_per_s": round(n / t), "found": sum(1 for f in found if f)}


def bench_monitor(n_sources: int, per_source: int, rounds: int = 3, old_style: bool = False) -> dict:
    """old_style: how Phase 5 worked (50 events handled per round, settings re-read for every decision)."""
    monitor._extra.clear()
    counter = {"n": 0}

    def make(i: int):
        def poll(cursor: dict) -> PollResult:
            counter["n"] += 1
            k = int(cursor.get("k", 0))
            return PollResult(events=[{"type": "feed.item", "title": f"src{i} item {k}-{j}", "external_id": f"{i}-{k}-{j}",
                                       "priority": 2 if j == 0 else 0} for j in range(per_source)], cursor={"k": k + 1})
        return poll

    for i in range(n_sources):
        monitor.register_source(f"test:s{i}", EventSource(f"s{i}", f"Source {i}", make(i), interval=60, min_interval=1))
    sent: list[dict] = []
    clock = [time.time()]
    al = alerts.Alerter(sent.append, clock=lambda: clock[0])
    corr = correlate.Correlator(clock=lambda: clock[0], conns=lambda cid: None)
    m = monitor.Monitor(handlers=[al.handle, corr.handle], clock=lambda: clock[0], rng=random.Random(1))
    if old_style:
        real = m.dispatch
        m.dispatch = lambda limit=50, budget=None: real(50, 0.0)  # type: ignore[method-assign]
    times, backlog = [], []

    async def go() -> float:
        for _ in range(rounds):
            t0 = time.perf_counter()
            await m.run_once()
            times.append(time.perf_counter() - t0)
            backlog.append(events.counts().get("new", 0))
            clock[0] += 61
        t0 = time.perf_counter()
        for _ in range(200):
            if not events.counts().get("new", 0):
                break
            await m.dispatch(500)
        return time.perf_counter() - t0

    t_drain = asyncio.run(go())
    monitor._extra.clear()
    total = n_sources * per_source * rounds
    return {"sources": n_sources, "events_per_round": n_sources * per_source, "round_s": [round(x, 2) for x in times],
            "waiting_after_each_round": backlog, "drain_s": round(t_drain, 2),
            "events_per_s": round(total / (sum(times) + t_drain)), "alerts_sent": len(sent), "polls": counter["n"],
            "stats": dict(m.stats)}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--quick", action="store_true")
    args = ap.parse_args(argv)
    n = 500 if args.quick else 3000
    random.seed(7)
    with tempfile.TemporaryDirectory() as tmp:
        config.DATA_DIR = Path(tmp)
        events.use_path(Path(tmp) / "events.db")
        out = {
            "store": bench_store(n),
            "alerts_before": bench_alerts(n, old_style=True),
            "alerts": bench_alerts(n),
            "parser": bench_parser(n),
            "monitor_before": (events.use_path(Path(tmp) / "m0.db"), bench_monitor(40 if args.quick else 200, 5, 3, True))[1],
            "monitor": (events.use_path(Path(tmp) / "m1.db"), bench_monitor(40 if args.quick else 200, 5, 3))[1],
        }
        events.use_path(None)
    for k, v in out.items():
        print(f"{k:15} {json.dumps(v)}")
    logs = Path(__file__).resolve().parents[1] / "logs"
    logs.mkdir(exist_ok=True)
    (logs / "intel_bench.json").write_text(json.dumps({"at": time.time(), **out}, indent=1), encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
