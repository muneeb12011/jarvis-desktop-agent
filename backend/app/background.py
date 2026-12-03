"""Background mode: Zuvo works while you keep using the PC (BACKGROUND.md).

Settings > "Work in the background" (config.BACKGROUND_MODE, off by default). When it is on:

1. Web work goes to Zuvo's own Chrome window (bgchrome.py), driven through Chrome's DevTools protocol: pages
   are opened, read, clicked and typed into without the mouse or keyboard, and that window never takes focus.
   It's still Chrome (the Chrome-only rule holds), with its own profile, so you sign in to sites there once.
2. Clicks and typing in desktop apps use UI Automation first: Invoke / Toggle / Select / Expand for buttons,
   checkboxes, list items and menus, and the Value pattern to fill a text box. The mouse doesn't move and
   nothing is typed on your keyboard. Every step still goes through the same policy engine, scope lock,
   contracts and approval cards; only the way the control is pressed changes.
3. When real mouse or keyboard input can't be avoided (a canvas, a web page in your own Chrome, a drag), Zuvo
   waits until you've been idle for a moment, says "I need your screen for a second", does the step, and puts
   the mouse back where you left it. If you move the mouse while it is working, it pauses and waits again.

Pure helpers plus small Windows calls; nothing here decides whether an action is allowed.
"""

from __future__ import annotations

import logging
import time
from typing import Callable

from . import config
from .platform_utils import IS_WINDOWS

logger = logging.getLogger(__name__)

IDLE_NEEDED = 1.5  # seconds without your input before Zuvo borrows the mouse
WAIT_MAX = 90.0  # then it goes ahead anyway (you were told), or a stop ends the wait
NOTIFY: Callable[[str], None] | None = None  # main.py sets this: shows a line in the HUD
STOPPED: Callable[[], bool] | None = None  # agent sets this: a Stop ends a wait at once
_borrow: dict = {"pos": None, "at": 0.0, "ours": None}
_said: dict[str, float] = {}


def on() -> bool:
    if str(getattr(config, "BACKGROUND_MODE", "off")).lower() == "on":
        return True
    # A computer with no screen (a Linux server, a headless box) can only do web work in Zuvo's own (headless)
    # Chrome, so it is always on there.
    try:
        from . import platforms

        return platforms.gate_on() and not platforms.machine().has_screen
    except Exception:
        return False


def _say(text: str) -> None:
    now = time.monotonic()
    if _said.get(text, -99.0) > now - 20:  # once per 20 s, not on every step of a burst
        return
    _said[text] = now
    if NOTIFY:
        try:
            NOTIFY(text)
        except Exception:
            logger.debug("background notice failed", exc_info=True)


# ------------------------------------------------------------------ real input, borrowed politely


def _cursor() -> tuple[int, int] | None:
    if not IS_WINDOWS:
        return None
    import ctypes
    from ctypes import wintypes

    pt = wintypes.POINT()
    return (pt.x, pt.y) if ctypes.windll.user32.GetCursorPos(ctypes.byref(pt)) else None


def _idle() -> float:
    from . import winapi

    return winapi.idle_seconds()


def user_moved() -> bool:
    """You touched the mouse since Zuvo's last input (the cursor is no longer where Zuvo left it)."""
    ours = _borrow.get("ours")
    now = _cursor()
    return bool(ours and now and (abs(now[0] - ours[0]) > 3 or abs(now[1] - ours[1]) > 3))


def _user_idle(idle: float, idle_fn) -> bool:
    """You haven't used the mouse or keyboard for `idle` seconds. Windows counts Zuvo's own input too, so input
    that happened when Zuvo's last step did (and the cursor still where Zuvo left it) doesn't count as yours."""
    quiet = idle_fn()
    if quiet >= idle:
        return True
    since_ours = time.monotonic() - _borrow["at"]
    return abs(quiet - since_ours) < 0.2 and not user_moved()


def wait_for_idle(idle: float = IDLE_NEEDED, limit: float = WAIT_MAX, sleep=time.sleep, idle_fn=None) -> bool:
    """Wait until you haven't used the mouse or keyboard for `idle` seconds. False = gave up (limit or Stop)."""
    idle_fn = idle_fn or _idle
    if _user_idle(idle, idle_fn):
        return True
    _say("I need your screen for a second. I'll go as soon as you pause.")
    end = time.monotonic() + limit
    while time.monotonic() < end:
        if STOPPED and STOPPED():
            return False
        if _user_idle(idle, idle_fn):
            return True
        sleep(0.25)
    return False


