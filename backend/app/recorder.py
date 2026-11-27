"""
Show me once: listens while you do a task yourself, so Zuvo can learn it as a skill (skills.py).

What it keeps for each action:
  - a click: WHICH control you clicked (its name, type and AutomationId from UI Automation) and in which app and
    window, plus where inside the window, so the replay can find it again after the window moved or resized;
  - typing: the characters, joined into words (Backspace edits them like it did on screen);
  - shortcuts and special keys (Ctrl+S, Enter, Tab, arrows);
  - scrolling.

What it never keeps:
  - anything typed into a password box (that step becomes "you type the password");
  - anything at all inside password managers or the private apps of the activity timeline;
  - anything done in Zuvo's own window;
  - screenshots or audio.

Ctrl+Alt+R stops recording (that shortcut itself is not recorded). A recording also stops by itself after
10 minutes or 600 actions. The listeners are pynput's low-level Windows hooks; the hook callbacks only queue
the raw event, and a worker thread looks up the window and control, so typing never lags.
"""

from __future__ import annotations

import logging
import queue
import threading
import time
from collections.abc import Callable
from typing import Any

from .platform_utils import IS_WINDOWS

logger = logging.getLogger(__name__)

MAX_SECONDS = 600
MAX_EVENTS = 600
DOUBLE_CLICK_S = 0.45
_PASSWORD_APPS = ("1password", "bitwarden", "keepass", "lastpass", "dashlane", "keeper", "nordpass", "protonpass")

_SPECIAL = {
    "enter": "enter",
    "tab": "tab",
    "backspace": "backspace",
    "delete": "delete",
    "esc": "esc",
    "up": "up",
    "down": "down",
    "left": "left",
    "right": "right",
    "home": "home",
    "end": "end",
    "page_up": "pageup",
    "page_down": "pagedown",
    "insert": "insert",
    "space": "space",
    **{f"f{i}": f"f{i}" for i in range(1, 13)},
}
_MODS = {
    "ctrl": "ctrl",
    "ctrl_l": "ctrl",
    "ctrl_r": "ctrl",
    "alt": "alt",
    "alt_l": "alt",
    "alt_r": "alt",
    "alt_gr": "altgr",
    "shift": "shift",
    "shift_l": "shift",
    "shift_r": "shift",
    "cmd": "win",
    "cmd_l": "win",
    "cmd_r": "win",
}


def key_event(name: str | None, char: str | None, vk: int | None, mods: set[str]) -> dict | None:
    """One key press -> {'type': 'char', 'ch': 'a'} or {'type': 'key', 'keys': ['ctrl', 's']} (or None).

    Pure, so it is tested without a keyboard. `name` is pynput's Key name ('enter', 'ctrl_l'...) for special
    keys, `char` the character for normal keys, `vk` the virtual-key code."""
    if name in _MODS:
        return None
    combo = [m for m in ("ctrl", "alt", "win") if m in mods]
    if name:
        key = _SPECIAL.get(name)
        if not key:
            return None
        if key == "space" and not combo:
            return {"type": "char", "ch": " "}
        if "shift" in mods:
            combo = [*combo, "shift"]
        return {"type": "key", "keys": [*combo, key]}
    if combo and "altgr" not in mods:
        letter = ""
        if vk is not None and (0x41 <= vk <= 0x5A or 0x30 <= vk <= 0x39):
            letter = chr(vk).lower()
        elif char and char.isprintable():
            letter = char.lower()
        if not letter:
            return None
        if "shift" in mods:
            combo = [*combo, "shift"]
        return {"type": "key", "keys": [*combo, letter]}
    if char and char.isprintable():
        return {"type": "char", "ch": char}
    return None


def _is_jarvis(info: Any) -> bool:
    name = (getattr(info, "name", "") or "").lower()
    exe = (getattr(info, "exe", "") or "").lower()
    title = getattr(info, "title", "") or ""
    return name in ("jarvis.exe", "zuvo.exe") or (name == "electron.exe" and "screen-agent" in exe) or title.startswith(("Zuvo", "Jarvis"))


def _private(info: Any) -> bool:
    name = (getattr(info, "name", "") or "").lower()
    try:
        from . import activity

        if name in activity.PRIVATE_APPS:
            return True
    except Exception:
        pass
    return any(p in name.replace(" ", "") for p in _PASSWORD_APPS)


def _win_dict(info: Any) -> dict:
    from . import winapi

    return {
        "app": (info.name or "").lower(),
        "exe": info.exe,
        "title": (info.title or "")[:120],
        "rect": list(info.rect),
        "cls": winapi.class_name(info.hwnd),
        "hwnd": info.hwnd,
    }


