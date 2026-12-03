"""
Runtime settings you can change from the HUD's settings sheet (or by asking
Zuvo). Stored in memory.db so they survive restarts; .env stays the place
for keys and defaults.
"""

from __future__ import annotations

import json
import logging
import os
from pathlib import Path

from . import config, memory
from .platform_utils import IS_WINDOWS

logger = logging.getLogger(__name__)

VOICES = [
    {"id": "en-GB-RyanNeural", "label": "Ryan, British"},
    {"id": "en-GB-ThomasNeural", "label": "Thomas, British"},
    {"id": "en-US-GuyNeural", "label": "Guy, American"},
    {"id": "en-US-AndrewNeural", "label": "Andrew, American"},
    {"id": "en-AU-WilliamNeural", "label": "William, Australian"},
    {"id": "en-IN-PrabhatNeural", "label": "Prabhat, Indian"},
    {"id": "en-GB-SoniaNeural", "label": "Sonia, British"},
    {"id": "en-US-AriaNeural", "label": "Aria, American"},
]
RATES = {"slower": "-10%", "normal": "+0%", "brisk": "+8%", "fast": "+18%"}
CONFIRM_LEVELS = ("strict", "normal", "off")

# setting key -> config attribute
_MAP = {
    "tts_voice": "TTS_VOICE",
    "tts_rate": "TTS_RATE",
    "confirm_level": "CONFIRM_LEVEL",
    "user_title": "USER_TITLE",
    "city": "HOME_CITY",
    "user_name": "USER_NAME",
    "stt_words": "STT_WORDS",
    "proof_mode": "PROOF_MODE",
    "bench_nightly": "BENCH_NIGHTLY",
    "trace_mode": "TRACE_MODE",
    "background_mode": "BACKGROUND_MODE",
    "speed_router": "SPEED_ROUTER",
    "fast_model": "FAST_MODEL",
    "strong_model": "STRONG_MODEL",
    "text_first": "TEXT_FIRST",
}


def _stored() -> dict:
    try:
        return json.loads(memory.kv_get("settings", "{}") or "{}")
    except json.JSONDecodeError:
        return {}


def load() -> None:
    """Apply saved settings over the .env defaults. Called at startup."""
    for key, value in _stored().items():
        attr = _MAP.get(key)
        if attr and isinstance(value, str):
            setattr(config, attr, value)


def _hotpatch():
    from . import hotpatch

    return hotpatch


def current() -> dict:
    return {
        "tts_voice": config.TTS_VOICE,
        "tts_rate": config.TTS_RATE,
        "confirm_level": config.CONFIRM_LEVEL,
        "user_title": config.USER_TITLE,
        "city": config.HOME_CITY,
        "user_name": config.USER_NAME,
        "stt_words": getattr(config, "STT_WORDS", ""),
        "proof_mode": getattr(config, "PROOF_MODE", "auto"),
        "bench_nightly": getattr(config, "BENCH_NIGHTLY", "off"),
        "trace_mode": getattr(config, "TRACE_MODE", "on"),
        "background_mode": getattr(config, "BACKGROUND_MODE", "off"),
        "speed_router": getattr(config, "SPEED_ROUTER", "on"),
        "fast_model": getattr(config, "FAST_MODEL", ""),
        "strong_model": getattr(config, "STRONG_MODEL", ""),
        "text_first": getattr(config, "TEXT_FIRST", "on"),
        "startup": startup_enabled(),
        "hotpatch": _hotpatch().auto(),
        "hotpatch_info": _hotpatch().summary(),
        "voices": VOICES,
        "rates": RATES,
    }


def update(changes: dict) -> dict:
    stored = _stored()
    for key, value in changes.items():
        if key == "startup":
            set_startup(bool(value))
            continue
        if key == "hotpatch":
            _hotpatch().set_auto(bool(value))
            continue
        if key not in _MAP or not isinstance(value, str):
            continue
        value = value.strip()
        if key == "tts_voice" and value not in {v["id"] for v in VOICES}:
            continue
        if key == "tts_rate" and value not in RATES.values():
            continue
        if key == "confirm_level" and value not in CONFIRM_LEVELS:
            continue
        if key in ("trace_mode", "background_mode", "speed_router", "text_first") and value not in ("on", "off"):
            continue
        if key in ("fast_model", "strong_model"):
            value = value[:120]
            if value and not __import__("re").fullmatch(r"[A-Za-z0-9_.:/@\-]+", value):
                continue
        if key == "proof_mode" and value not in ("off", "auto", "always"):
            continue
        if key == "bench_nightly" and value != "off" and not __import__("re").fullmatch(r"([01]\d|2[0-3]):[0-5]\d", value):
            continue
        if key == "stt_words":
            value = value[:400]
        setattr(config, _MAP[key], value)
        stored[key] = value
    memory.kv_set("settings", json.dumps(stored))
    return current()


# ---------------------------------------------------------------- start with Windows


def _startup_file() -> Path | None:
    if not IS_WINDOWS:
        return None
    appdata = os.environ.get("APPDATA")
    if not appdata:
        return None
    return Path(appdata) / "Microsoft/Windows/Start Menu/Programs/Startup/Zuvo.vbs"


def _legacy_startup_file() -> Path | None:
    f = _startup_file()
    return f.with_name("Jarvis.vbs") if f else None


def startup_enabled() -> bool:
    f, old = _startup_file(), _legacy_startup_file()
    return bool((f and f.exists()) or (old and old.exists()))


def refresh_startup() -> None:
    """Called once at start. Up to 4.0.0-beta.1 the program was Jarvis.exe and the startup entry Jarvis.vbs; an
    update renames the program to Zuvo.exe, which left "Start with Windows" pointing at a file that is gone.
    If start-up is on, write the entry again for the program that is running now, under the Zuvo name."""
    try:
        old = _legacy_startup_file()
        f = _startup_file()
        if not f or not startup_enabled():
            return
        app_exe = os.environ.get("JARVIS_APP_EXE", "")
        current = f.read_text(encoding="utf-8") if f.exists() else ""
        if old and old.exists() or (app_exe and app_exe not in current):
            set_startup(True)
            if old and old.exists():
                old.unlink()
    except Exception:
        logger.warning("Couldn't refresh the Start with Windows entry", exc_info=True)


def set_startup(enabled: bool) -> bool:
    f = _startup_file()
    if not f:
        return False
    if enabled:
        app_exe = os.environ.get("JARVIS_APP_EXE", "")
        if app_exe:  # installed build: the app starts its own backend
            f.write_text(
                f'Set sh = CreateObject("WScript.Shell")\r\nsh.Run """{app_exe}""", 1, False\r\n', encoding="utf-8"
            )
            logger.info("Start with Windows: %s", enabled)
            return startup_enabled()
        bat = config.BACKEND_DIR.parent / "start-jarvis.bat"
        # Run the launcher with its console hidden; the HUD window still appears.
        f.write_text(
            'Set sh = CreateObject("WScript.Shell")\r\n'
            f'sh.CurrentDirectory = "{bat.parent}"\r\n'
            f'sh.Run """{bat}"" silent", 0, False\r\n',
            encoding="utf-8",
        )
    else:
        for path in (f, _legacy_startup_file()):
            if path and path.exists():
                path.unlink()
    logger.info("Start with Windows: %s", enabled)
    return startup_enabled()
