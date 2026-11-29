"""
Screen tools: see the screen and operate any app with mouse and keyboard.

screenshot() returns the image with every clickable control the app exposes
outlined and numbered. click_element(n) then clicks the exact control. Every
GUI action automatically returns a fresh annotated screenshot, so the model
always sees the result of what it just did without an extra round trip.
"""

from __future__ import annotations

import os
import re
import time
from typing import Any

from PIL import ImageDraw, ImageFont

from .. import actuator, aim, background, capture, grounding, pixel_eyes, uia, winapi
from . import ToolResult, tool

STATE: dict[str, Any] = {"frame": None, "elements": [], "deferred": False, "goal": "", "clicks": []}

# ------------------------------------------------------------------ buttons that undo your work
#
# On the PC, stuck on a LinkedIn message box, Zuvo opened a person's "More" menu and clicked "Remove connection".
# A control whose name removes, deletes, blocks or signs out is only clicked when your own words asked for that
# (the request, or a message you sent during the task). Otherwise it's refused and the model is told to back out.
_DESTRUCTIVE = re.compile(
    r"\b(remove|delete|unfollow|block|report|withdraw|disconnect|unfriend|leave|sign out|log ?out|deactivate|"
    r"close (your )?account|unsubscribe|uninstall|discard|erase|wipe|reset|mute|archive|trash|clear all|"
    r"hatao|delete karo|mitao)\b", re.I)
_ASKED = {
    "remove": r"remove|hata", "delete": r"delete|mita", "unfollow": r"unfollow", "block": r"block", "report": r"report",
    "withdraw": r"withdraw", "disconnect": r"disconnect", "unfriend": r"unfriend", "leave": r"leave",
    "sign out": r"sign ?out|log ?out", "log out": r"sign ?out|log ?out", "logout": r"sign ?out|log ?out",
    "deactivate": r"deactivate", "unsubscribe": r"unsubscribe", "uninstall": r"uninstall", "discard": r"discard",
    "erase": r"erase", "wipe": r"wipe", "reset": r"reset", "mute": r"mute", "archive": r"archive", "trash": r"trash",
    "clear all": r"clear", "hatao": r"remove|hata", "delete karo": r"delete|mita", "mitao": r"delete|mita",
}


def destructive_refusal(name: str, goal: str | None = None) -> str:
    """Why a control named `name` must not be clicked for this request ('' = fine)."""
    if os.environ.get("JARVIS_DESTRUCTIVE_GUARD", "on").lower() == "off":
        return ""
    m = _DESTRUCTIVE.search(name or "")
    if not m:
        return ""
    word = m.group(1).lower()
    goal = STATE.get("goal", "") if goal is None else goal
    pattern = _ASKED.get(word, re.escape(word))
    if word.startswith("close") and "account" in word:
        pattern = r"close (my |the )?account"
    if re.search(pattern, goal or "", re.I):
        return ""
    return (f"Not clicked: '{name[:60]}' would {word} something, and you weren't asked to {word} anything. "
            "Back out instead (Esc, Cancel or the X of the menu or dialog), then carry on with the task.")


_PRESSABLE = {"Button", "MenuItem", "Hyperlink", "SplitButton", "CheckBox", "RadioButton", "TabItem", "ListItem",
              "SeenText"}
# ListItem: menu entries in web pages often come through as list items ("Remove connection" in LinkedIn's menu).


# Clicking the same spot again and again when stuck ("clicked (772,283)" four times on the PC) is refused after two
# tries: look again and use a numbered control, the keyboard, or say what's blocking you.
SAME_SPOT_PX = 14
SAME_SPOT_MAX = 2


def repeat_refusal(x: float, y: float) -> str:
    near = [c for c in STATE.get("clicks", []) if abs(c[0] - x) <= SAME_SPOT_PX and abs(c[1] - y) <= SAME_SPOT_PX]
    if len(near) >= SAME_SPOT_MAX:
        return (f"Not clicked: you already clicked near ({int(x)},{int(y)}) {len(near)} times in this task and it didn't "
                "help. Don't click there again. Take a screenshot and use a numbered control (click_element), try the "
                "keyboard (Esc to close, Tab to move to a button, Enter to press it), or tell the user what's in the way.")
    return ""

