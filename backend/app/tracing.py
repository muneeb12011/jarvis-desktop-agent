"""
Request tracing: one trace ID per request, with a span for every step (speech-to-text, model calls and their
provider attempts, tool calls, sandbox rehearsals, the independent checker, commits, text-to-speech).

Spec: docs/OBSERVABILITY.md. In short:

    trace  = everything Zuvo did for one request (typed, spoken, Talk, a job), keyed by a 32-hex trace_id
    span   = one step: name, kind, start/end, duration, outcome, error class, provider/model, tokens, cost,
             retries, a few redacted attributes; parent_id links it to the step that started it

Span states:  running --end(ok|error|cancelled)--> finished
              running --process died--> interrupted   (set by the store's recovery on the next start)
A finished span never changes again; end() on a finished span does nothing.

How the ID travels: a ContextVar holds the current span. asyncio tasks copy it automatically; work handed to a
thread pool or a thread must go through `bind(fn)`, which runs fn inside a copy of the caller's context. The HUD
gets the trace_id back from /stt and in the `reply` event, and passes it to /tts, so speech joins the request's
trace. Without it (an older HUD), a voice request adopts the last unclaimed STT trace from the last 20 seconds.

Invariants (tests/test_tracing.py):
- Tracing never raises into the caller and never changes what the caller returns or raises.
- Nothing secret is stored: string attributes go through security.redact plus e-mail/number masking, and the
  arguments that carry typed text or file content are stored as "[N chars]" only. Prompts, model replies, tool
  output and screenshots are never stored (only their sizes).
- A span is written when it starts (outcome "running") and again when it ends, so a crash leaves a visible
  "interrupted" span instead of a silent gap. A child is always queued after its parent.
- Feature flag: JARVIS_TRACE / settings "trace_mode" = on (default) | off. Off: IDs still flow (cheap), nothing is
  stored and the detectors are idle. Rollback: switch it off; the code paths are then no-ops.

Costs are estimates from the PRICES table (USD per million tokens); an unknown model gets cost None, never a guess.
"""

from __future__ import annotations

import contextvars
import functools
import logging
import os
import re
import threading
import time
import uuid
from collections import deque
from collections.abc import Callable
from typing import Any

from . import config, security

logger = logging.getLogger(__name__)

KINDS = (
    "request", "stt", "plan", "model", "model_attempt", "tool", "sandbox", "approval", "verify", "commit", "tts", "job",
)
OUTCOMES = ("running", "ok", "error", "cancelled", "interrupted")
SOURCES = ("hud", "voice", "talk", "phone", "job", "api", "team", "bench", "system")
TRACE_ID = re.compile(r"^[0-9a-f]{32}$")

MAX_ATTRS = 24
MAX_ATTR_CHARS = 200
MAX_TITLE_CHARS = 120
MAX_ERROR_CHARS = 300
STT_ADOPT_SECONDS = 20.0
REPLY_ADOPT_SECONDS = 90.0

# Arguments that hold what you type, paste or write. Only their length is kept (same list as the action log, plus a
# few more names tools use for free text).
NEVER_STORED = frozenset(
    {
        "text", "content", "new_text", "old_text", "password", "value", "body", "message", "prompt", "reply",
        "query_text", "rows", "data", "html", "script", "code", "clipboard", "secret", "token", "api_key", "key",
    }
)

# USD per million tokens (input, output), matched by model-id prefix, longest prefix first. Estimates from the
# providers' public price pages (late 2026); free/local models are 0. Anything not listed gets cost None.
PRICES: dict[str, tuple[float, float]] = {
    "gemini-2.5-flash-lite": (0.10, 0.40),
    "gemini-2.5-flash": (0.30, 2.50),
    "gemini-2.5-pro": (1.25, 10.0),
    "gemini-2.0-flash": (0.10, 0.40),
    "gemini-3-flash": (0.50, 3.00),
    "gemini-3-pro": (2.00, 12.0),
    "claude-haiku-4": (1.00, 5.00),
    "claude-sonnet-4": (3.00, 15.0),
    "claude-opus-4": (15.0, 75.0),
    "claude-3-5-haiku": (0.80, 4.00),
    "gpt-4o-mini": (0.15, 0.60),
    "gpt-4o": (2.50, 10.0),
    "gpt-4.1-mini": (0.40, 1.60),
    "gpt-4.1": (2.00, 8.00),
    "deepseek-chat": (0.27, 1.10),
    "llama-3.3-70b": (0.59, 0.79),
    "llama-3.1-8b": (0.05, 0.08),
}
FREE_PROVIDERS = frozenset({"ollama"})

_EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
_LONG_NUMBER = re.compile(r"(?<![\w.])\+?\d[\d \-]{7,}\d(?![\w.])")  # phone, card and account numbers
_SAID_SECRET = re.compile(
    r"(?i)\b(password|passcode|passphrase|pin|otp|one[- ]time code|security code|cvv|cvc)(\s*(?:is|was|=|:)\s*)(\S+)"
)
_USER_DIR = re.compile(r"(?i)([a-z]:\\users\\|/home/|/users/)([^\\/\s]+)")


# ------------------------------------------------------------------ flag


def enabled() -> bool:
    mode = str(getattr(config, "TRACE_MODE", "") or config._get("JARVIS_TRACE", "on")).strip().lower()
    return mode not in ("off", "0", "false", "no")



# ------------------------------------------------------------------ redaction


def redact_text(text: Any, limit: int = MAX_ATTR_CHARS) -> str:
    """Secrets, e-mail addresses, long numbers and the Windows user name are masked; then shortened."""
    s = "" if text is None else str(text)
    if not s:
        return s
    try:
        s = security.redact(s)
    except Exception:
        s = "[unredactable]"
    s = _SAID_SECRET.sub(lambda m: m.group(1) + m.group(2) + "[redacted]", s)
    s = _EMAIL.sub("[email]", s)
    s = _LONG_NUMBER.sub("[number]", s)
    s = _USER_DIR.sub(lambda m: m.group(1) + "[user]", s)
    if len(s) > limit:
        s = s[: max(0, limit - 1)] + "…"
    return s


def redact_args(args: dict | None) -> dict:
    out: dict[str, Any] = {}
    for k, v in list((args or {}).items())[:MAX_ATTRS]:
        key = str(k)[:40]
        if key.lower() in NEVER_STORED:
            out[key] = f"[{len(str(v))} chars]"
        elif isinstance(v, bool | int | float) or v is None:
            out[key] = v
        else:
            out[key] = redact_text(v)
    return out


def _clean_attr(key: str, v: Any) -> Any:
    if key.lower() in NEVER_STORED:
        return f"[{len(str(v))} chars]"
    if isinstance(v, bool | int | float) or v is None:
        return v
    return redact_text(v)


# ------------------------------------------------------------------ cost


def price_for(provider: str, model: str) -> tuple[float, float] | None:
    if (provider or "").lower() in FREE_PROVIDERS:
        return (0.0, 0.0)
    m = (model or "").lower().split("/")[-1]
    if m.endswith(":free"):
        return (0.0, 0.0)
    for prefix in sorted(PRICES, key=len, reverse=True):
        if m.startswith(prefix):
            return PRICES[prefix]
    return None


def estimate_cost(provider: str, model: str, tokens_in: int | None, tokens_out: int | None) -> float | None:
    price = price_for(provider, model)
    if price is None or (tokens_in is None and tokens_out is None):
        return None
    return round(((tokens_in or 0) * price[0] + (tokens_out or 0) * price[1]) / 1_000_000, 6)


# ------------------------------------------------------------------ spans


def new_trace_id() -> str:
    return uuid.uuid4().hex


def valid_trace_id(value: Any) -> str | None:
    return value if isinstance(value, str) and TRACE_ID.match(value) else None


