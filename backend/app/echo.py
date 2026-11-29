"""
Own-voice echo: words Zuvo (Nova) heard that are really its own reply coming back from the speakers.

On the PC, Talk mode kept answering things nobody said: the laptop's speakers play Nova's reply, the microphone
picks it up, speech-to-text writes it down, and it went in as if you had said it (or a "stop" inside her own sentence
stopped the task). Echo cancellation in the browser removes most of it, not all.

Every reply that is spoken is noted here (what was said and when). A transcript is an echo when most of its words,
in order, are in something Zuvo said in the last few seconds. Short transcripts need an exact match. Your own words
very rarely repeat Zuvo's sentence back word for word, so this keeps real speech.

JARVIS_ECHO_CHECK=off turns it off.
"""

from __future__ import annotations

import os
import re
import threading
import time
from collections import deque

WINDOW_S = 14.0  # how long after a sentence its echo can still arrive (TTS plays, STT finishes)
_WORD = re.compile(r"[0-9a-z؀-ۿ']+")
_lock = threading.Lock()
_said: deque = deque(maxlen=40)  # (time, words)


def enabled() -> bool:
    return os.environ.get("JARVIS_ECHO_CHECK", "on").lower() != "off" and os.environ.get("JARVIS_INTEL", "on") != "off"


def _words(text: str) -> list[str]:
    return _WORD.findall((text or "").lower().replace("’", "'"))


def note(text: str, now: float | None = None) -> None:
    """Zuvo is saying this out loud (a spoken reply, a Talk sentence)."""
    w = _words(text)
    if w:
        with _lock:
            _said.append((now if now is not None else time.time(), w))


def note_payload(payload: dict) -> None:
    """Called for everything sent to the HUD/phone: keeps what will be spoken."""
    try:
        kind = payload.get("type")
        if kind == "talk_chunk" and payload.get("text"):
            note(str(payload["text"]))
        elif kind == "reply" and payload.get("speak") and payload.get("text"):
            note(str(payload["text"]))
        elif kind == "narration" and payload.get("text"):
            note(str(payload["text"]))
    except Exception:
        pass


def _bigrams(w: list[str]) -> set[tuple[str, str]]:
    return {(a, b) for a, b in zip(w, w[1:], strict=False)}


def is_echo(heard: str, now: float | None = None) -> bool:
    """True when `heard` is most likely Zuvo's own recent words picked up by the microphone."""
    if not enabled():
        return False
    h = _words(heard)
    if not h:
        return False
    now = now if now is not None else time.time()
    with _lock:
        recent = [w for t, w in _said if now - t <= WINDOW_S]
    if not recent:
        return False
    hb = _bigrams(h)
    for said in recent:
        if len(h) <= 2:
            # One or two words: only an exact run inside a sentence just said ("okay", "stop" in "I'll stop here").
            joined = " " + " ".join(said) + " "
            if (" " + " ".join(h) + " ") in joined and len(said) >= len(h) + 1:
                return True
            continue
        sb = _bigrams(said)
        in_order = len(hb & sb) / max(1, len(hb))
        shared = sum(1 for x in h if x in set(said)) / len(h)
        if in_order >= 0.5 and shared >= 0.7:
            return True
    return False


def clear() -> None:
    with _lock:
        _said.clear()