_COLORS = ["#ff3b6b", "#18e0ff", "#ffd400", "#7cff4f", "#ff8a00", "#c77dff"]


def _font(size: int):
    for name in ("segoeuib.ttf", "arialbd.ttf", "DejaVuSans-Bold.ttf"):
        try:
            return ImageFont.truetype(name, size)
        except OSError:
            continue
    return ImageFont.load_default()


def set_deferred(on: bool) -> None:
    """While on, actions skip their own screenshot: the agent looks once after the last action of the turn.

    This keeps the numbered controls from the screenshot the model planned against valid for every action in the
    turn (re-numbering after each click made a chained click_element/type_text hit the wrong control), and saves a
    capture plus an accessibility walk per action.
    """
    STATE["deferred"] = bool(on)


def _front() -> None:
    """The person typed the request into the HUD, so it has focus: put the app behind it in front first."""
    try:
        from .. import winapi

        winapi.bring_work_window_forward()
    except Exception:
        pass


def _observe(note: str = "", monitor: int = 1, mark: bool = True) -> ToolResult:
    if STATE.get("deferred"):
        time.sleep(0.12)  # a short settle so the next chained action lands on the updated UI
        return ToolResult(f"{note} (Screen shown after the last action of this turn.)".strip())
    time.sleep(0.35)  # let the UI settle after an action
    _front()
    frame = capture.grab(monitor)
    try:
        frame.target = grounding.target_from(winapi.work_window())  # the window this screenshot is for
    except Exception:
        frame.target = None
    elements = uia.interactive_elements() if mark else []
    seen_note = ""
    if mark and frame.full is not None and pixel_eyes.should_look(len(elements)):
        elements, seen_note = _add_pixel_targets(frame, elements)
    img = frame.image.copy()
    lines: list[str] = []
    if elements:
        draw = ImageDraw.Draw(img)
        font = _font(13)
        for el in elements:
            l_, t_ = frame.to_image(el.rect[0], el.rect[1])
            r_, b_ = frame.to_image(el.rect[2], el.rect[3])
            if r_ < 0 or b_ < 0 or l_ > img.width or t_ > img.height:
                continue
            color = _COLORS[el.id % len(_COLORS)]
            seen = el.control_type in ("SeenText", "SeenIcon")
            draw.rectangle([l_, t_, r_, b_], outline=color, width=1 if seen else 2)
            label = str(el.id)
            tw = draw.textlength(label, font=font)
            draw.rectangle([l_, t_, l_ + tw + 6, t_ + 16], fill=color)
            draw.text((l_ + 3, t_ + 1), label, fill="#000000", font=font)
            cx, cy = frame.to_image(*el.center)
            if el.control_type == "SeenText":
                lines.append(f"[{el.id}] text on screen '{el.name}' at ({cx},{cy})")
            elif el.control_type == "SeenIcon":
                lines.append(f"[{el.id}] icon/shape (no label; check the image) at ({cx},{cy})")
            else:
                lines.append(f"[{el.id}] {el.control_type} '{el.name}' at ({cx},{cy})")
    STATE["frame"] = frame
    STATE["elements"] = elements
    title = uia.foreground_title()
    header = [note] if note else []
    header.append(
        f"Screen {frame.scaled_size[0]}x{frame.scaled_size[1]} pixels: click(x, y) takes pixels of THIS image, "
        f"x from 0 to {frame.scaled_size[0] - 1} and y from 0 to {frame.scaled_size[1] - 1} (not a 0-1000 scale). "
        f"Focused window: '{title or 'unknown'}'."
    )
    if seen_note:
        header.append(seen_note)
    if lines:
        header.append("Clickable controls (prefer click_element with these ids):\n" + "\n".join(lines))
    else:
        header.append("No accessible controls detected - use click(x, y) based on the image.")
    return ToolResult("\n".join(header), image_b64=capture.to_b64_jpeg(img))


