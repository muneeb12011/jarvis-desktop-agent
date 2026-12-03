"""
Speed and token engine, part 3: read apps as text, not pictures (SPEED-ENGINE.md).

A screenshot costs a vision model about a thousand input tokens and, on a brain without vision, a whole extra model
call to describe it. Most business apps (desktop sales software, Excel, web CRMs in Chrome) expose their controls
and values through Windows UI Automation, and the numbered control list that comes with every look already says
what is there. So after an action, when that list is rich enough, the model gets the text and no image.

The picture is still sent when it matters:
- the model asked for it (screenshot / zoom),
- the app exposes few controls or Zuvo had to read pixels (games, remote desktops, canvas apps),
- something just failed (seeing the screen helps recovery),
- the request is about how things look (picture, colour, design, chart, photo...),
- every few looks anyway, so the model never works blind for long.

window_text() reads the window in front as text: labels, field values, table rows. read_app uses it, and app
driving (sales/appdrive.py) uses it to check what landed in each field.

Off switch: Settings > Speed > "Read apps as text" (setting text_first) or JARVIS_TEXT_FIRST=off.
"""

from __future__ import annotations

import logging
import re
import time

from . import config
from .platform_utils import IS_WINDOWS

logger = logging.getLogger(__name__)

MIN_CONTROLS = 6  # named controls needed before the text alone is trusted
EVERY_NTH = 4  # a real picture at least every this many looks
_CONTROL_LINE = re.compile(r"^\[\d+\] (\w+) '([^']*)'", re.M)
_VISUAL_GOAL = re.compile(
    r"\b(look(s|ing)? like|picture|photo|image|colou?r|design|logo|icon|chart|graph|draw|video|game|"
    r"what('?s| is) on (my|the) screen|see (my|the) screen|screenshot|layout|font|style)\b", re.I)


def enabled() -> bool:
    return str(getattr(config, "TEXT_FIRST", "on") or "on").lower() not in ("off", "0", "false", "no")


def named_controls(text: str) -> int:
    return sum(1 for m in _CONTROL_LINE.finditer(text or "") if m.group(2).strip())


def wants_image(goal: str, tool_name: str, text: str, failed: bool, looks: int, vision: bool = True) -> tuple[bool, str]:
    """(send the picture?, why) for one look at the screen after `tool_name`."""
    if not enabled():
        return True, "text-first is off"
    if tool_name in ("screenshot", "zoom", "save_screenshot"):
        return True, "asked to look"
    if failed:
        return True, "a step failed"
    if _VISUAL_GOAL.search(goal or ""):
        return True, "the request is about how it looks"
    body = text or ""
    if "No accessible controls" in body or "text on screen '" in body or "icon/shape" in body:
        return True, "the app shows few controls"
    if named_controls(body) < MIN_CONTROLS:
        return True, "too few controls to go by"
    if vision and looks % EVERY_NTH == EVERY_NTH - 1:
        return True, "regular check with a picture"
    return False, "the controls list is enough"


# ------------------------------------------------------------------ the window as text

_TEXTY = {"Text", "Edit", "ComboBox", "CheckBox", "RadioButton", "Button", "DataItem", "ListItem", "TabItem",
          "Header", "HeaderItem", "Hyperlink", "MenuItem", "TreeItem", "Document", "Group", "Table", "DataGrid",
          "Spinner", "Custom", "Pane", "TitleBar", "StatusBar"}


def _value(info) -> str:
    try:
        from pywinauto.uia_defines import get_elem_interface

        return str(get_elem_interface(info.element, "Value").CurrentValue or "")
    except Exception:
        return ""


def _toggle(info) -> str:
    try:
        from pywinauto.uia_defines import get_elem_interface

        state = get_elem_interface(info.element, "Toggle").CurrentToggleState
        return {0: "off", 1: "on", 2: "mixed"}.get(int(state), "")
    except Exception:
        return ""


def controls(hwnd: int | None = None, budget: float = 2.5, limit: int = 600) -> list[dict]:
    """Every readable control in a window (the work window by default): type, name, value, automation id, rect."""
    if not IS_WINDOWS:
        return []
    try:
        import ctypes

        from pywinauto.uia_element_info import UIAElementInfo

        from . import winapi
    except Exception:
        return []
    if not hwnd:
        win = winapi.work_window()
        hwnd = win.hwnd if win else ctypes.windll.user32.GetForegroundWindow()
    if not hwnd:
        return []
    out: list[dict] = []
    deadline = time.monotonic() + budget
    try:
        root = UIAElementInfo(hwnd)
        walker = getattr(root, "iter_descendants", None)
        for info in (walker() if walker else root.descendants()):
            if time.monotonic() > deadline or len(out) >= limit:
                break
            try:
                ctype = info.control_type or ""
                if ctype not in _TEXTY or not info.visible:
                    continue
                name = (info.name or "").strip().replace("\n", " ")[:120]
                value = ""
                if ctype in ("Edit", "ComboBox", "Spinner", "DataItem", "Document", "Custom"):
                    value = _value(info)[:300]
                elif ctype in ("CheckBox", "RadioButton"):
                    value = _toggle(info)
                if not name and not value and ctype not in ("Edit", "ComboBox"):
                    continue
                r = info.rectangle
                try:
                    aid = str(info.automation_id or "")[:80]
                except Exception:
                    aid = ""
                out.append({"type": ctype, "name": name, "value": value, "aid": aid,
                            "rect": (r.left, r.top, r.right, r.bottom), "enabled": bool(info.enabled)})
            except Exception:
                continue
    except Exception:
        logger.debug("window text walk failed", exc_info=True)
    return out


def window_text(hwnd: int | None = None, max_chars: int = 6000) -> str:
    """The window as compact text, in reading order: 'Label: value' for fields, rows of tables, buttons last."""
    items = controls(hwnd)
    if not items:
        return ""
    items.sort(key=lambda c: (round(c["rect"][1] / 12), c["rect"][0]))
    lines: list[str] = []
    buttons: list[str] = []
    seen: set[str] = set()
    for c in items:
        t, name, value = c["type"], c["name"], c["value"]
        if t in ("Button", "MenuItem", "TabItem", "Hyperlink"):
            if name and name not in buttons:
                buttons.append(name)
            continue
        if t in ("Edit", "ComboBox", "Spinner"):
            line = f"[field] {name or c['aid'] or '(unnamed)'}: {value}"
        elif t in ("CheckBox", "RadioButton"):
            line = f"[{t.lower()}] {name}: {value or '?'}"
        elif t == "DataItem":
            line = f"[cell] {name}" + (f" = {value}" if value and value != name else "")
        else:
            line = name if not value or value == name else f"{name}: {value}"
        if line and line not in seen:
            seen.add(line)
            lines.append(line)
    text = "\n".join(lines)
    if buttons:
        text += "\nButtons: " + " | ".join(buttons[:60])
    return text[:max_chars]