class Span:
    """A step in progress. Mutate it only through its methods; they never raise."""

    __slots__ = (
        "span_id", "trace_id", "parent_id", "name", "kind", "start", "end", "outcome", "error_class", "error",
        "provider", "model", "tokens_in", "tokens_out", "cost_usd", "retries", "attrs", "source", "title", "_t0",
        "_lock", "_root", "lazy",
    )

    def __init__(self, name: str, kind: str, trace_id: str, parent_id: str | None, source: str = "", title: str = "") -> None:
        self.span_id = uuid.uuid4().hex[:16]
        self.trace_id = trace_id
        self.parent_id = parent_id
        self.name = redact_text(name, 80) or kind
        self.kind = kind if kind in KINDS else "plan"
        self.start = time.time()
        self._t0 = time.perf_counter()
        self.end: float | None = None
        self.outcome = "running"
        self.error_class: str | None = None
        self.error: str | None = None
        self.provider = ""
        self.model = ""
        self.tokens_in: int | None = None
        self.tokens_out: int | None = None
        self.cost_usd: float | None = None
        self.retries = 0
        self.attrs: dict[str, Any] = {}
        self.source = source if source in SOURCES else ""
        self.title = redact_text(title, MAX_TITLE_CHARS) if title else ""
        self._lock = threading.Lock()
        self._root = parent_id is None
        self.lazy = False  # see span(lazy=True)

    @property
    def finished(self) -> bool:
        return self.outcome != "running"

    def set(self, **attrs: Any) -> Span:
        try:
            with self._lock:
                if self.finished:
                    return self
                for k, v in attrs.items():
                    if k == "provider":
                        self.provider = redact_text(v, 40)
                    elif k == "model":
                        self.model = redact_text(v, 80)
                    elif len(self.attrs) < MAX_ATTRS or k in self.attrs:
                        self.attrs[str(k)[:40]] = _clean_attr(str(k), v)
        except Exception:
            logger.debug("span.set failed", exc_info=True)
        return self

    def usage(self, provider: str, model: str, tokens_in: int | None, tokens_out: int | None) -> None:
        try:
            with self._lock:
                if self.finished:
                    return
                self.provider = redact_text(provider, 40) or self.provider
                self.model = redact_text(model, 80) or self.model
                if tokens_in is not None:
                    self.tokens_in = (self.tokens_in or 0) + max(0, int(tokens_in))
                if tokens_out is not None:
                    self.tokens_out = (self.tokens_out or 0) + max(0, int(tokens_out))
                self.cost_usd = estimate_cost(self.provider, self.model, self.tokens_in, self.tokens_out)
        except Exception:
            logger.debug("span.usage failed", exc_info=True)

    def set_kind(self, kind: str) -> None:
        if kind in KINDS and not self.finished:
            self.kind = kind

    def retry(self, reason: str = "") -> None:
        try:
            with self._lock:
                if not self.finished:
                    self.retries += 1
                    if reason:
                        self.attrs["last_retry"] = redact_text(reason, 120)
        except Exception:
            pass

    def fail(self, error_class: str, detail: Any = "") -> None:
        """Mark this step as failed without raising (a tool that returned ok=False, a refused action)."""
        try:
            with self._lock:
                if not self.finished:
                    self.error_class = re.sub(r"[^A-Za-z0-9_.]", "", str(error_class))[:80] or "Error"
                    self.error = redact_text(detail, MAX_ERROR_CHARS) if detail else None
        except Exception:
            pass

    def finish(self, outcome: str = "ok") -> None:
        """End the span. A span marked with fail() ends as an error. Safe to call twice (the second does nothing)."""
        try:
            with self._lock:
                if self.finished:
                    return
                if outcome == "ok" and self.error_class:
                    outcome = "error"
                self.outcome = outcome if outcome in OUTCOMES and outcome != "running" else "error"
                self.end = time.time()
        except Exception:
            return
        _emit_end(self)

    def duration_ms(self) -> float | None:
        if self.end is None:
            return None
        return round((self.end - self.start) * 1000, 1)

    def as_dict(self) -> dict:
        return {
            "span_id": self.span_id,
            "trace_id": self.trace_id,
            "parent_id": self.parent_id,
            "name": self.name,
            "kind": self.kind,
            "start": round(self.start, 4),
            "end": round(self.end, 4) if self.end is not None else None,
            "duration_ms": self.duration_ms(),
            "outcome": self.outcome,
            "error_class": self.error_class,
            "error": self.error,
            "provider": self.provider,
            "model": self.model,
            "tokens_in": self.tokens_in,
            "tokens_out": self.tokens_out,
            "cost_usd": self.cost_usd,
            "retries": self.retries,
            "attrs": dict(self.attrs),
            "pid": os.getpid(),
        }


_current: contextvars.ContextVar[Span | None] = contextvars.ContextVar("jarvis_span", default=None)


def current() -> Span | None:
    return _current.get()


def current_trace_id() -> str | None:
    s = _current.get()
    return s.trace_id if s is not None else None