def _add_pixel_targets(frame, elements: list) -> tuple[list, str]:
    """The app exposes few controls: read its pixels for text labels and icons, numbered after the real ones."""
    fg = winapi.foreground()
    left, top = frame.offset
    region = (
        fg.rect if fg and not fg.minimized else (left, top, left + frame.original_size[0], top + frame.original_size[1])
    )
    try:
        boxes = pixel_eyes.targets(frame.full, region, frame.offset, [e.rect for e in elements])
    except Exception:
        return elements, ""
    if not boxes:
        return elements, ""
    start = len(elements)
    extra = [
        uia.Element(start + i + 1, b.text, "SeenText" if b.kind == "text" else "SeenIcon", b.rect)
        for i, b in enumerate(boxes)
    ]
    return elements + extra, (
        "This app exposes few accessible controls, so text and icons were read from the pixels "
        f"([{start + 1}] onward). Clicking them uses their exact on-screen position."
    )


def _frame():
    if STATE["frame"] is None:
        STATE["frame"] = capture.grab()
    return STATE["frame"]


OffScreen = grounding.OutOfBounds


def to_pixels(x: float, y: float, size: tuple[int, int]) -> tuple[float, float, str]:
    """The model's point in screenshot pixels (grounding.model_to_shot: 0-1000 grid answers are read as a grid,
    anything else outside the image is refused)."""
    return grounding.model_to_shot(x, y, size)


def _point(x, y, kind: str = "click") -> tuple[tuple[int, int], str]:
    """Model point -> where to send the cursor, checked against the screen, the target window and Zuvo's own
    window, with the calibration applied and the click logged (grounding.resolve). Raises OffScreen."""
    f = _frame()
    r = grounding.resolve(x, y, f, getattr(f, "target", None), kind)
    return r.send, r.note


# Where inside a control to try clicking, as fractions of its visible box: the centre first, then points that
# still land on it when the centre is covered (a sticky header, a pop-up) or empty (a link wrapped over 2 lines).
_TRY = ((0.5, 0.5), (0.5, 0.3), (0.5, 0.7), (0.3, 0.5), (0.7, 0.5), (0.2, 0.25), (0.8, 0.75), (0.15, 0.5), (0.85, 0.5))


def _same(under, el) -> bool:
    """Would a click on `under` (the control at a point) reach `el`? It is el itself or something inside it."""
    if under is None:
        return False
    u, e = tuple(under.rect), tuple(el.rect)
    if u == e:
        return True
    inside = u[0] >= e[0] - 2 and u[1] >= e[1] - 2 and u[2] <= e[2] + 2 and u[3] <= e[3] + 2
    # Some apps answer a hit test with the row or group that holds the control: that still reaches it.
    around = u[0] <= e[0] + 2 and u[1] <= e[1] + 2 and u[2] >= e[2] - 2 and u[3] >= e[3] - 2
    return (inside and (u[2] - u[0]) * (u[3] - u[1]) > 0) or (around and under.control_type not in _COVERS)


# Hit-test answers that mean something lies on top of the page (a modal, a menu), even when they span the control.
_COVERS = {"Menu", "ToolTip"}


def _visible(rect: tuple, view: tuple | None) -> tuple:
    """The part of a control inside the window (a post half below the fold is clicked on its visible half)."""
    if not view:
        return tuple(rect)
    l, t, r, b = rect
    cl, ct, cr, cb = max(l, view[0]), max(t, view[1]), min(r, view[2]), min(b, view[3])
    return (cl, ct, cr, cb) if cr - cl >= 4 and cb - ct >= 4 else tuple(rect)


