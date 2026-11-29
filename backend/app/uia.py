"""
Windows UI Automation: asks the foreground app for its real buttons, fields,
links and menu items with exact rectangles. Zuvo numbers them on the
screenshot ("set-of-marks") so the model says "click [7]" instead of guessing
pixel coordinates from an image - the single biggest reliability upgrade
over v2's pure-vision clicking.

Optional: if pywinauto isn't installed (or the app exposes no accessibility
tree, like some games), Zuvo falls back to plain vision coordinates.
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass

from .platform_utils import IS_WINDOWS

logger = logging.getLogger(__name__)

INTERACTIVE = {
    "Button",
    "Edit",
    "Hyperlink",
    "ListItem",
    "MenuItem",
    "TabItem",
    "CheckBox",
    "RadioButton",
    "ComboBox",
    "TreeItem",
    "DataItem",
    "SplitButton",
    "Document",
    "MenuBar",
    "Slider",
    "Spinner",
}


@dataclass
class Element:
    id: int
    name: str
    control_type: str
    rect: tuple[int, int, int, int]  # left, top, right, bottom in screen pixels
    aid: str = ""  # the app's own AutomationId, when it sets one (stable across runs and window sizes)

    @property
    def center(self) -> tuple[int, int]:
        left, top, right, bottom = self.rect
        return (left + right) // 2, (top + bottom) // 2


def foreground_title() -> str:
    if not IS_WINDOWS:
        return ""
    import ctypes

    from . import winapi

    win = winapi.work_window()
    if win is not None:
        return win.title
    hwnd = ctypes.windll.user32.GetForegroundWindow()
    length = ctypes.windll.user32.GetWindowTextLengthW(hwnd)
    buf = ctypes.create_unicode_buffer(length + 1)
    ctypes.windll.user32.GetWindowTextW(hwnd, buf, length + 1)
    return buf.value


def _window_rect(hwnd) -> tuple[int, int, int, int] | None:
    """The window's visible area on screen (clipped to the virtual desktop), or None if unknown."""
    try:
        import ctypes
        from ctypes import wintypes

        r = wintypes.RECT()
        if not ctypes.windll.user32.GetWindowRect(hwnd, ctypes.byref(r)):
            return None
        u = ctypes.windll.user32
        vx, vy = u.GetSystemMetrics(76), u.GetSystemMetrics(77)  # SM_XVIRTUALSCREEN, SM_YVIRTUALSCREEN
        vw, vh = u.GetSystemMetrics(78), u.GetSystemMetrics(79)  # SM_CXVIRTUALSCREEN, SM_CYVIRTUALSCREEN
        rect = (max(r.left, vx), max(r.top, vy), min(r.right, vx + vw), min(r.bottom, vy + vh))
        return rect if rect[2] > rect[0] and rect[3] > rect[1] else None
    except Exception:
        return None


def _overlaps(a: tuple[int, int, int, int], b: tuple[int, int, int, int], min_px: int = 4) -> bool:
    """True when rectangle a shows at least a few pixels inside b."""
    return min(a[2], b[2]) - max(a[0], b[0]) >= min_px and min(a[3], b[3]) - max(a[1], b[1]) >= min_px


# Controls that finish or back out of what's on screen. On a busy page (LinkedIn's connection list) the walk used to
# stop at 90 controls in page order, before the message box at the end of the page: its Send and Close buttons never
# got a number, so Zuvo guessed pixels. Now more of the page is walked and these always keep a number.
import re as _re

_KEY_NAMES = _re.compile(
    r"^(send|send now|send message|post|reply|submit|ok|okay|done|next|continue|save|close|close your .*|"
    r"dismiss|cancel|discard|back|search|message|message .*|send a message.*|close conversation.*|"
    r"bhejo|bhejein|بھیجیں)$", _re.I)


def prioritise(found: list[Element], limit: int, tail: int = 30) -> list[Element]:
    """At most `limit` controls, renumbered from 1: key buttons and text boxes first, then the end of the page
    (pop-ups and message boxes), then the rest in page order. They're listed in page order."""
    n = len(found)
    if n > limit:
        key = [i for i, e in enumerate(found) if _KEY_NAMES.match(e.name or "") or e.control_type in ("Edit", "ComboBox")]
        chosen: list[int] = []
        seen: set[int] = set()
        for i in key + list(range(max(0, n - tail), n)) + list(range(n)):
            if i not in seen:
                seen.add(i)
                chosen.append(i)
            if len(chosen) >= limit:
                break
        found = [found[i] for i in sorted(chosen)]
    return [Element(k + 1, e.name, e.control_type, e.rect, e.aid) for k, e in enumerate(found)]