class _SpanScope:
    """`with span(...) as s:` (sync or inside a coroutine). Exceptions pass through unchanged."""

    __slots__ = ("_args", "_span", "_token")

    def __init__(self, args: tuple) -> None:
        self._args = args
        self._span: Span | None = None
        self._token = None

    def __enter__(self) -> Span:
        name, kind, trace_id, source, title, lazy, attrs = self._args
        parent = _current.get()
        tid = valid_trace_id(trace_id)
        if tid is None:
            tid = parent.trace_id if parent is not None else new_trace_id()
        parent_id = parent.span_id if (parent is not None and parent.trace_id == tid) else None
        s = Span(name, kind, tid, parent_id, source=source, title=title)
        s.lazy = bool(lazy) and parent_id is None
        if attrs:
            s.set(**attrs)
        self._span = s
        self._token = _current.set(s)
        if not s.lazy:
            _emit_start(s)
        return s

    def __exit__(self, exc_type, exc, tb) -> bool:
        s = self._span
        try:
            if self._token is not None:
                _current.reset(self._token)
        except ValueError:  # exited in another context (should not happen); keep going
            pass
        if s is not None:
            if exc_type is None:
                s.finish("ok")
            else:
                import asyncio

                if issubclass(exc_type, asyncio.CancelledError):
                    s.finish("cancelled")
                elif issubclass(exc_type, KeyboardInterrupt | SystemExit):
                    s.fail(exc_type.__name__)
                    s.finish("interrupted")
                else:
                    if not s.error_class:  # a more specific class set inside the block wins
                        s.fail(exc_type.__name__, exc)
                    s.finish("error")
        return False  # never swallow


def span(
    name: str,
    kind: str = "plan",
    *,
    trace_id: str | None = None,
    source: str = "",
    title: str = "",
    lazy: bool = False,
    **attrs: Any,
) -> _SpanScope:
    """A step. Nested inside the current span (same trace) unless `trace_id` names a different trace.

    `lazy` (top-level speech-to-text of background listening only): nothing is written while it runs. If it fails
    it is saved like any span; if it works it is held in memory and saved only when a request adopts it
    (adopt_stt), so wake-word listening to a room doesn't fill the Trace view with clips nobody asked about."""
    return _SpanScope((name, kind, trace_id, source, title, lazy, attrs))


def bind(fn: Callable) -> Callable:
    """`fn`, run inside a copy of the caller's context: for run_in_executor, threads and thread pools."""
    ctx = contextvars.copy_context()

    @functools.wraps(fn)
    def run(*a: Any, **kw: Any) -> Any:
        return ctx.run(fn, *a, **kw)

    return run


def record_usage(provider: str, model: str, usage: dict | None) -> None:
    """Token counts for the current span (a provider attempt). Missing counts stay None."""
    s = _current.get()
    if s is None or not usage:
        return
    s.usage(provider, model, usage.get("in"), usage.get("out"))


def note_retry(reason: str = "") -> None:
    s = _current.get()
    if s is not None:
        s.retry(reason)


# ------------------------------------------------------------------ voice turns (STT -> request -> TTS)

_handoff_lock = threading.Lock()
_last_stt: dict[str, Any] = {"id": None, "at": 0.0}
_last_reply: dict[str, Any] = {"id": None, "at": 0.0}
_held: dict[str, Any] = {"id": None, "span": None}  # the last lazy STT span, saved only if a request adopts it


def stt_done(trace_id: str) -> None:
    with _handoff_lock:
        _last_stt.update(id=trace_id, at=time.monotonic())


def adopt_stt() -> str | None:
    """The trace a voice request should join: the last STT trace, if it is fresh and nobody took it yet."""
    with _handoff_lock:
        tid, at = _last_stt["id"], _last_stt["at"]
        _last_stt.update(id=None, at=0.0)
        held = _held["span"] if _held["id"] == tid else None
        _held.update(id=None, span=None)
    if not tid or time.monotonic() - at > STT_ADOPT_SECONDS:
        return None
    if held is not None:
        _write_held(held)
    return tid


def claim_stt(trace_id: str | None) -> str | None:
    """The HUD named the STT trace a voice chat came from: save that STT step if it was held, and use it."""
    tid = valid_trace_id(trace_id)
    if tid is None:
        return None
    with _handoff_lock:
        held = _held["span"] if _held["id"] == tid else None
        if held is not None:
            _held.update(id=None, span=None)
        if _last_stt["id"] == tid:
            _last_stt.update(id=None, at=0.0)
    if held is not None:
        _write_held(held)
    return tid


def _write_held(held: tuple) -> None:
    d, source, title = held
    try:
        st = store()
        if st is not None:
            st.put_span(d, source=source, title=title, root_end=True)
    except Exception:
        logger.debug("held span write failed", exc_info=True)
    for fn in list(_end_listeners):
        try:
            fn(d)
        except Exception:
            pass