def hit_point(el, view: tuple | None = None, at=None) -> tuple[int, int, str]:
    """The point to click on a control: its visible centre when a hit test there finds the control, otherwise the
    first point in it that does. (x, y, note). Controls read from pixels (SeenText/SeenIcon) and machines where
    the hit test can't run keep the centre."""
    at = at or uia.element_at
    l, t, r, b = _visible(el.rect, view)
    cx, cy = (l + r) // 2, (t + b) // 2
    if el.control_type in ("SeenText", "SeenIcon"):
        return cx, cy, ""
    first = None
    for fx, fy in _TRY:
        x, y = int(l + (r - l) * fx), int(t + (b - t) * fy)
        under = at(x, y)
        if under is None and first is None:
            return cx, cy, ""  # no hit test here (not Windows, or UIA failed): keep the centre
        first = first or under
        if _same(under, el):
            return x, y, "" if (fx, fy) == (0.5, 0.5) else " (its centre was covered, so I clicked a visible part of it)"
    blocker = getattr(first, "name", "") or getattr(first, "control_type", "") or "something else"
    raise OffScreen(f"[{el.id}] '{el.name}' is covered by '{blocker[:40]}' right now (a pop-up or a sticky bar). "
                    "Close or scroll it out of the way, then take a new screenshot.")


def _element_point(el, kind: str = "click_element") -> tuple[int, int]:
    """A numbered control's point (already desktop pixels), checked like a click."""
    f = STATE.get("frame")
    target = getattr(f, "target", None) if f is not None else None
    x, y = el.center
    if target is not None:
        now = grounding._window_now(target)
        if now is not None and tuple(now.rect) != tuple(target.rect):
            r0, r1 = target.rect, tuple(int(v) for v in now.rect)
            if (r0[2] - r0[0], r0[3] - r0[1]) != (r1[2] - r1[0], r1[3] - r1[1]):
                reason = f"'{target.title}' changed size since the screenshot. Take a new screenshot."
                grounding.log_refused(kind, (x, y), None, reason)
                raise OffScreen(reason)
            x, y = x + r1[0] - r0[0], y + r1[1] - r0[1]
            target = grounding.Target(target.hwnd, target.pid, target.title, r1, target.app)
    dx, dy = x - el.center[0], y - el.center[1]  # the window moved: shift the control with it
    moved = uia.Element(getattr(el, "id", 0), getattr(el, "name", ""), getattr(el, "control_type", ""),
                        (el.rect[0] + dx, el.rect[1] + dy, el.rect[2] + dx, el.rect[3] + dy), getattr(el, "aid", ""))
    view = tuple(target.rect) if target is not None else None
    x, y, STATE["hit_note"] = hit_point(moved, view)
    why = grounding.check_point(x, y, target)
    if why:
        grounding.log_refused(kind, (x, y), None, why)
        raise OffScreen(why)
    return grounding.physical_send(x, y, kind)


def _snap(physical, frame) -> "aim.Snap":
    """A near-miss next to a numbered control goes to that control's centre (aim.snap)."""
    els = STATE.get("elements") or []
    if not els:
        return aim.Snap(None)
    try:
        per_px = frame.original_size[0] / max(1, frame.scaled_size[0])
        area = float(frame.original_size[0] * frame.original_size[1])
        base = getattr(frame, "zoom_of", None)
        if base is not None:
            area = float(base.original_size[0] * base.original_size[1])
        return aim.snap(physical[0], physical[1], els, aim.snap_px() * per_px, area)
    except Exception:
        return aim.Snap(None)


@tool(
    "screenshot",
    "Look at the screen. Returns the image with clickable controls outlined and numbered. "
    "Use before interacting with any app's UI.",
    {"monitor": {"type": "integer", "description": "1 = primary (default)"}},
    category="screen",
    ui_thread=True,
)
def screenshot(monitor: int = 1) -> ToolResult:
    STATE["deferred"] = False
    return _observe(monitor=monitor)


