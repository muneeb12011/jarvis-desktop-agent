"""
Click self-calibration: measure where Zuvo's clicks really land on THIS screen setup, so grounding.py can correct
them. grounding.py stores and applies the result; this module only measures.

How (Windows only):
1. Open a small borderless test window ("Click check", 480x300) in the middle of the primary monitor, with five
   magenta squares at known places, and the line "Zuvo is checking where its clicks land. Please don't touch the
   mouse."
2. Capture check: take a screenshot exactly as the screen tools do, find each square in it, map its centre through
   the normal screenshot -> desktop maths, and compare with where the square really is.
3. Input check: click the middle of each square through the plain (uncorrected) mouse path; the window records
   where each click arrived, in its own pixels.
4. Fit a straight line per axis (grounding.fit), store it for this exact desktop (monitors, sizes, scales), put the
   mouse back where it was and give the focus back to the window that had it.
Whole run: about 3 seconds, at most 12.

When:
- JARVIS_CALIBRATE=auto (default): 45 s after start-up, then whenever the screen setup changes (a click on a desktop
  with no calibration asks for one). Only while you are away from the mouse and keyboard for 20 s, no task holds
  the screen, Zuvo isn't busy and no full-screen app is in front. Never blocks start-up; no network.
  A failed run waits 30 minutes before trying again on the same setup.
- JARVIS_CALIBRATE=ask: only when you press Settings > Clicks > "Check click accuracy".
- JARVIS_CALIBRATE=off: never measures, and stored calibrations are not used (the plain maths, as before).

Failure modes: not Windows / no Tk -> "unsupported", clicks keep the plain maths; you moved the mouse (the corner
fail-safe) or another window covered the test -> "interrupted", nothing stored; markers not found or points
disagree -> stored as not-ok (not applied) with the reason, shown in Settings.
"""

from __future__ import annotations

import logging
import threading
import time
from typing import Any, Callable

from . import config, grounding

logger = logging.getLogger("jarvis.calibrate")

