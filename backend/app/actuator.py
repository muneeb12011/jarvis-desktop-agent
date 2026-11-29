"""
Actuator: the only module allowed to touch the real mouse and keyboard.
Every input goes through here so it's easy to audit or gate.

pyautogui is imported lazily because merely importing it needs a display,
which would break headless CI.
"""

from __future__ import annotations

import time


class UserAbort(Exception):
    """The user slammed the mouse into a screen corner (pyautogui failsafe)."""


def rescale_point(x: int, y: int, scaled_size, original_size) -> tuple[int, int]:
    """Map a coordinate in scaled-image space back to real screen pixels (grounding.py owns the maths)."""
    from . import grounding

    return grounding.shot_to_physical(x, y, scaled_size, original_size, (0, 0))


class OffScreen(ValueError):
    """A mouse action was refused because its point is not on a screen (or is on Zuvo's own window)."""


def _place(x: int, y: int, checked: bool, kind: str) -> tuple[int, int]:
    """Every point the mouse goes to passes here. `checked` = grounding.resolve already checked it and applied the
    calibration; otherwise check it now (screen bounds, Zuvo's own window) and correct it. Never clamps."""
    from . import calibrate, grounding

    if calibrate.running():
        calibrate.wait_until_done()  # the click test owns the mouse for its 3 seconds
    if checked:
        return int(x), int(y)

    try:
        return grounding.physical_send(x, y, kind)
    except grounding.OutOfBounds as e:
        raise OffScreen(str(e)) from e


_pyautogui = None


def pg():
    global _pyautogui
    if _pyautogui is None:
        import pyautogui  # noqa: PLC0415

        pyautogui.FAILSAFE = True
        pyautogui.PAUSE = 0.04
        _pyautogui = pyautogui
    return _pyautogui


KEY_ALIASES = {
    "windows": "win",
    "super": "win",
    "meta": "win",
    "cmd": "win",
    "command": "win",
    "start": "win",
    "control": "ctrl",
    "return": "enter",
    "escape": "esc",
    "del": "delete",
    "ins": "insert",
    "pgup": "pageup",
    "pgdn": "pagedown",
    "page_up": "pageup",
    "page_down": "pagedown",
    "arrowup": "up",
    "arrowdown": "down",
    "arrowleft": "left",
    "arrowright": "right",
    "option": "alt",
    "spacebar": "space",
    "bksp": "backspace",
}


def normalize_keys(keys: list[str] | str) -> list[str]:
    if isinstance(keys, str):
        keys = [k for k in keys.replace("+", " ").split() if k]
    return [KEY_ALIASES.get(k.lower().strip(), k.lower().strip()) for k in keys]


def _guard(fn, *args, **kwargs):
    gui = pg()
    try:
        return fn(*args, **kwargs)
    except gui.FailSafeException as e:
        raise UserAbort("Failsafe triggered (mouse moved to a screen corner).") from e


class _borrowed:
    """Background mode (background.py): wait until you're idle before real input, note where Zuvo left the
    mouse after it, and (for mouse steps) put your cursor back where you had it. Does nothing when it's off."""

    def __init__(self, give_back: bool = True):
        self.back = give_back

    def __enter__(self):
        from . import background

        self.bg = background
        background.before_input()
        return self

    def __exit__(self, *exc):
        self.bg.after_input()
        if self.back:
            self.bg.give_back()
        return False


def click(x: int, y: int, button: str = "left", clicks: int = 1, *, checked: bool = False) -> None:
    x, y = _place(x, y, checked, "click")
    gui = pg()
    with _borrowed():
        _guard(gui.moveTo, x, y, duration=0.12)
        _guard(gui.click, x, y, clicks=clicks, interval=0.08, button=button)


def drag(x1: int, y1: int, x2: int, y2: int, *, checked: bool = False) -> None:
    x1, y1 = _place(x1, y1, checked, "drag")
    x2, y2 = _place(x2, y2, checked, "drag")
    gui = pg()
    with _borrowed():
        _guard(gui.moveTo, x1, y1, duration=0.1)
        _guard(gui.dragTo, x2, y2, duration=0.5, button="left")


def raw_click(x: int, y: int) -> None:
    """Calibration only (calibrate.py): click exactly here, with no correction, to measure where it lands.
    Still refuses points off every screen."""
    from . import grounding

    why = grounding.check_point(x, y, None)
    if why and "off every screen" in why:
        raise OffScreen(why)
    gui = pg()
    _guard(gui.moveTo, int(x), int(y), duration=0.05)
    _guard(gui.click, int(x), int(y))


def type_text(text: str) -> None:
    """pyautogui.write drops non-ASCII characters and is slow, so anything
    long or non-ASCII is pasted through the clipboard (then restored)."""
    with _borrowed(give_back=False):
        _type(text)


def _type(text: str) -> None:
    gui = pg()
    if text.isascii() and len(text) <= 40 and "\n" not in text:
        _guard(gui.write, text, interval=0.015)
        return
    import pyperclip

    try:
        previous = pyperclip.paste()
    except Exception:
        previous = None
    pyperclip.copy(text)
    _guard(gui.hotkey, "ctrl", "v")
    time.sleep(0.25)
    if previous is not None:
        try:
            pyperclip.copy(previous)
        except Exception:
            pass


def hotkey(keys: list[str]) -> None:
    gui = pg()
    keys = normalize_keys(keys)
    with _borrowed(give_back=False):
        if len(keys) == 1:
            _guard(gui.press, keys[0])
        else:
            _guard(gui.hotkey, *keys, interval=0.05)


def scroll(amount: int, x: int | None = None, y: int | None = None, *, checked: bool = False) -> None:
    gui = pg()
    if x is not None and y is not None:
        x, y = _place(x, y, checked, "scroll")
    with _borrowed():
        if x is not None and y is not None:
            _guard(gui.moveTo, x, y, duration=0.1)
        _guard(gui.scroll, amount)