@tool(
    "click_element",
    "Click a numbered control from the latest screenshot. Most reliable way to click.",
    {"id": {"type": "integer"}, "button": {"type": "string", "enum": ["left", "right"]}, "double": {"type": "boolean"}},
    ["id"],
    category="screen",
    ui_thread=True,
    mutates=True,
)
def click_element(id: int, button: str = "left", double: bool = False) -> ToolResult:  # noqa: A002
    match = next((e for e in STATE["elements"] if e.id == int(id)), None)
    if not match:
        return ToolResult(f"No element [{id}] in the latest screenshot. Take a new screenshot.", ok=False)
    why = destructive_refusal(match.name) if match.control_type not in ("Edit", "Document", "ComboBox") else ""
    if why:
        return ToolResult(why, ok=False)
    if button == "left":
        how = background.press(match.rect, match.name, match.control_type, double)
        if how:  # background mode: pressed through UI Automation, your mouse didn't move
            return _observe(f"Pressed [{id}] {match.control_type} '{match.name}' without the mouse ({how}).")
    try:
        x, y = _element_point(match)
    except OffScreen as e:
        return ToolResult(f"Not clicked: {e}", ok=False)
    actuator.click(x, y, button=button, clicks=2 if double else 1, checked=True)
    return _observe(f"Clicked [{id}] {match.control_type} '{match.name}'.{STATE.pop('hit_note', '')}")


@tool(
    "click",
    "Click at x,y: pixels of the latest screenshot (its size is in the screenshot text; not a 0-1000 grid). "
    "Use only when there is no numbered control for the target.",
    {
        "x": {"type": "integer"},
        "y": {"type": "integer"},
        "button": {"type": "string", "enum": ["left", "right", "middle"]},
        "double": {"type": "boolean"},
    },
    ["x", "y"],
    category="screen",
    ui_thread=True,
    mutates=True,
)
def click(x: int, y: int, button: str = "left", double: bool = False) -> ToolResult:
    why = repeat_refusal(x, y)
    if why:
        return ToolResult(why, ok=False)
    f = _frame()
    try:
        r = grounding.resolve(x, y, f, getattr(f, "target", None), "click")
    except OffScreen as e:
        return ToolResult(f"Not clicked: {e}", ok=False)
    (sx, sy), note = r.send, r.note
    snapped = _snap(r.physical, f)
    if snapped.element is not None:
        el = snapped.element
        why = destructive_refusal(el.name) if el.control_type not in ("Edit", "Document", "ComboBox") else ""
        if why:
            return ToolResult(why, ok=False)
        try:
            sx, sy = _element_point(el, "click_snap")
        except OffScreen:
            sx, sy = r.send  # the control can't be reached as it was: click the point itself
            snapped = aim.Snap(None)
    note += snapped.note
    under = uia.element_at(sx, sy)
    kind = getattr(under, "control_type", "") or ""
    why = destructive_refusal(getattr(under, "name", "") or "") if kind in _PRESSABLE else ""
    if why:
        return ToolResult(why, ok=False)
    STATE.setdefault("clicks", []).append((float(x), float(y)))
    actuator.click(sx, sy, button=button, clicks=2 if double else 1, checked=True)
    return _observe(f"Clicked at ({x},{y}).{note}")


def _find_on_screen(text: str, kind: str = "") -> tuple[list, list, str]:
    """Controls whose label matches, from the latest screenshot first, then a deeper accessibility walk, then text
    read from the pixels of the window. (matches, ties, where they came from)."""
    matches, ties = aim.find_text(text, STATE.get("elements") or [], kind=kind)
    if ties:
        return matches, ties, "screenshot"
    try:
        deep = uia.interactive_elements(max_elements=500, time_budget=2.5, scan=900)
    except Exception:
        deep = []
    matches, ties = aim.find_text(text, deep, kind=kind)
    if ties:
        return matches, ties, "accessibility"
    if kind and kind.lower() not in ("seentext", "text"):
        return [], [], ""
    try:
        f = capture.grab()
        fg = winapi.work_window() or winapi.foreground()
        left, top = f.offset
        region = fg.rect if fg and not fg.minimized else (left, top, left + f.original_size[0], top + f.original_size[1])
        boxes = pixel_eyes.targets(f.full, region, f.offset, [])
        seen = [uia.Element(9000 + i, b.text, "SeenText", b.rect) for i, b in enumerate(boxes) if b.kind == "text"]
    except Exception:
        seen = []
    matches, ties = aim.find_text(text, seen)
    return matches, ties, "pixels" if ties else ""


