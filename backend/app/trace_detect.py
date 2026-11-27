"""
Detectors that watch spans as they end and raise an alert in the HUD when something is going wrong.

    slow_step         a step took longer than its limit (SLOW_MS by kind), or over 3x its own recent p95
                      (once there are 20+ samples and it took over 2 s)
    repeated_failure  the same step failed with the same error class 3+ times in 10 minutes
    provider_flapping a model provider switched between working and failing 4+ times in 10 minutes

Each alert has a key (detector + what it is about) and a cooldown, so one bad provider can't flood the HUD: the
same key alerts again only after COOLDOWN_SECONDS. State is in memory (it restarts with Zuvo, by design: a
restart is a clean slate); alerts are also saved in the trace store so the Trace view can list them.

Feature flag: these run only while tracing is on (tracing.enabled()). JARVIS_TRACE_ALERTS=off keeps tracing but
silences the alerts. Listener errors are swallowed: an alert can never break the request that triggered it.
"""

from __future__ import annotations

import logging
import threading
import time
import uuid
from collections import deque
from collections.abc import Callable

from . import config, tracing

logger = logging.getLogger(__name__)

WINDOW_SECONDS = 600
COOLDOWN_SECONDS = 900
FAIL_THRESHOLD = 3
FLAP_THRESHOLD = 4
RELATIVE_FACTOR = 3.0
RELATIVE_MIN_SAMPLES = 20
RELATIVE_MIN_MS = 2000

# Absolute limits in milliseconds. A request includes waiting for your approval, so it gets the longest.
SLOW_MS = {
    "stt": 8000,
    "model": 30000,
    "model_attempt": 25000,
    "tool": 45000,
    "sandbox": 60000,
    "verify": 90000,
    "commit": 30000,
    "tts": 6000,
    "plan": 30000,
}
_NO_SLOW = {"request", "job", "approval"}  # whole requests wait for people; their steps are what get judged

_lock = threading.Lock()
_failures: dict[tuple[str, str], deque] = {}
_provider_seq: dict[str, deque] = {}
_samples: dict[str, deque] = {}
_last_alert: dict[str, float] = {}
_recent: deque = deque(maxlen=50)
_listeners: list[Callable[[dict], None]] = []


def alerts_on() -> bool:
    return config._get("JARVIS_TRACE_ALERTS", "on").strip().lower() not in ("off", "0", "false", "no")


def add_listener(fn: Callable[[dict], None]) -> None:
    if fn not in _listeners:
        _listeners.append(fn)


def remove_listener(fn: Callable[[dict], None]) -> None:
    if fn in _listeners:
        _listeners.remove(fn)


def recent() -> list[dict]:
    with _lock:
        return list(_recent)[::-1]


def reset() -> None:
    with _lock:
        _failures.clear()
        _provider_seq.clear()
        _samples.clear()
        _last_alert.clear()
        _recent.clear()


def _raise(kind: str, key: str, severity: str, title: str, detail: str, trace_id: str | None, now: float) -> dict | None:
    if now - _last_alert.get(key, -1e18) < COOLDOWN_SECONDS:
        return None
    _last_alert[key] = now
    a = {
        "id": uuid.uuid4().hex[:12],
        "at": round(time.time(), 3),
        "kind": kind,
        "severity": severity,
        "title": tracing.redact_text(title, 120),
        "detail": tracing.redact_text(detail, 300),
        "trace_id": trace_id,
        "key": key,
    }
    _recent.append(a)
    return a


def observe(span: dict, now: float | None = None) -> list[dict]:
    """Look at one finished span. Returns the alerts it raised (already sent to the listeners)."""
    if not alerts_on():
        return []
    now = time.monotonic() if now is None else now
    raised: list[dict] = []
    kind, name = span.get("kind", ""), span.get("name", "")
    outcome, dur = span.get("outcome"), span.get("duration_ms")
    if dur is not None:
        # Time spent waiting for your approval is not the step being slow.
        wait = (span.get("attrs") or {}).get("wait_ms")
        if isinstance(wait, int | float) and wait > 0:
            dur = max(0.0, dur - wait)
    tid = span.get("trace_id")
    with _lock:
        # slow step
        if dur is not None and outcome in ("ok", "error") and kind not in _NO_SLOW:
            limit = SLOW_MS.get(kind)
            samples = _samples.setdefault(f"{kind}:{name}", deque(maxlen=200))
            rel = None
            if len(samples) >= RELATIVE_MIN_SAMPLES:
                vs = sorted(samples)
                p95 = vs[int(0.95 * (len(vs) - 1))]
                if dur > max(RELATIVE_MIN_MS, RELATIVE_FACTOR * p95):
                    rel = p95
            samples.append(dur)
            if (limit is not None and dur > limit) or rel is not None:
                why = f"over its {limit / 1000:.0f}s limit" if (limit is not None and dur > limit) else f"usually under {rel / 1000:.1f}s"
                a = _raise(
                    "slow_step", f"slow:{kind}:{name}", "info",
                    f"Slow step: {name} took {dur / 1000:.1f}s",
                    f"{kind} step {why}." + (f" Provider {span.get('provider')}." if span.get("provider") else ""),
                    tid, now,
                )
                if a:
                    raised.append(a)
        # repeated failure
        if outcome == "error":
            ec = span.get("error_class") or "Error"
            q = _failures.setdefault((f"{kind}:{name}", ec), deque(maxlen=50))
            q.append(now)
            while q and now - q[0] > WINDOW_SECONDS:
                q.popleft()
            if len(q) >= FAIL_THRESHOLD:
                a = _raise(
                    "repeated_failure", f"fail:{kind}:{name}:{ec}", "warn",
                    f"{name} keeps failing ({ec})",
                    f"{len(q)} failures in the last {WINDOW_SECONDS // 60} minutes. Last: {span.get('error') or ec}",
                    tid, now,
                )
                if a:
                    raised.append(a)
        # provider flapping
        if kind == "model_attempt" and span.get("provider") and outcome in ("ok", "error"):
            p = span["provider"]
            seq = _provider_seq.setdefault(p, deque(maxlen=100))
            seq.append((now, outcome == "ok"))
            while seq and now - seq[0][0] > WINDOW_SECONDS:
                seq.popleft()
            flips = sum(1 for a, b in zip(seq, list(seq)[1:]) if a[1] != b[1])
            if flips >= FLAP_THRESHOLD:
                a = _raise(
                    "provider_flapping", f"flap:{p}", "warn",
                    f"{p} is unreliable right now",
                    f"It switched between working and failing {flips} times in {WINDOW_SECONDS // 60} minutes. "
                    "Zuvo keeps falling back to the next brain; consider moving it down in Settings > Brain.",
                    tid, now,
                )
                if a:
                    raised.append(a)
    for a in raised:
        st = tracing.store()
        if st is not None:
            st.put_alert(a)
        for fn in list(_listeners):
            try:
                fn(a)
            except Exception:
                logger.debug("alert listener failed", exc_info=True)
    return raised


tracing.on_span_end(observe)
