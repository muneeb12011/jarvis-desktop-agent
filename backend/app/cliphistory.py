"""Clipboard history: "what was that link I copied this morning?", "paste the address I copied earlier".

Windows' own Win+V history is off by default and the model can't read it, so Zuvo keeps its own:
the last 40 text clips, in memory only (never written to disk, gone when Zuvo restarts).

Privacy rules:
- Anything that looks like a password, API key or token is never kept (security.redact would change it).
- Clips from password managers are skipped by window name.
- JARVIS_CLIPBOARD_HISTORY=0 turns it off completely.
- Zuvo's own temporary clipboard use (text actions, dictation, paste-back) is ignored.
"""

from __future__ import annotations

import asyncio
import logging
import threading
import time
from collections import deque
from dataclasses import dataclass

from . import config, security

logger = logging.getLogger(__name__)

MAX_CLIPS = 40
MAX_CHARS = 20000
_PASSWORD_APPS = ("1password", "bitwarden", "keepass", "lastpass", "dashlane", "keeper", "nordpass", "proton pass")


@dataclass
class Clip:
    text: str
    at: float
    app: str = ""


_clips: deque[Clip] = deque(maxlen=MAX_CLIPS)
_lock = threading.Lock()
_ignore_until = 0.0
_ignored: set[str] = set()


def enabled() -> bool:
    return config._get_bool("JARVIS_CLIPBOARD_HISTORY", True)


def ignore(text: str = "", seconds: float = 3.0) -> None:
    """Zuvo is about to use the clipboard itself: don't record it as something the person copied."""
    global _ignore_until
    _ignore_until = max(_ignore_until, time.time() + seconds)
    if text:
        with _lock:
            _ignored.add(text)
            if len(_ignored) > 20:
                _ignored.pop()


def _keepable(text: str, app: str) -> bool:
    if not text or not text.strip() or len(text) > MAX_CHARS:
        return False
    if text.startswith("__jarvis_"):
        return False
    if any(a in app.lower() for a in _PASSWORD_APPS):
        return False
    try:
        if security.redact(text) != text:
            return False
    except Exception:
        return False
    return True


def record(text: str, app: str = "", now: float | None = None) -> bool:
    """Add a clip if it is new and safe to keep. Returns True when kept."""
    now = time.time() if now is None else now
    with _lock:
        if text in _ignored:
            _ignored.discard(text)
            return False
        if now < _ignore_until:
            return False
        if not _keepable(text, app):
            return False
        if _clips and _clips[-1].text == text:
            return False
        for c in list(_clips):
            if c.text == text:
                _clips.remove(c)
        _clips.append(Clip(text, now, app))
        return True


def items() -> list[Clip]:
    """Newest first."""
    with _lock:
        return list(reversed(_clips))


def clear() -> int:
    with _lock:
        n = len(_clips)
        _clips.clear()
        return n


def _read_clipboard() -> str:
    try:
        import pyperclip

        return pyperclip.paste() or ""
    except Exception:
        return ""


def _foreground_app() -> str:
    try:
        from . import winapi

        fg = winapi.foreground()
        return f"{fg.name} {fg.title}" if fg else ""
    except Exception:
        return ""


async def run_watcher(interval: float = 1.0) -> None:
    """Poll the clipboard (cheap: one call a second) and keep what the person copies."""
    if not enabled():
        logger.info("Clipboard history is off (JARVIS_CLIPBOARD_HISTORY=0).")
        return
    last = await asyncio.to_thread(_read_clipboard)
    while True:
        await asyncio.sleep(interval)
        current = await asyncio.to_thread(_read_clipboard)
        if current and current != last:
            last = current
            app = await asyncio.to_thread(_foreground_app)
            record(current, app)