@tool(
    "click_text",
    "Click a control by its visible label, e.g. 'Send', 'Save as', 'Accept all'. Works in any app or website: it "
    "finds the label in the app's controls or, failing that, reads it from the screen. Use it when you know the "
    "label but there is no numbered control for it, instead of guessing x,y. If the label appears more than once, "
    "nth picks which one in reading order (1 = first).",
    {
        "text": {"type": "string"},
        "nth": {"type": "integer", "description": "1-based, among equally good matches in reading order"},
        "kind": {"type": "string", "description": "optional control type, e.g. Button, Hyperlink, MenuItem, Edit"},
        "button": {"type": "string", "enum": ["left", "right"]},
        "double": {"type": "boolean"},
    },
    ["text"],
    category="screen",
    ui_thread=True,
    mutates=True,
)
def click_text(text: str, nth: int | None = None, kind: str = "", button: str = "left", double: bool = False) -> ToolResult:
    _front()
    _, ties, where = _find_on_screen(text, kind)
    if not ties:
        return ToolResult(f"Didn't find a control labelled '{text}' on screen. Take a screenshot and check the label, "
                          "scroll it into view, or use click_element.", ok=False)
    if nth is not None and not (1 <= int(nth) <= len(ties)):
        return ToolResult(f"'{text}' matches {len(ties)} control(s); nth must be 1 to {len(ties)}.", ok=False)
    el = ties[(int(nth) - 1) if nth else 0]
    why = destructive_refusal(el.name) if el.control_type not in ("Edit", "Document", "ComboBox") else ""
    if why:
        return ToolResult(why, ok=False)
    try:
        x, y = _element_point(el, "click_text")
    except OffScreen as e:
        return ToolResult(f"Not clicked: {e}", ok=False)
    actuator.click(x, y, button=button, clicks=2 if double else 1, checked=True)
    more = ""
    if len(ties) > 1 and nth is None:
        more = f" ('{text}' is on screen {len(ties)} times; I clicked the first. Pass nth to pick another.)"
    src = {"pixels": " (read from the screen pixels)", "accessibility": "", "screenshot": ""}.get(where, "")
    return _observe(f"Clicked {el.control_type} '{el.name}'{src}.{more}")


@tool(
    "zoom",
    "Look closer at part of the latest screenshot: x1,y1 to x2,y2 in its pixels. Returns a sharp, enlarged close-up; "
    "a click(x, y) or drag right after uses the CLOSE-UP's pixels. Use it before clicking something small (a tiny "
    "icon, a checkbox, a spot on a map or canvas) that has no numbered control.",
    {"x1": {"type": "integer"}, "y1": {"type": "integer"}, "x2": {"type": "integer"}, "y2": {"type": "integer"}},
    ["x1", "y1", "x2", "y2"],
    category="screen",
    ui_thread=True,
)
def zoom(x1: int, y1: int, x2: int, y2: int) -> ToolResult:
    base = _frame()
    base = getattr(base, "zoom_of", None) or base
    box = aim.zoom_region(x1, y1, x2, y2, base.scaled_size)
    z = aim.zoom_frame(base, box)
    img = z.image.copy()
    draw = ImageDraw.Draw(img)
    font = _font(14)
    lines = []
    for el in STATE.get("elements") or []:
        l_, t_ = z.to_image(el.rect[0], el.rect[1])
        r_, b_ = z.to_image(el.rect[2], el.rect[3])
        if r_ < 0 or b_ < 0 or l_ >= img.width or t_ >= img.height:
            continue
        color = _COLORS[el.id % len(_COLORS)]
        draw.rectangle([l_, t_, r_, b_], outline=color, width=2)
        draw.text((l_ + 3, t_ + 1), str(el.id), fill=color, font=font)
        cx, cy = z.to_image(*el.center)
        lines.append(f"[{el.id}] {el.control_type} '{el.name}' at ({cx},{cy}) in the close-up")
    STATE["frame"] = z
    w, h = z.scaled_size
    text = (f"Close-up of ({box[0]},{box[1]})-({box[2]},{box[3]}) of the screenshot, enlarged to {w}x{h}. Your next "
            f"click(x, y) uses THIS image's pixels (x 0-{w - 1}, y 0-{h - 1}). Numbered controls keep their ids.")
    if lines:
        text += "\n" + "\n".join(lines[:40])
    return ToolResult(text, image_b64=capture.to_b64_jpeg(img))


