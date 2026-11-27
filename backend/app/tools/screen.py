"""
Screen tools: see the screen and operate any app with mouse and keyboard.

screenshot() returns the image with every clickable control the app exposes
outlined and numbered. click_element(n) then clicks the exact control. Every
GUI action automatically returns a fresh annotated screenshot, so the model
always sees the result of what it just did without an extra round trip.
"""

from __future__ import annotations

import time
from typing import Any

from PIL import ImageDraw, ImageFont

from .. import actuator, capture, grounding, pixel_eyes, uia, winapi
from . import ToolResult, tool

STATE: dict[str, Any] = {"frame": None, "elements": [], "deferred": False}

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


def _element_point(el, kind: str = "click_element") -> tuple[int, int]:
    """A numbered control's centre (already desktop pixels), checked like a click."""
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
    why = grounding.check_point(x, y, target)
    if why:
        grounding.log_refused(kind, (x, y), None, why)
        raise OffScreen(why)
    return grounding.physical_send(x, y, kind)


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
    try:
        x, y = _element_point(match)
    except OffScreen as e:
        return ToolResult(f"Not clicked: {e}", ok=False)
    actuator.click(x, y, button=button, clicks=2 if double else 1, checked=True)
    return _observe(f"Clicked [{id}] {match.control_type} '{match.name}'.")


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
    try:
        (sx, sy), note = _point(x, y)
    except OffScreen as e:
        return ToolResult(f"Not clicked: {e}", ok=False)
    actuator.click(sx, sy, button=button, clicks=2 if double else 1, checked=True)
    return _observe(f"Clicked at ({x},{y}).{note}")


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
        before = uia.focused_value()
        actuator.hotkey(["enter"])
        check = send_check(text, before)
    return _observe(f"Typed {len(text)} characters{' and pressed Enter' if press_enter else ''}.{check}")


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
    before = uia.focused_value() if norm == ["enter"] else None
    actuator.hotkey(keys)
    check = send_check(before, before) if before and before.strip() else ""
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
