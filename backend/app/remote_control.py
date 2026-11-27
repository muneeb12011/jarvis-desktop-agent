"""
Desktop controls from the phone: the PC's main buttons, plus tap/type/keys on the live screen.

Everything here is a fixed, named action (no free-form commands), runs on the agent's one UI thread so it never
interleaves with Zuvo's own clicks, and is written to the tamper-evident action log. Rules:

- Lockdown (policy.locked) refuses everything except "lock_pc" and "stop_all".
- While an agent holds the screen (screen_lease), taps, typing and keys are refused so the phone can't fight a
  running task; press Stop first.
- Tap/type/keys ("remote input") can be switched off on the PC with JARVIS_MOBILE_REMOTE_INPUT=0. Typing is
  capped at 2000 characters; key combos must be on the allowlist below (no Win+R, no Ctrl+Alt+Del style tricks).
"""

from __future__ import annotations

import logging
import sys

from . import audit, config, policy

logger = logging.getLogger(__name__)

REMOTE_INPUT = config._get_bool("JARVIS_MOBILE_REMOTE_INPUT", True)  # type: ignore[attr-defined]

# name -> (keys to press, label). Pressed as a hotkey.
BUTTONS: dict[str, tuple[list[str], str]] = {
    "volume_up": (["volumeup"], "Volume up"),
    "volume_down": (["volumedown"], "Volume down"),
    "mute": (["volumemute"], "Mute"),
    "play_pause": (["playpause"], "Play / pause"),
    "next_track": (["nexttrack"], "Next track"),
    "prev_track": (["prevtrack"], "Previous track"),
    "show_desktop": (["win", "d"], "Show desktop"),
    "switch_window": (["alt", "tab"], "Switch window"),
    "task_view": (["win", "tab"], "Task view"),
    "minimize": (["win", "down"], "Minimize window"),
    "maximize": (["win", "up"], "Maximize window"),
}

# Keys and combos the phone's keyboard row may send.
ALLOWED_KEYS = {
    "enter",
    "esc",
    "tab",
    "backspace",
    "delete",
    "space",
    "up",
    "down",
    "left",
    "right",
    "home",
    "end",
    "pageup",
    "pagedown",
    "f5",
    "f11",
    "ctrl+c",
    "ctrl+v",
    "ctrl+x",
    "ctrl+z",
    "ctrl+y",
    "ctrl+a",
    "ctrl+s",
    "ctrl+f",
    "ctrl+t",
    "ctrl+w",
    "ctrl+tab",
    "ctrl+shift+tab",
    "ctrl+l",
    "ctrl+n",
    "alt+left",
    "alt+right",
    "shift+tab",
}

ACTIONS = ["lock_pc", "stop_all", "tap", "type", "key", "scroll", *BUTTONS]


def buttons() -> list[dict]:
    return [{"id": k, "label": v[1]} for k, v in BUTTONS.items()]


def _screen_busy() -> str:
    try:
        from .screen_lease import LEASE

        return str(LEASE.holder or "")
    except Exception:
        return ""


def lock_workstation() -> bool:
    if sys.platform != "win32":
        return False
    import ctypes

    return bool(ctypes.windll.user32.LockWorkStation())


def check(action: str, args: dict) -> str | None:
    """A refusal message, or None if the action may run."""
    if action not in ACTIONS:
        return "That control isn't available."
    if policy.locked() and action not in ("lock_pc", "stop_all"):
        return "Zuvo is locked. Unlock it at the PC first."
    if action in ("tap", "type", "key", "scroll") and not REMOTE_INPUT:
        return "Tapping and typing from the phone are switched off on the PC (JARVIS_MOBILE_REMOTE_INPUT=0)."
    if action in ("tap", "type", "key", "scroll", *BUTTONS) and _screen_busy():
        return f"Zuvo is using the screen right now ({_screen_busy()}). Press Stop first."
    if action == "key":
        combo = str(args.get("keys", "")).lower().replace(" ", "")
        if combo not in ALLOWED_KEYS:
            return "That key isn't allowed from the phone."
    if action == "type" and not str(args.get("text", "")):
        return "Nothing to type."
    return None


def _point(args: dict) -> tuple[int, int]:
    """A tap at (fx, fy) as fractions 0..1 of the monitor the phone is viewing -> desktop pixels."""
    from . import grounding

    n = max(1, min(8, int(args.get("monitor", 1) or 1)))
    d = grounding.desktop()
    mon = next((m for m in d.monitors if m.index == n), None) or (d.monitors[0] if d.monitors else None)
    if mon is None:
        raise grounding.OutOfBounds("I can't see any screen on the PC.")
    # Outside 0..1 is refused (grounding), never pulled back onto the edge of the screen.
    return grounding.monitor_fraction_to_physical(args.get("x", 0.5), args.get("y", 0.5), mon)


def run(action: str, args: dict, who: str = "phone") -> str:
    """Do it (on the UI thread). Returns a short line for the phone."""
    from . import actuator

    log_args = {k: v for k, v in args.items() if k != "text"}
    if action == "lock_pc":
        ok = lock_workstation()
        audit.record("remote", "lock_pc", {}, ok, "", who)
        return "PC locked." if ok else "Couldn't lock the PC from here."
    if action in BUTTONS:
        keys, label = BUTTONS[action]
        actuator.hotkey(keys)
        audit.record("remote", action, {}, True, "", who)
        return f"{label}."
    if action == "tap":
        from . import grounding

        try:
            x, y = _point(args)
            clicks = 2 if args.get("double") else 1
            button = "right" if args.get("right") else "left"
            actuator.click(x, y, button=button, clicks=clicks)
        except (grounding.OutOfBounds, actuator.OffScreen, TypeError, ValueError) as e:
            audit.record("remote", "tap", log_args, False, str(e)[:200], who)
            return f"Not tapped: {e}"
        audit.record("remote", "tap", {**log_args, "px": x, "py": y}, True, "", who)
        return "Tapped."
    if action == "scroll":
        amount = max(-30, min(30, int(args.get("amount", -5))))
        actuator.scroll(amount * 100)
        audit.record("remote", "scroll", {"amount": amount}, True, "", who)
        return "Scrolled."
    if action == "type":
        text = str(args.get("text", ""))[:2000]
        actuator.type_text(text)
        if args.get("enter"):
            actuator.hotkey(["enter"])
        audit.record("remote", "type", {"chars": len(text)}, True, "", who)
        return f"Typed {len(text)} characters."
    if action == "key":
        combo = str(args.get("keys", "")).lower().replace(" ", "")
        actuator.hotkey(combo.split("+"))
        audit.record("remote", "key", {"keys": combo}, True, "", who)
        return f"Pressed {combo}."
    return "Done."