@tool(
    "type_text",
    "Type text into whatever has keyboard focus. Check the focused window first so you never type into an "
    "existing document by accident. Optionally click a numbered field first and/or press Enter after.",
    {"text": {"type": "string"}, "element_id": {"type": "integer"}, "press_enter": {"type": "boolean"}},
    ["text"],
    category="screen",
    ui_thread=True,
    mutates=True,
)
def type_text(text: str, element_id: int | None = None, press_enter: bool = False) -> ToolResult:
    if element_id is None:
        _front()  # typing must never land in the HUD's own box
    if element_id is not None:
        match = next((e for e in STATE["elements"] if e.id == int(element_id)), None)
        if match and not press_enter and background.fill(match.rect, match.name, text):
            # background mode: the box was filled through UI Automation, no keyboard and no focus change
            return _observe(f"Filled [{element_id}] '{match.name}' with {len(text)} characters without the keyboard.")
        if match:
            try:
                pos = _element_point(match, "type_text")
            except OffScreen as e:
                return ToolResult(f"Not typed: {e}", ok=False)
            actuator.click(*pos, checked=True)
            time.sleep(0.15)
    actuator.type_text(text)
    check = ""
    if press_enter:
        box = uia.focused_element()
        before = uia.focused_value()
        actuator.hotkey(["enter"])
        check = send_check(text, before)
        if "still-in-box" in check:
            check = send_with_button(text, box) or check
    return _observe(f"Typed {len(text)} characters{' and pressed Enter' if press_enter else ''}.{check}")


_SEND_NAMES = re.compile(r"^(send|send now|send message|send reply|post|reply|bhejo|bhejein|بھیجیں)$", re.I)


def send_with_button(text: str, box=None) -> str:
    """Enter left the text in the box (LinkedIn's message box does that): find the box's own Send button and press
    it, then check the box again. '' when there is no such button or it didn't help. JARVIS_SEND_BUTTON=off."""
    if os.environ.get("JARVIS_SEND_BUTTON", "on").lower() == "off":
        return ""
    try:
        found = uia.interactive_elements(max_elements=400, time_budget=2.0, scan=400)
    except Exception:
        return ""
    buttons = [e for e in found if e.control_type in ("Button", "Hyperlink") and _SEND_NAMES.match((e.name or "").strip())]
    if not buttons:
        return ""
    box_rect = uia.rect_of(box) if box is not None else None
    if box_rect:
        bx, by = box_rect[2], box_rect[3]  # the box's bottom-right corner: a Send button sits next to it
        buttons.sort(key=lambda e: (e.center[0] - bx) ** 2 + (e.center[1] - by) ** 2)
    else:
        buttons = buttons[::-1]  # no box: the last one on the page (the open message box)
    pick = buttons[0]
    try:
        x, y = grounding.physical_send(*pick.center, "send_button")  # the HUD steps aside if it covers the button
    except Exception:
        return ""
    actuator.click(x, y, checked=True)
    time.sleep(0.8)
    after = uia.value_of(box) if box is not None else None
    t = " ".join(text.split())[:200]
    if after is not None and t and t not in " ".join(after.split()):
        return (f" [send-check: cleared] Enter didn't send it, so I pressed the '{pick.name}' button: the box is empty "
                "now, so it was sent. [send-trick: enter-fails]")
    if after is not None and t and t in " ".join(after.split()):
        return (f" [send-check: still-in-box] Enter didn't send it and neither did the '{pick.name}' button: the text "
                "is still in the box, so it was NOT sent.")
    return f" [send-check: unknown] Enter didn't send it, so I pressed the '{pick.name}' button. Check the screen."