def before_input() -> None:
    """actuator calls this before every real mouse/keyboard action while background mode is on: wait until
    you're idle (a short notice if you aren't), and pause again if you moved the mouse mid-step."""
    if not on() or not IS_WINDOWS:
        return
    if user_moved():
        _say("You moved the mouse, so I paused. I'll carry on when you stop.")
        _borrow["ours"] = None
        _borrow["pos"] = _cursor()
    if _borrow.get("pos") is None:
        _borrow["pos"] = _cursor()  # where your mouse was: it goes back there after the step
    wait_for_idle()


def after_input() -> None:
    if not on() or not IS_WINDOWS:
        return
    _borrow["at"] = time.monotonic()
    _borrow["ours"] = _cursor()


def give_back() -> None:
    """Put the mouse back where you had it (end of a step that borrowed it)."""
    if not on() or not IS_WINDOWS or not _borrow.get("pos"):
        return
    try:
        import ctypes

        if not user_moved():
            x, y = _borrow["pos"]
            ctypes.windll.user32.SetCursorPos(int(x), int(y))
            _borrow["ours"] = (int(x), int(y))
    except Exception:
        pass
    _borrow["pos"] = None


# ------------------------------------------------------------------ UI Automation instead of the mouse


def _uia_at(x: int, y: int):
    from ctypes import wintypes

    from pywinauto.uia_defines import IUIA

    return IUIA().iuia.ElementFromPoint(wintypes.POINT(int(x), int(y)))


def _same(el, rect: tuple[int, int, int, int], name: str) -> bool:
    try:
        r = el.CurrentBoundingRectangle
        got = (r.left, r.top, r.right, r.bottom)
        close = all(abs(a - b) <= 6 for a, b in zip(got, rect))
        return close or (bool(name) and (el.CurrentName or "").strip()[:60] == name)
    except Exception:
        return False


def press(rect: tuple[int, int, int, int], name: str, control_type: str, double: bool = False) -> str:
    """Press a control without the mouse. Returns how ('invoke', 'toggle', 'select', 'expand') or '' when the
    control has none of those patterns (then the caller clicks for real)."""
    if not on() or not IS_WINDOWS or double:
        return ""
    try:
        from pywinauto.uia_defines import get_elem_interface

        cx, cy = (rect[0] + rect[2]) // 2, (rect[1] + rect[3]) // 2
        el = _uia_at(cx, cy)
        if el is None or not _same(el, rect, name):
            return ""
        for pattern, how, call in (
            ("Invoke", "invoke", lambda p: p.Invoke()),
            ("Toggle", "toggle", lambda p: p.Toggle()),
            ("SelectionItem", "select", lambda p: p.Select()),
            ("ExpandCollapse", "expand", lambda p: p.Expand() if p.CurrentExpandCollapseState == 0 else p.Collapse()),
        ):
            try:
                iface = get_elem_interface(el, pattern)
            except Exception:
                continue
            call(iface)
            return how
    except Exception:
        logger.debug("UIA press failed; using the mouse", exc_info=True)
    return ""


def fill(rect: tuple[int, int, int, int], name: str, text: str) -> bool:
    """Put text into a box with the Value pattern (no keyboard). Checked by reading the value back."""
    if not on() or not IS_WINDOWS:
        return False
    try:
        from pywinauto.uia_defines import get_elem_interface

        cx, cy = (rect[0] + rect[2]) // 2, (rect[1] + rect[3]) // 2
        el = _uia_at(cx, cy)
        if el is None or not _same(el, rect, name) or el.CurrentIsPassword:
            return False
        val = get_elem_interface(el, "Value")
        if val.CurrentIsReadOnly:
            return False
        val.SetValue(text)
        return str(val.CurrentValue or "") == text
    except Exception:
        logger.debug("UIA fill failed; typing instead", exc_info=True)
        return False


def prompt_rule() -> str:
    if not on():
        return ""
    return (
        "BACKGROUND MODE IS ON (this replaces the BROWSER rule above): the user keeps using the PC while you work.\n"
        "- Web pages: use web_open / web_read / web_click / web_type (Zuvo's own Chrome window, no mouse). Don't use "
        "screenshots, click or type_text for web pages. If a site shows a login page there, tell the user to sign in "
        "once in the Zuvo Chrome window (web_show brings it up). Open the page with web_open, then web_read, then act by "
        "the control numbers. Sends and submits still ask the user first.\n"
        "- Desktop apps: click_element and type_text press controls through UI Automation when they can; you don't "
        "need to do anything differently.\n\n"
    )