IDLE_NEEDED = 20.0
FIRST_DELAY = 45.0
CHECK_EVERY = 20.0
RETRY_AFTER = 1800.0
W, H = 480, 300
MARK = 12  # half size of a square, px
TARGETS = [(70, 80), (W - 70, 80), (W // 2, H // 2 + 20), (70, H - 50), (W - 70, H - 50)]

_state: dict[str, Any] = {
    "requested": set(),
    "running": False,
    "failed": {},  # fingerprint -> time of the last failed run
    "last": None,  # last result dict
    "thread": None,
    "busy": None,  # callable -> str ('' when Zuvo is free)
}
_run_lock = threading.Lock()


def mode() -> str:
    m = (config._get("JARVIS_CALIBRATE", "auto") or "auto").strip().lower()
    return m if m in ("auto", "ask", "off") else "auto"


def request(fingerprint: str) -> None:
    """A click happened on a desktop that has no calibration yet: measure when the PC is idle."""
    if fingerprint and mode() == "auto":
        _state["requested"].add(fingerprint)


def wait_until_done(timeout: float = 12.0) -> None:
    """A normal click waits while the test is running (it would land in the test window)."""
    end = time.monotonic() + timeout
    while _state["running"] and time.monotonic() < end:
        time.sleep(0.05)


def running() -> bool:
    return bool(_state["running"])


def last() -> dict | None:
    return _state["last"]


def _why_not_now(force: bool) -> str:
    """'' when a run may start, else why not (in words for Settings)."""
    import sys

    if sys.platform != "win32":
        return "only works on Windows"
    if _state["running"]:
        return "already checking"
    busy = _state["busy"]() if callable(_state["busy"]) else ""
    if busy:
        return f"Zuvo is busy ({busy})"
    try:
        from .screen_lease import LEASE

        if LEASE.holder:
            return f"a task is using the screen ({LEASE.holder})"
    except Exception:
        pass
    from . import winapi

    if not force and winapi.idle_seconds() < IDLE_NEEDED:
        return "you are using the PC"
    fg = winapi.foreground()
    d = grounding.desktop(refresh=True)
    if not force and fg is not None and not winapi.is_jarvis(fg):
        mon = d.monitor_at((fg.rect[0] + fg.rect[2]) / 2, (fg.rect[1] + fg.rect[3]) / 2)
        if mon and (fg.rect[0], fg.rect[1], fg.rect[2], fg.rect[3]) == (mon.left, mon.top, mon.right, mon.bottom):
            return "a full-screen app is in front"
    return ""


def run(force: bool = False) -> dict:
    """Measure now (force: from the Settings button, which is the person asking, so idle isn't needed)."""
    why = _why_not_now(force)
    if why:
        return {**grounding.status(), "ok": False, "ran": False, "reason": why}
    if not _run_lock.acquire(blocking=False):
        return {**grounding.status(), "ok": False, "ran": False, "reason": "already checking"}
    _state["running"] = True
    d = grounding.desktop(refresh=True)
    fp = d.fingerprint()
    try:
        cap, inp, problem = _measure(d)
        if problem:
            _state["failed"][fp] = time.time()
            out = {**grounding.status(), "ok": False, "ran": True, "reason": problem}
        else:
            cal = grounding.fit(fp, cap, inp)
            grounding.save(cal)
            if not cal.ok:
                _state["failed"][fp] = time.time()
            out = {**grounding.status(), "ok": cal.ok, "ran": True, "reason": cal.note}
        _state["requested"].discard(fp)
        logger.info("calibration %s", {k: out.get(k) for k in ("ok", "reason", "capture_error", "input_error", "residual")})
    except Exception as e:  # a broken measurement must never break Zuvo
        logger.warning("calibration failed: %s", e, exc_info=True)
        _state["failed"][fp] = time.time()
        out = {**grounding.status(), "ok": False, "ran": True, "reason": f"couldn't measure ({type(e).__name__})"}
    finally:
        _state["running"] = False
        _run_lock.release()
    _state["last"] = {**out, "at": time.time()}
    return out


def _find_marks(frame, expected: list[tuple[int, int]]) -> list[tuple[float, float] | None]:
    """Centre of each magenta square in the screenshot the model would see, in screenshot pixels.

    Every magenta pixel near the test window goes to the square it is nearest to (where the plain maths expects
    it), so the squares are told apart even when the screenshot is a third of the real size, and an error of up
    to half the distance between two squares is still measured correctly."""
    img = frame.image.convert("RGB")
    w, h = img.size
    guess = [frame.to_image(ex, ey) for ex, ey in expected]
    pad = 60
    box = (
        max(0, min(g[0] for g in guess) - pad), max(0, min(g[1] for g in guess) - pad),
        min(w, max(g[0] for g in guess) + pad + 1), min(h, max(g[1] for g in guess) + pad + 1),
    )
    if box[2] <= box[0] or box[3] <= box[1]:
        return [None] * len(expected)
    crop = img.crop(box)
    cw = crop.size[0]
    sums = [[0.0, 0.0, 0] for _ in guess]
    for i, (r, g, b) in enumerate(crop.getdata()):
        if r > 200 and g < 90 and b > 200:
            x, y = box[0] + i % cw, box[1] + i // cw
            k = min(range(len(guess)), key=lambda j: (guess[j][0] - x) ** 2 + (guess[j][1] - y) ** 2)
            sums[k][0] += x
            sums[k][1] += y
            sums[k][2] += 1
    return [(sx / n, sy / n) if n >= 4 else None for sx, sy, n in sums]


def _measure(d: grounding.Desktop):
    """Runs the test window on this thread. Returns (capture_pairs, input_pairs, problem)."""
    import tkinter as tk

    from . import actuator, capture, winapi

    mon = next((m for m in d.monitors if m.primary), d.monitors[0] if d.monitors else None)
    if mon is None:
        return [], [], "no monitor found"
    gui = actuator.pg()
    mouse_before = tuple(gui.position())
    fg_before = winapi.foreground()
    root = tk.Tk()
    try:
        root.title("Click check")
        root.overrideredirect(True)
        root.attributes("-topmost", True)
        x0, y0 = mon.left + (mon.width - W) // 2, mon.top + (mon.height - H) // 2
        root.geometry(f"{W}x{H}+{x0}+{y0}")
        c = tk.Canvas(root, width=W, height=H, bg="white", highlightthickness=0)
        c.pack()
        c.create_text(W // 2, 26, text="Zuvo is checking where its clicks land.", fill="#222", font=("Segoe UI", 12, "bold"))
        c.create_text(W // 2, 48, text="Please don't touch the mouse (3 seconds).", fill="#444", font=("Segoe UI", 10))
        for tx, ty in TARGETS:
            c.create_rectangle(tx - MARK, ty - MARK, tx + MARK, ty + MARK, fill="#ff00ff", outline="")
        hits: list[tuple[int, int]] = []
        c.bind("<Button-1>", lambda e: hits.append((int(e.x), int(e.y))))
        root.lift()
        root.focus_force()
        deadline = time.monotonic() + 1.0
        while time.monotonic() < deadline:
            root.update()
            time.sleep(0.02)
        ox, oy = c.winfo_rootx(), c.winfo_rooty()
        expected = [(ox + tx, oy + ty) for tx, ty in TARGETS]
        if any(not mon.contains(x, y) for x, y in expected):
            return [], [], "the test window didn't fit on the screen"
        # Capture check: the same screenshot path the screen tools use.
        frame = capture.grab(mon.index)
        marks = _find_marks(frame, expected)
        cap_pairs = [(frame.to_screen(*m), e) for m, e in zip(marks, expected) if m is not None]
        # Input check: the plain mouse path (no correction), then where each click arrived.
        inp_pairs: list = []
        for (tx, ty), (ex, ey) in zip(TARGETS, expected):
            n = len(hits)
            under = winapi.window_at(ex, ey)
            if under is not None and "click check" not in (under.title or "").lower() and int(under.pid) != _pid():
                return [], [], f"another window ('{under.title}') covered the test"
            actuator.raw_click(ex, ey)
            t_end = time.monotonic() + 0.6
            while len(hits) == n and time.monotonic() < t_end:
                root.update()
                time.sleep(0.01)
            if len(hits) > n:
                hx, hy = hits[-1]
                inp_pairs.append(((ex, ey), (ex + hx - tx, ey + hy - ty)))
        if len(cap_pairs) < 3:
            return [], [], f"found only {len(cap_pairs)} of {len(TARGETS)} test marks in the screenshot"
        if len(inp_pairs) < 3:
            return [], [], f"only {len(inp_pairs)} of {len(TARGETS)} test clicks arrived in the test window"
        return cap_pairs, inp_pairs, ""
    except actuator.UserAbort:
        return [], [], "interrupted (the mouse moved to a screen corner)"
    finally:
        try:
            root.destroy()
        except Exception:
            pass
        try:
            gui.moveTo(*mouse_before, duration=0)
        except Exception:
            pass
        if fg_before is not None:
            try:
                winapi.focus(fg_before.hwnd)
            except Exception:
                pass


def _pid() -> int:
    import os

    return os.getpid()


def needed(d: grounding.Desktop | None = None) -> bool:
    if mode() != "auto":
        return False
    d = d or grounding.desktop()
    fp = d.fingerprint()
    if not fp:
        return False
    if time.time() - _state["failed"].get(fp, 0) < RETRY_AFTER:
        return False
    return fp in _state["requested"] or grounding.current(d) is None


def _loop(stop: threading.Event) -> None:
    if stop.wait(FIRST_DELAY):
        return
    while not stop.is_set():
        try:
            if needed() and not _why_not_now(False):
                ex = _state.get("executor")
                # On the one GUI thread, so no screen action can run in the middle of the test.
                ex.submit(run, False).result(timeout=30) if ex is not None else run(False)
        except Exception:
            logger.debug("calibration check failed", exc_info=True)
        if stop.wait(CHECK_EVERY):
            return


def start(busy: Callable[[], str] | None = None, executor=None) -> threading.Event | None:
    """Start the background checker (from main.py's start-up). Returns its stop event, or None when off/not Windows.
    `executor`: the GUI thread pool (agent.UI_POOL) the test runs on."""
    import sys

    _state["busy"] = busy
    _state["executor"] = executor
    if mode() != "auto" or sys.platform != "win32" or _state["thread"] is not None:
        return None
    stop = threading.Event()
    t = threading.Thread(target=_loop, args=(stop,), name="zuvo-calibrate", daemon=True)
    _state["thread"] = t
    t.start()
    return stop