def send_check(text: str, before: str | None, wait: float = 0.6) -> str:
    """Hard evidence for "was it sent?": a chat box that held the text and is empty after Enter sent it; a box
    that still holds it did not. Apps that don't expose the box's text give 'unknown' (never a guess)."""
    if before is None:
        return " [send-check: unknown]"
    time.sleep(wait)
    after = uia.focused_value()
    t = " ".join(text.split())[:200]
    if after is not None and t and t in " ".join(after.split()):
        return " [send-check: still-in-box] The text is still in the box, so it was NOT sent."
    if t and t in " ".join(before.split()) and after is not None and not after.strip():
        return " [send-check: cleared] The box emptied after Enter."
    return " [send-check: unknown]"


@tool(
    "press_keys",
    "Press a key or a shortcut, e.g. ['enter'], ['ctrl','s'], ['alt','tab'], ['win'].",
    {"keys": {"type": "array", "items": {"type": "string"}}},
    ["keys"],
    category="screen",
    ui_thread=True,
    mutates=True,
)
def press_keys(keys: list[str]) -> ToolResult:
    _front()
    norm = actuator.normalize_keys(keys)
    box = uia.focused_element() if norm == ["enter"] else None
    before = uia.focused_value() if norm == ["enter"] else None
    actuator.hotkey(keys)
    check = send_check(before, before) if before and before.strip() else ""
    if "still-in-box" in check and before:
        check = send_with_button(before, box) or check
    return _observe(f"Pressed {'+'.join(norm)}.{check}")


@tool(
    "scroll",
    "Scroll the mouse wheel (negative = down). Optionally over a point first.",
    {
        "amount": {"type": "integer", "description": "e.g. -5 (down) or 5 (up), in notches"},
        "x": {"type": "integer"},
        "y": {"type": "integer"},
    },
    ["amount"],
    category="screen",
    ui_thread=True,
)
def scroll(amount: int, x: int | None = None, y: int | None = None) -> ToolResult:
    _front()
    if x is not None and y is not None:
        try:
            pos, _ = _point(x, y, "scroll")
        except OffScreen as e:
            return ToolResult(f"Not scrolled: {e}", ok=False)
    else:
        pos = (None, None)
    actuator.scroll(int(amount) * 120, *pos, checked=pos[0] is not None)
    return _observe(f"Scrolled {amount}.")


@tool(
    "drag",
    "Drag from one point to another (latest screenshot coordinates).",
    {"x1": {"type": "integer"}, "y1": {"type": "integer"}, "x2": {"type": "integer"}, "y2": {"type": "integer"}},
    ["x1", "y1", "x2", "y2"],
    category="screen",
    ui_thread=True,
    mutates=True,
)
def drag(x1: int, y1: int, x2: int, y2: int) -> ToolResult:
    try:
        a, n1 = _point(x1, y1, "drag")
        b, n2 = _point(x2, y2, "drag")
    except OffScreen as e:
        return ToolResult(f"Not dragged: {e}", ok=False)
    actuator.drag(*a, *b, checked=True)
    return _observe("Dragged." + (n1 or n2))


@tool(
    "wait",
    "Wait for something to load (max 15s), then look at the screen again.",
    {"seconds": {"type": "number"}},
    ["seconds"],
    category="screen",
    ui_thread=True,
)
def wait(seconds: float) -> ToolResult:
    time.sleep(max(0.2, min(float(seconds), 15)))
    return _observe(f"Waited {seconds}s.")