class Recorder:
    def __init__(self) -> None:
        self.active = False
        self.name = ""
        self.goal = ""
        self.started = 0.0
        self.events: list[dict] = []
        self.on_stop: Callable[[list[dict], str, str, str], None] | None = None
        self._q: queue.Queue = queue.Queue()
        self._listeners: list[Any] = []
        self._mods: set[str] = set()
        self._worker: threading.Thread | None = None
        self._lock = threading.Lock()
        self._typing_hwnd: int | None = None
        self._typing_secret = False
        self._last_click: tuple[float, int, int, str] | None = None

    def status(self) -> dict:
        return {
            "recording": self.active,
            "name": self.name,
            "seconds": int(time.time() - self.started) if self.active else 0,
            "actions": len(self.events),
        }

    def start(self, name: str = "", goal: str = "") -> str:
        """Start listening. Returns "" when started, else why not."""
        if not IS_WINDOWS:
            return "Recording a task works on Windows only."
        with self._lock:
            if self.active:
                return "I'm already watching. Press Ctrl+Alt+R when you're done."
            try:
                from pynput import keyboard, mouse
            except Exception:
                return "Recording needs the pynput package (pip install pynput)."
            self.events, self.name, self.goal = [], name, goal
            self._mods.clear()
            self._typing_hwnd, self._last_click = None, None
            self.started = time.time()
            self._q = queue.Queue()
            self.active = True
            self._worker = threading.Thread(target=self._work, name="jarvis-recorder", daemon=True)
            self._worker.start()
            self._listeners = [
                mouse.Listener(on_click=self._on_click, on_scroll=self._on_scroll),
                keyboard.Listener(on_press=self._on_press, on_release=self._on_release),
            ]
            for listener in self._listeners:
                listener.start()
        logger.info("Show me once: recording started (%s)", name or "unnamed")
        return ""

    def stop(self, reason: str = "you stopped it") -> list[dict]:
        with self._lock:
            if not self.active:
                return []
            self.active = False
            for listener in self._listeners:
                try:
                    listener.stop()
                except Exception:
                    pass
            self._listeners = []
        self._q.put(None)
        if self._worker and self._worker is not threading.current_thread():
            self._worker.join(timeout=5)
        events = list(self.events)
        logger.info("Show me once: stopped (%s), %d actions", reason, len(events))
        cb = self.on_stop
        if cb:
            try:
                cb(events, self.name, self.goal, reason)
            except Exception:
                logger.exception("recording stop handler failed")
        return events

    # -- hook callbacks: only queue (they run inside Windows' input hook and must return at once)
    def _on_click(self, x, y, button, pressed):
        if pressed and self.active:
            self._q.put(("click", time.time(), int(x), int(y), getattr(button, "name", "left")))

    def _on_scroll(self, x, y, dx, dy):
        if self.active and dy:
            self._q.put(("scroll", time.time(), int(x), int(y), int(dy)))

    def _on_press(self, key):
        if not self.active:
            return
        name = getattr(key, "name", None)
        if name in _MODS:
            self._mods.add(_MODS[name])
            return
        char = getattr(key, "char", None)
        vk = getattr(key, "vk", None)
        if {"ctrl", "alt"} <= self._mods and ((vk == 0x52) or (char or "").lower() == "r"):
            threading.Thread(target=self.stop, args=("you pressed Ctrl+Alt+R",), daemon=True).start()
            return
        self._q.put(("key", time.time(), name, char, vk, set(self._mods)))

    def _on_release(self, key):
        name = getattr(key, "name", None)
        if name in _MODS:
            self._mods.discard(_MODS[name])

    # -- worker: look up windows/controls and build events
    def _work(self) -> None:
        try:
            import comtypes  # type: ignore

            comtypes.CoInitializeEx(comtypes.COINIT_APARTMENTTHREADED)
        except Exception:
            pass
        while True:
            item = self._q.get()
            if item is None:
                return
            try:
                self._handle(item)
            except Exception:
                logger.debug("recorder event dropped", exc_info=True)
            if self.active and (len(self.events) >= MAX_EVENTS or time.time() - self.started > MAX_SECONDS):
                threading.Thread(target=self.stop, args=("it reached the recording limit",), daemon=True).start()

    def _handle(self, item: tuple) -> None:
        from . import uia, winapi

        kind, t = item[0], item[1]
        if kind in ("click", "scroll"):
            x, y = item[2], item[3]
            info = winapi.window_at(x, y)
            if info is None or _is_jarvis(info) or _private(info):
                return
            win = _win_dict(info)
            if kind == "scroll":
                self.events.append({"t": t, "type": "scroll", "x": x, "y": y, "dy": item[4] * 120, "win": win})
                return
            button = item[4]
            lc = self._last_click
            if lc and t - lc[0] < DOUBLE_CLICK_S and abs(lc[1] - x) < 6 and abs(lc[2] - y) < 6 and lc[3] == button:
                if self.events and self.events[-1].get("type") == "click":
                    self.events[-1]["double"] = True
                self._last_click = None
                return
            self._last_click = (t, x, y, button)
            el = uia.element_at(x, y)
            self.events.append(
                {
                    "t": t,
                    "type": "click",
                    "x": x,
                    "y": y,
                    "button": "right" if button == "right" else "left",
                    "el": {"name": el.name, "ctype": el.control_type, "aid": el.aid, "rect": list(el.rect)}
                    if el
                    else {},
                    "win": win,
                }
            )
            self._typing_hwnd = None
            return
        _, t, name, char, vk, mods = item
        info = winapi.foreground()
        if info is None or _is_jarvis(info) or _private(info):
            return
        ev = key_event(name, char, vk, mods)
        if ev is None:
            return
        if ev["type"] == "char":
            if self._typing_hwnd != info.hwnd:
                self._typing_hwnd = info.hwnd
                self._typing_secret = uia.focused_is_password()
            ev["secret"] = self._typing_secret
        else:
            if ev["keys"] in (["tab"], ["enter"], ["shift", "tab"]):
                self._typing_hwnd = None  # focus may move to another field: check it for a password box again
        ev["t"] = t
        ev["win"] = _win_dict(info)
        if ev.get("secret"):
            ev.pop("ch", None)  # never even held in memory
        self.events.append(ev)


RECORDER = Recorder()