def interactive_elements(max_elements: int = 110, time_budget: float = 3.0, scan: int = 320) -> list[Element]:
    if not IS_WINDOWS:
        return []
    try:
        import ctypes

        from pywinauto.uia_element_info import UIAElementInfo
    except Exception:
        logger.warning("pywinauto unavailable; numbered controls disabled", exc_info=True)
        return []

    from . import winapi

    win = winapi.work_window()  # never number the HUD's own buttons when the person just typed into it
    hwnd = win.hwnd if win else ctypes.windll.user32.GetForegroundWindow()
    if not hwnd:
        return []
    view = _window_rect(hwnd)
    deadline = time.monotonic() + time_budget
    out: list[Element] = []
    seen: set[tuple[int, int, int, int]] = set()
    try:
        root = UIAElementInfo(hwnd)  # positional: the kwarg is handle_or_elem
        walker = getattr(root, "iter_descendants", None)
        nodes = walker() if walker else root.descendants()
        for info in nodes:
            if time.monotonic() > deadline or len(out) >= scan:
                break
            try:
                ctype = info.control_type
                if ctype not in INTERACTIVE:
                    continue
                r = info.rectangle
                rect = (r.left, r.top, r.right, r.bottom)
                if r.right - r.left < 4 or r.bottom - r.top < 4 or rect in seen:
                    continue
                if view and not _overlaps(rect, view):
                    # Off-screen (a long web page's feed below the fold, hidden menus). Without this they used up
                    # the control budget and the posts actually on screen got no numbers.
                    continue
                if not info.visible or not info.enabled:
                    continue
                name = (info.name or "").strip().replace("\n", " ")
                if not name and ctype not in ("Edit", "Document", "ComboBox"):
                    continue
                seen.add(rect)
                try:
                    aid = str(info.automation_id or "")[:80]
                except Exception:
                    aid = ""
                out.append(Element(len(out) + 1, name[:60], ctype, rect, aid))
            except Exception:
                continue
    except Exception:
        # Logged loudly: without UI Automation, clicks fall back to pixel guesses.
        logger.warning("UI Automation walk failed", exc_info=True)
    return prioritise(out, max_elements)


def element_at(x: int, y: int) -> Element | None:
    """The control under a screen point (what a click there would hit), or None. Used to remember WHAT was
    clicked, not where, so a recorded or replayed click still finds 'Export' after the window moved."""
    if not IS_WINDOWS:
        return None
    try:
        from pywinauto.uia_element_info import UIAElementInfo

        info = UIAElementInfo.from_point(int(x), int(y))
        r = info.rectangle
        name = (info.name or "").strip().replace("\n", " ")
        try:
            aid = str(info.automation_id or "")[:80]
        except Exception:
            aid = ""
        return Element(0, name[:60], info.control_type or "", (r.left, r.top, r.right, r.bottom), aid)
    except Exception:
        logger.debug("element_at(%s, %s) failed", x, y, exc_info=True)
        return None


def focused_value() -> str | None:
    """The text in the focused field (UI Automation Value pattern), or None when the app doesn't expose it.
    Data entry uses it to check that what was typed is really what the field now holds."""
    if not IS_WINDOWS:
        return None
    try:
        from pywinauto.uia_defines import IUIA, get_elem_interface

        el = IUIA().get_focused_element()
        if el is None or el.CurrentIsPassword:
            return None
        return str(get_elem_interface(el, "Value").CurrentValue or "")
    except Exception:
        return None


def focused_element():
    """The element with keyboard focus (a UI Automation element), or None. Kept to read its text again later."""
    if not IS_WINDOWS:
        return None
    try:
        from pywinauto.uia_defines import IUIA

        el = IUIA().get_focused_element()
        return None if el is None or el.CurrentIsPassword else el
    except Exception:
        return None


def value_of(el) -> str | None:
    """The text a UI Automation element holds now (Value pattern), or None."""
    if el is None:
        return None
    try:
        from pywinauto.uia_defines import get_elem_interface

        return str(get_elem_interface(el, "Value").CurrentValue or "")
    except Exception:
        return None


def rect_of(el) -> tuple[int, int, int, int] | None:
    try:
        r = el.CurrentBoundingRectangle
        return (int(r.left), int(r.top), int(r.right), int(r.bottom))
    except Exception:
        return None


def focused_is_password() -> bool:
    """True when the keyboard focus is a password box. Recording never keeps what is typed there."""
    if not IS_WINDOWS:
        return False
    try:
        from pywinauto.uia_defines import IUIA

        el = IUIA().get_focused_element()
        return bool(el and el.CurrentIsPassword)
    except Exception:
        return False
