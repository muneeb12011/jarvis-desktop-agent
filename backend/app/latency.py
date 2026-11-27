"""
Voice latency stopwatch.

Streaming voice is only worth building if we know where the time goes today, so this records
one line per spoken turn: how long each stage took, from the moment you stop talking.

Stages, in the order they happen (any may be missing, e.g. a typed message has no stt):
  stt_start   audio reached the backend
  stt_done    text came back from speech-to-text
  text_in     the words reached the agent
  reply       the agent finished its reply (models are not streamed yet, so this is the whole wait)
  tts_start   the HUD asked for speech
  tts_first   the first audio bytes came back
  tts_done    all audio came back

One turn at a time (Zuvo serves one person). A new stt_start, or a second text_in, starts a fresh turn.
In Talk mode, `reply` means the first sentence is ready and only the first spoken piece is timed.
The last turns are kept in memory and logged as e.g.
    voice turn: stt 820ms | think 2400ms | tts first 610ms | total to first sound 3830ms
Read them in %APPDATA%\\Jarvis\\logs\\console.log, or from GET /latency once that is wired in.
"""

from __future__ import annotations

import logging
import threading
import time
from collections import deque

logger = logging.getLogger(__name__)

_ORDER = ("stt_start", "stt_done", "text_in", "reply", "tts_start", "tts_first", "tts_done")
_lock = threading.Lock()
_marks: dict[str, float] = {}
_recent: deque[dict] = deque(maxlen=30)


def mark(stage: str, now: float | None = None) -> None:
    """Record that `stage` just happened. Unknown stages are ignored."""
    if stage not in _ORDER:
        return
    t = time.perf_counter() if now is None else now
    with _lock:
        if stage == "stt_start" or (stage == "text_in" and "text_in" in _marks):
            _marks.clear()  # a new turn begins
        if stage in ("tts_start", "tts_first") and stage in _marks:
            return  # a reply spoken in several pieces: only the first piece counts
        _marks[stage] = t
        if stage in ("tts_first", "tts_done") and "tts_start" in _marks:
            _finish_locked(stage)


def _ms(a: str, b: str) -> int | None:
    if a in _marks and b in _marks and _marks[b] >= _marks[a]:
        return round((_marks[b] - _marks[a]) * 1000)
    return None


def _finish_locked(stage: str) -> None:
    if stage == "tts_done" and "tts_first" in _marks and _recent and _recent[-1].get("_open"):
        _recent[-1]["tts_total_ms"] = _ms("tts_start", "tts_done")
        _recent[-1].pop("_open", None)
        return
    if stage != "tts_first":
        return
    turn = {
        "stt_ms": _ms("stt_start", "stt_done"),
        "think_ms": _ms("text_in", "reply"),
        "gap_ms": _ms("reply", "tts_start"),
        "tts_first_ms": _ms("tts_start", "tts_first"),
        "to_first_sound_ms": _ms("stt_start", "tts_first") or _ms("text_in", "tts_first"),
        "_open": True,
    }
    _recent.append(turn)
    parts = [
        f"{label} {turn[key]}ms"
        for label, key in (
            ("stt", "stt_ms"),
            ("think", "think_ms"),
            ("hud gap", "gap_ms"),
            ("tts first", "tts_first_ms"),
        )
        if turn[key] is not None
    ]
    if turn["to_first_sound_ms"] is not None:
        parts.append(f"total to first sound {turn['to_first_sound_ms']}ms")
    logger.info("voice turn: %s", " | ".join(parts))


def recent() -> list[dict]:
    """The last turns, newest last, as plain dicts (for the /latency endpoint)."""
    with _lock:
        return [{k: v for k, v in t.items() if not k.startswith("_")} for t in _recent]


def reset() -> None:
    with _lock:
        _marks.clear()
        _recent.clear()