def reply_sent(trace_id: str | None) -> None:
    if trace_id:
        with _handoff_lock:
            _last_reply.update(id=trace_id, at=time.monotonic())


def reply_trace() -> str | None:
    """The trace speech without an explicit trace_id belongs to: the last reply, if recent."""
    with _handoff_lock:
        tid, at = _last_reply["id"], _last_reply["at"]
    return tid if tid and time.monotonic() - at <= REPLY_ADOPT_SECONDS else None


# ------------------------------------------------------------------ metrics (in memory, since start)

_mlock = threading.Lock()
_counts: dict[str, int] = {}
_durations: dict[str, deque] = {}


def _metric(span: Span) -> None:
    try:
        with _mlock:
            key = f"{span.kind}.{span.outcome}"
            _counts[key] = _counts.get(key, 0) + 1
            d = span.duration_ms()
            if d is not None:
                _durations.setdefault(span.kind, deque(maxlen=500)).append(d)
    except Exception:
        pass


def _pct(values: list[float], p: float) -> float | None:
    if not values:
        return None
    vs = sorted(values)
    i = min(len(vs) - 1, max(0, int(round(p * (len(vs) - 1)))))
    return round(vs[i], 1)


def metrics() -> dict:
    with _mlock:
        counts = dict(_counts)
        lat = {k: {"n": len(v), "p50_ms": _pct(list(v), 0.5), "p95_ms": _pct(list(v), 0.95)} for k, v in _durations.items()}
    out = {"enabled": enabled(), "spans": counts, "latency": lat}
    st = _store_if_open()
    if st is not None:
        out["store"] = st.status()
    return out


def reset_metrics() -> None:
    with _mlock:
        _counts.clear()
        _durations.clear()


# ------------------------------------------------------------------ store hookup

_store_lock = threading.Lock()
_store = None
_store_path_override = None
_store_retry_at = [0.0]
_end_listeners: list[Callable[[dict], None]] = []


def _store_path():
    return _store_path_override or (config.DATA_DIR / "traces.db")


def store():
    """The trace store (opened on first use). None when tracing is off or the store can't open."""
    global _store
    if not enabled():
        return None
    if _store is not None:
        return _store
    if time.monotonic() < _store_retry_at[0]:
        return None  # it failed to open a moment ago: don't retry on every span
    with _store_lock:
        if _store is None:
            try:
                from .trace_store import TraceStore

                _store = TraceStore(_store_path())
            except Exception as e:
                _store_retry_at[0] = time.monotonic() + 60
                logger.warning("Trace store unavailable (%s); tracing continues without saving. Retrying in 60 s.", e)
                return None
    return _store


def _store_if_open():
    return _store


def use_store_path(path) -> None:
    """Point tracing at another database (tests). Closes the current one."""
    global _store, _store_path_override
    with _store_lock:
        if _store is not None:
            try:
                _store.close()
            except Exception:
                pass
        _store = None
        _store_path_override = path
        _store_retry_at[0] = 0.0


def on_span_end(fn: Callable[[dict], None]) -> None:
    """Call fn(span_dict) whenever a span ends (the detectors). fn must be quick and must not raise."""
    if fn not in _end_listeners:
        _end_listeners.append(fn)


def _emit_start(s: Span) -> None:
    if not enabled():
        return
    try:
        st = store()
        if st is not None:
            st.put_span(s.as_dict(), source=s.source, title=s.title)
    except Exception:
        logger.debug("trace start write failed", exc_info=True)


def _emit_end(s: Span) -> None:
    if not enabled():
        return
    d = s.as_dict()
    if s.lazy and s.outcome == "ok":
        with _handoff_lock:
            _held.update(id=s.trace_id, span=(d, s.source, s.title))
        return
    _metric(s)
    try:
        st = store()
        if st is not None:
            st.put_span(d, source=s.source, title=s.title, root_end=s._root)
    except Exception:
        logger.debug("trace end write failed", exc_info=True)
    for fn in list(_end_listeners):
        try:
            fn(d)
        except Exception:
            logger.debug("span listener failed", exc_info=True)


def set_title(title: str) -> None:
    """Give the current trace a readable title (the request, redacted and shortened)."""
    s = _current.get()
    if s is None or not enabled():
        return
    st = store()
    if st is not None:
        st.put_title(s.trace_id, redact_text(title, MAX_TITLE_CHARS))
