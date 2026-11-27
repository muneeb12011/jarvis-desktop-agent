"""
Native audio front end for spoken clips (optional).

Before a clip goes to speech-to-text, the Rust module `jarvis_audio` (native/jarvis_audio) removes background
noise and checks that the speech in it is near and loud like the user's own voice. Other people talking
further away are turned down, and a clip that holds only their voices is dropped, so it can't start a command.

Zuvo learns the user's speaking level from the clips it keeps (a slow running average, in memory).

If the module isn't installed (no Rust on this PC), or it fails, the clip passes through unchanged: the old path.
Dictation is never gated (you chose to speak). Settings: JARVIS_AUDIO_FRONT=0 off, JARVIS_NEAR_DB (default 14),
JARVIS_AUDIO_DENOISE=0 to gate without denoising.
"""

from __future__ import annotations

import io
import logging
import threading
import wave

from . import config

logger = logging.getLogger(__name__)

try:
    import jarvis_audio as _native  # built by setup-jarvis.bat when Rust is installed
except Exception:  # ImportError, or a broken build
    _native = None

_lock = threading.Lock()
_user_level: float | None = None  # learned speaking level, dBFS
_LEARN = 0.25  # weight of a new clip in the running average
_MAX_STEP = 6.0  # one clip moves the learned level at most this many dB
_announced = False


def available() -> bool:
    return _native is not None


def enabled() -> bool:
    return available() and config._get_bool("JARVIS_AUDIO_FRONT", True)


def status() -> str:
    if not available():
        return "python (native audio front end not built)"
    return "native" if enabled() else "native (off)"


def _near_db() -> float:
    try:
        return max(4.0, min(40.0, float(config._get("JARVIS_NEAR_DB", "14"))))
    except ValueError:
        return 14.0


def _learn(level: float) -> None:
    global _user_level
    with _lock:
        if _user_level is None:
            _user_level = level
            return
        target = _user_level + (level - _user_level) * _LEARN
        _user_level = max(_user_level - _MAX_STEP, min(_user_level + _MAX_STEP, target))


def reset_for_tests() -> None:
    global _user_level
    _user_level = None


def clean(wav_bytes: bytes, purpose: str = "") -> tuple[bytes, bool]:
    """Returns (audio to transcribe, heard). heard=False means only background sound or other voices: skip STT."""
    global _announced
    if purpose == "dictate" or not enabled():
        return wav_bytes, True
    try:
        with wave.open(io.BytesIO(wav_bytes)) as w:
            if w.getnchannels() != 1 or w.getsampwidth() != 2:
                return wav_bytes, True
            rate = w.getframerate()
            pcm = w.readframes(w.getnframes())
        out = _native.process(
            pcm,
            rate,
            _user_level,
            near_db=_near_db(),
            denoise=config._get_bool("JARVIS_AUDIO_DENOISE", True),
        )
    except Exception as e:
        logger.warning("Native audio front end failed (%s); using the clip as it is.", e)
        return wav_bytes, True
    if not _announced:
        _announced = True
        logger.info("Native audio front end active (noise removal + own-voice gate).")
    if not out["accepted"]:
        logger.info(
            "Ignored a clip: %s (speech %d ms, near %d ms, level %.0f dB, yours %s).",
            out["reason"],
            out["speech_ms"],
            out["near_ms"],
            out["speech_level_db"],
            "unknown" if _user_level is None else f"{_user_level:.0f} dB",
        )
        return b"", False
    _learn(float(out["level_db"]))
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(out["pcm"])
    return buf.getvalue(), True
