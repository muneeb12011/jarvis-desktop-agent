"""
Screen grounding: the ONE place that turns a point into real mouse pixels.

Spaces (all integer pixels unless said otherwise):
  model       what the model answers: pixels of the screenshot it saw, or (some models) a 0-1000 grid
  screenshot  pixels of the downsized image the model saw (capture.Frame.scaled_size)
  physical    real desktop pixels, the space of the mouse, UI Automation rectangles and window rectangles. The
              process is per-monitor DPI aware (platform_utils.enable_dpi_awareness), so 100%..200% scaling
              doesn't change this space; monitors left of / above the primary have negative coordinates
  logical     96-DPI pixels of a DPI-unaware program: physical = logical * scale of that monitor
  window      fractions 0..1 of a window's rectangle (recorded skills replay clicks this way)

Flow of one click (resolve()):
  model -> screenshot (0-1000 grid read as a grid; anything else outside the image REFUSED)
        -> physical (frame offset + scale; then the capture correction a calibration measured)
        -> window moved since the screenshot? same size: follow it; resized or gone: REFUSED
        -> outside every monitor: REFUSED; outside the target window (and not a menu/popup of the same app): REFUSED;
           on Zuvo's own window: REFUSED
        -> input correction a calibration measured (where the OS really puts the cursor) -> sent to actuator
Nothing is ever clamped into range: a point that doesn't fit is an error the model sees and can fix.
Every resolved or refused click is logged (logger "jarvis.grounding", with the trace id) and put on the tool's span.

Calibration (calibrate.py measures, this module stores and applies): per axis, a straight-line fix
  capture:  true = c * mapped + d    (the screenshot -> physical mapping was off)
  input:    landed = a * sent + b    (the OS put the cursor somewhere else than asked)
stored per desktop fingerprint (every monitor's position, size and scale) in DATA_DIR/calibration.json. A desktop
whose fingerprint has no calibration gets none (identity) and asks calibrate.py to measure when the PC is idle.
A fit that is implausible (scale off by more than 20%, or points that disagree by more than 4 px) is not applied.

Flags: JARVIS_CLICK_WINDOW_CHECK=on (default) | off (off: only the screen-bounds and HUD checks; the old
behaviour for clicks into other windows). Screen bounds are always checked. Calibration has its own flag
(calibrate.py, JARVIS_CALIBRATE).
"""

from __future__ import annotations

import json
import logging
import math
import os
import threading
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

logger = logging.getLogger("jarvis.grounding")

MAX_SCALE_ERROR = 0.20  # a fitted scale further than this from 1.0 is a bad measurement, not a real error
MAX_RESIDUAL = 4.0  # px: the points of a good fit agree to within this
CACHE_SECONDS = 2.0


class OutOfBounds(ValueError):
    """The point can't be clicked; the message says why in words the model can act on."""


# ------------------------------------------------------------------ monitors


@dataclass(frozen=True)
class Monitor:
    index: int  # 1-based, mss order
    left: int
    top: int
    width: int
    height: int
    scale: float = 1.0  # 1.0 = 100%, 1.5 = 150% ...
    primary: bool = False

    @property
    def right(self) -> int:
        return self.left + self.width

    @property
    def bottom(self) -> int:
        return self.top + self.height

    def contains(self, x: float, y: float) -> bool:
        return self.left <= x < self.right and self.top <= y < self.bottom


@dataclass(frozen=True)
class Desktop:
    monitors: tuple[Monitor, ...]

    def contains(self, x: float, y: float) -> bool:
        return any(m.contains(x, y) for m in self.monitors)

    def monitor_at(self, x: float, y: float) -> Monitor | None:
        return next((m for m in self.monitors if m.contains(x, y)), None)

    @property
    def bounds(self) -> tuple[int, int, int, int]:
        if not self.monitors:
            return (0, 0, 0, 0)
        return (
            min(m.left for m in self.monitors),
            min(m.top for m in self.monitors),
            max(m.right for m in self.monitors),
            max(m.bottom for m in self.monitors),
        )

    def fingerprint(self) -> str:
        parts = sorted(f"{m.left},{m.top},{m.width}x{m.height}@{round(m.scale * 100)}" for m in self.monitors)
        return ";".join(parts)

    def describe(self) -> str:
        return ", ".join(
            f"monitor {m.index}: {m.width}x{m.height} at ({m.left},{m.top}) {round(m.scale * 100)}%" for m in self.monitors
        )


_cache: dict[str, Any] = {"at": 0.0, "desktop": None}
_lock = threading.Lock()


def _windows_monitors() -> list[Monitor]:
    import ctypes
    from ctypes import wintypes

    user32 = ctypes.windll.user32
    out: list[tuple] = []

    class MONITORINFO(ctypes.Structure):
        _fields_ = [("cbSize", wintypes.DWORD), ("rcMonitor", wintypes.RECT), ("rcWork", wintypes.RECT), ("dwFlags", wintypes.DWORD)]

    def cb(hmon, _hdc, _rect, _data):
        info = MONITORINFO()
        info.cbSize = ctypes.sizeof(MONITORINFO)
        user32.GetMonitorInfoW(hmon, ctypes.byref(info))
        dx, dy = ctypes.c_uint(96), ctypes.c_uint(96)
        try:
            ctypes.windll.shcore.GetDpiForMonitor(hmon, 0, ctypes.byref(dx), ctypes.byref(dy))  # MDT_EFFECTIVE_DPI
        except Exception:
            pass
        r = info.rcMonitor
        out.append((r.left, r.top, r.right - r.left, r.bottom - r.top, dx.value / 96.0, bool(info.dwFlags & 1)))
        return True

    proc = ctypes.WINFUNCTYPE(ctypes.c_int, wintypes.HMONITOR, wintypes.HDC, ctypes.POINTER(wintypes.RECT), wintypes.LPARAM)
    user32.EnumDisplayMonitors(None, None, proc(cb), 0)
    return [Monitor(0, *o) for o in out]


def _mss_monitors() -> list[Monitor]:
    import mss

    with mss.mss() as sct:
        return [
            Monitor(i, m["left"], m["top"], m["width"], m["height"], 1.0, m["left"] == 0 and m["top"] == 0)
            for i, m in enumerate(sct.monitors[1:], 1)
        ]


def desktop(refresh: bool = False) -> Desktop:
    """The monitors as they are now (cached for 2 s; a resolution or scale change shows up within that)."""
    with _lock:
        now = time.time()
        if _cache.get("fixed") is not None:
            return _cache["fixed"]
        if not refresh and _cache["desktop"] is not None and now - _cache["at"] < CACHE_SECONDS:
            return _cache["desktop"]
        mons: list[Monitor] = []
        try:
            import sys

            if sys.platform == "win32":
                raw = _windows_monitors()
                # Number them like mss does (capture.grab(monitor=n)), matched by position.
                order = {(m.left, m.top): m.index for m in _mss_monitors()}
                mons = [
                    Monitor(order.get((m.left, m.top), i), m.left, m.top, m.width, m.height, m.scale, m.primary)
                    for i, m in enumerate(raw, 1)
                ]
            else:
                mons = _mss_monitors()
        except Exception as e:
            logger.warning("couldn't list the monitors (%s): clicks are checked against the window only", e)
        d = Desktop(tuple(sorted(mons, key=lambda m: m.index)))
        _cache.update(at=now, desktop=d)
        return d


def set_desktop(d: Desktop | None) -> None:
    """Tests and the calibration: use this desktop instead of asking the OS (None = ask again)."""
    with _lock:
        _cache.update(at=0.0, desktop=None, fixed=d)


# ------------------------------------------------------------------ transforms


def model_to_shot(x: float, y: float, size: tuple[int, int]) -> tuple[float, float, str]:
    """The model's point in screenshot pixels, plus a note when it was read as a 0-1000 grid.

    Some models (Gemini) answer on a 0-1000 grid whatever the image size: y=960 on a 1280x720 screenshot means
    near the bottom. A point outside the image that fits that grid is read as one (both axes: a model uses one
    convention per answer). Any other point outside the image is refused, never clamped."""
    w, h = int(size[0]), int(size[1])
    if w <= 0 or h <= 0:
        raise OutOfBounds("There is no screenshot to click on yet. Take a screenshot first.")
    x, y = float(x), float(y)
    if not (math.isfinite(x) and math.isfinite(y)):
        raise OutOfBounds("The point isn't a number.")
    if 0 <= x < w and 0 <= y < h:
        return x, y, ""
    if 0 <= x <= 1000 and 0 <= y <= 1000:
        # Grid 1000 is the far edge, i.e. the last pixel (not a clamp: every grid value has exactly one pixel).
        px, py = min(w - 1, x * w / 1000), min(h - 1, y * h / 1000)
        return px, py, f" ({x:g},{y:g}) is outside the {w}x{h} screenshot, so I read it as a 0-1000 grid: ({px:.0f},{py:.0f})."
    raise OutOfBounds(
        f"({x:g},{y:g}) is outside the {w}x{h} screenshot (x 0-{w - 1}, y 0-{h - 1}). Use pixels of the latest "
        "screenshot, or click_element."
    )


def shot_to_physical(x: float, y: float, scaled_size, original_size, offset) -> tuple[int, int]:
    """Screenshot pixel -> desktop pixel. The centre of screenshot pixel (x, y) maps to the centre of the block of
    real pixels it stands for, so a click never drifts toward the top-left at 150% or 200%."""
    sx, sy = scaled_size
    ox, oy = original_size
    fx, fy = ox / sx, oy / sy
    return int(offset[0] + math.floor((x + 0.5) * fx)), int(offset[1] + math.floor((y + 0.5) * fy))


def physical_to_shot(x: float, y: float, scaled_size, original_size, offset) -> tuple[int, int]:
    sx, sy = scaled_size
    ox, oy = original_size
    # The centre of the real pixel, so shot -> physical -> shot gives the same screenshot pixel back.
    return int(math.floor((x - offset[0] + 0.5) * sx / ox)), int(math.floor((y - offset[1] + 0.5) * sy / oy))


def logical_to_physical(x: float, y: float, monitor: Monitor) -> tuple[int, int]:
    """A DPI-unaware program's point (96-DPI pixels inside `monitor`) -> desktop pixels."""
    return (
        int(round(monitor.left + (x - monitor.left) * monitor.scale)),
        int(round(monitor.top + (y - monitor.top) * monitor.scale)),
    )


def physical_to_logical(x: float, y: float, monitor: Monitor) -> tuple[int, int]:
    return (
        int(round(monitor.left + (x - monitor.left) / monitor.scale)),
        int(round(monitor.top + (y - monitor.top) / monitor.scale)),
    )


def window_to_physical(rel, rect) -> tuple[int, int]:
    """Fractions of a window (recorded skill steps; 0..1 is inside, a menu outside the window can be below 0 or
    above 1) -> desktop pixels. Whether the result is on a screen is checked when it is clicked (physical_send)."""
    fx, fy = float(rel[0]), float(rel[1])
    if not (math.isfinite(fx) and math.isfinite(fy)):
        raise OutOfBounds("The recorded position isn't a number.")
    left, top, right, bottom = rect
    if right <= left or bottom <= top:
        raise OutOfBounds("The window has no size (minimized?).")
    return int(left + fx * (right - left)), int(top + fy * (bottom - top))


def physical_to_window(x: float, y: float, rect) -> list[float] | None:
    """Desktop pixels -> fractions of the window. Not clamped: a point outside the window stays outside."""
    if not rect:
        return None
    left, top, right, bottom = rect
    w, h = right - left, bottom - top
    if w <= 0 or h <= 0:
        return None
    return [round((x - left) / w, 4), round((y - top) / h, 4)]


def monitor_fraction_to_physical(fx: float, fy: float, monitor: Monitor) -> tuple[int, int]:
    """The phone's tap: fractions 0..1 of one monitor -> desktop pixels (no clamping: outside 0..1 is refused)."""
    fx, fy = float(fx), float(fy)
    if not (0.0 <= fx <= 1.0 and 0.0 <= fy <= 1.0):
        raise OutOfBounds(f"({fx:g},{fy:g}) is outside the screen.")
    return int(monitor.left + fx * (monitor.width - 1)), int(monitor.top + fy * (monitor.height - 1))


def inside(x: float, y: float, rect) -> bool:
    left, top, right, bottom = rect
    return left <= x < right and top <= y < bottom


# ------------------------------------------------------------------ calibration storage


@dataclass
class Axis:
    a: float = 1.0
    b: float = 0.0

    def forward(self, v: float) -> float:
        return self.a * v + self.b

    def inverse(self, v: float) -> float:
        return (v - self.b) / self.a


@dataclass
class Calibration:
    fingerprint: str
    capture_x: Axis = field(default_factory=Axis)
    capture_y: Axis = field(default_factory=Axis)
    input_x: Axis = field(default_factory=Axis)
    input_y: Axis = field(default_factory=Axis)
    capture_error: float = 0.0  # px, worst point before correction
    input_error: float = 0.0
    residual: float = 0.0  # px, worst point after correction
    points: int = 0
    at: float = 0.0
    ok: bool = True
    note: str = ""

    def to_dict(self) -> dict:
        return asdict(self)

    @staticmethod
    def from_dict(d: dict) -> Calibration:
        def axis(v) -> Axis:
            return Axis(float(v.get("a", 1.0)), float(v.get("b", 0.0))) if isinstance(v, dict) else Axis()

        c = Calibration(
            fingerprint=str(d["fingerprint"]),
            capture_x=axis(d.get("capture_x")),
            capture_y=axis(d.get("capture_y")),
            input_x=axis(d.get("input_x")),
            input_y=axis(d.get("input_y")),
            capture_error=float(d.get("capture_error", 0.0)),
            input_error=float(d.get("input_error", 0.0)),
            residual=float(d.get("residual", 0.0)),
            points=int(d.get("points", 0)),
            at=float(d.get("at", 0.0)),
            ok=bool(d.get("ok", True)),
            note=str(d.get("note", ""))[:300],
        )
        for ax in (c.capture_x, c.capture_y, c.input_x, c.input_y):
            if not (math.isfinite(ax.a) and math.isfinite(ax.b) and abs(ax.a - 1.0) <= MAX_SCALE_ERROR and abs(ax.b) < 10000):
                c.ok, c.note = False, "stored values are implausible; not used"
        return c

    def capture(self, x: float, y: float) -> tuple[int, int]:
        if not self.ok:
            return int(x), int(y)
        return int(round(self.capture_x.forward(x))), int(round(self.capture_y.forward(y)))

    def to_send(self, x: float, y: float) -> tuple[int, int]:
        """Where to send the cursor so it LANDS on (x, y)."""
        if not self.ok:
            return int(x), int(y)
        return int(round(self.input_x.inverse(x))), int(round(self.input_y.inverse(y)))


def fit_axis(pairs: list[tuple[float, float]]) -> tuple[Axis, float]:
    """Least squares: observed = a * expected + b. Returns the axis and the worst residual (px)."""
    n = len(pairs)
    if n == 0:
        return Axis(), 0.0
    if n == 1 or len({p[0] for p in pairs}) == 1:
        b = sum(o - e for e, o in pairs) / n
        ax = Axis(1.0, b)
    else:
        mx = sum(e for e, _ in pairs) / n
        my = sum(o for _, o in pairs) / n
        sxx = sum((e - mx) ** 2 for e, _ in pairs)
        sxy = sum((e - mx) * (o - my) for e, o in pairs)
        a = sxy / sxx if sxx else 1.0
        ax = Axis(a, my - a * mx)
    worst = max(abs(ax.forward(e) - o) for e, o in pairs)
    return ax, worst


def fit(
    fingerprint: str,
    capture_pairs: list[tuple[tuple[float, float], tuple[float, float]]],
    input_pairs: list[tuple[tuple[float, float], tuple[float, float]]],
) -> Calibration:
    """Build a calibration from measured points.

    capture_pairs: (mapped, true) = where the screenshot mapping put a marker, and where it really is.
    input_pairs:   (sent, landed) = where the cursor was sent, and where the click arrived."""
    cx, rcx = fit_axis([(m[0], t[0]) for m, t in capture_pairs])
    cy, rcy = fit_axis([(m[1], t[1]) for m, t in capture_pairs])
    ix, rix = fit_axis([(s[0], land[0]) for s, land in input_pairs])
    iy, riy = fit_axis([(s[1], land[1]) for s, land in input_pairs])
    cap_err = max([math.dist(m, t) for m, t in capture_pairs] or [0.0])
    in_err = max([math.dist(s, land) for s, land in input_pairs] or [0.0])
    residual = max(rcx, rcy, rix, riy)
    problems = []
    for name, ax in (("capture x", cx), ("capture y", cy), ("input x", ix), ("input y", iy)):
        if not (abs(ax.a - 1.0) <= MAX_SCALE_ERROR) or not math.isfinite(ax.b):
            problems.append(f"{name} scale {ax.a:.3f}")
    if residual > MAX_RESIDUAL:
        problems.append(f"points disagree by {residual:.1f} px")
    if len(capture_pairs) < 3 or len(input_pairs) < 3:
        problems.append("fewer than 3 points measured")
    return Calibration(
        fingerprint, cx, cy, ix, iy, round(cap_err, 2), round(in_err, 2), round(residual, 2),
        min(len(capture_pairs), len(input_pairs)), time.time(), not problems,
        "; ".join(problems) or "good",
    )


def _store_path() -> Path:
    from . import config

    return Path(config.DATA_DIR) / "calibration.json"


_store_lock = threading.Lock()


_loaded: dict[str, Any] = {"key": None, "items": {}}


def load_all() -> dict[str, Calibration]:
    """Every stored calibration (re-read only when the file changes: this runs on every click)."""
    path = _store_path()
    try:
        st = path.stat()
        key = (str(path), st.st_mtime_ns, st.st_size)
    except OSError:
        return {}
    if _loaded["key"] == key:
        return dict(_loaded["items"])
    items = _read(path)
    _loaded.update(key=key, items=items)
    return dict(items)


def _read(path: Path) -> dict[str, Calibration]:
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        items = raw.get("items", []) if isinstance(raw, dict) else []
        out = {}
        for d in items:
            try:
                c = Calibration.from_dict(d)
                out[c.fingerprint] = c
            except (KeyError, TypeError, ValueError):
                continue
        return out
    except FileNotFoundError:
        return {}
    except Exception as e:  # a damaged file means "not calibrated", never a crash
        logger.warning("calibration file unreadable (%s); clicks use the plain mapping", e)
        return {}


def save(cal: Calibration) -> None:
    with _store_lock:
        items = load_all()
        items[cal.fingerprint] = cal
        keep = sorted(items.values(), key=lambda c: -c.at)[:12]  # a few desktops (docked, undocked, projector)
        path = _store_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps({"version": 1, "items": [c.to_dict() for c in keep]}, indent=1), encoding="utf-8")
        os.replace(tmp, path)


def current(d: Desktop | None = None) -> Calibration | None:
    """The calibration for this desktop, or None (not measured, or JARVIS_CALIBRATE=off: the plain maths)."""
    from . import calibrate

    if calibrate.mode() == "off":
        return None
    d = d or desktop()
    fp = d.fingerprint()
    if not fp:
        return None
    return load_all().get(fp)


# ------------------------------------------------------------------ resolving one click


@dataclass(frozen=True)
class Target:
    """The window a screen action is meant for, as it was when the screenshot was taken."""

    hwnd: int
    pid: int
    title: str
    rect: tuple[int, int, int, int]
    app: str = ""


@dataclass
class Resolved:
    model: tuple[float, float]
    shot: tuple[float, float]
    physical: tuple[int, int]  # where the click should land
    send: tuple[int, int]  # where the cursor is sent (after input correction)
    monitor: int
    window: str
    note: str = ""
    calibrated: bool = False


def target_from(info) -> Target | None:
    if info is None or getattr(info, "minimized", False):
        return None
    return Target(int(info.hwnd), int(info.pid), str(info.title), tuple(int(v) for v in info.rect), str(info.name))


def window_check_on() -> bool:
    from . import config

    return (config._get("JARVIS_CLICK_WINDOW_CHECK", "on") or "on").strip().lower() not in ("off", "0", "false", "no")


def _window_now(t: Target):
    from . import winapi

    try:
        return winapi.window_info(t.hwnd)
    except Exception:
        return None


def _window_at(x: int, y: int):
    from . import winapi

    try:
        return winapi.window_at(x, y)
    except Exception:
        return None


def _is_zuvo(info) -> bool:
    from . import winapi

    try:
        return bool(info) and winapi.is_jarvis(info)
    except Exception:
        return False


# ------------------------------------------------------------------ the HUD steps aside
#
# The HUD floats on top, bottom right, and is hidden from screenshots (content protection), so the model sees the
# app under it and picks a point there. On the PC that was LinkedIn's Send button: every click on it was refused as
# "on Zuvo's own window" and Zuvo started clicking around. Now the HUD moves to another corner of the screen first
# (or minimizes, when it is too big to fit anywhere else), and goes back when the task ends. JARVIS_HUD_DODGE=off.

HUD_MOVED: dict = {}  # hwnd -> (left, top) it had before it stepped aside


def dodge_on() -> bool:
    return os.environ.get("JARVIS_HUD_DODGE", "on").lower() != "off"


def aside_spot(rect: tuple, point: tuple, area: tuple, margin: int = 16) -> tuple[int, int] | None:
    """Where to put a window of `rect`'s size inside `area` so it no longer covers `point`: the corner farthest
    from the point. None when no corner works (the window is too big)."""
    left, top, right, bottom = (int(v) for v in rect)
    w, h = right - left, bottom - top
    al, at, ar, ab = (int(v) for v in area)
    px, py = point
    spots = [(al + margin, at + margin), (ar - w - margin, at + margin), (al + margin, ab - h - margin),
             (ar - w - margin, ab - h - margin)]
    good = [(sx, sy) for sx, sy in spots
            if sx >= al and sy >= at and sx + w <= ar and sy + h <= ab and not (sx <= px < sx + w and sy <= py < sy + h)]
    if not good:
        return None
    return max(good, key=lambda s: (s[0] + w / 2 - px) ** 2 + (s[1] + h / 2 - py) ** 2)


def step_aside(info, x: float, y: float) -> bool:
    """Move the HUD window off the point (or minimize it). True when it moved."""
    from . import winapi

    try:
        area = winapi.work_area_at(int(x), int(y)) or tuple(desktop().bounds)
        spot = aside_spot(info.rect, (x, y), area)
        hwnd = int(info.hwnd)
        HUD_MOVED.setdefault(hwnd, (int(info.rect[0]), int(info.rect[1])))
        ok = winapi.move_window(hwnd, *spot) if spot else winapi.minimize_quietly(hwnd)
        if ok:
            logger.info("HUD stepped aside from (%d,%d) to %s", int(x), int(y), spot or "minimized")
            time.sleep(0.15)  # let the window manager move it before looking again
        return bool(ok)
    except Exception:
        logger.debug("HUD step-aside failed", exc_info=True)
        return False


def hud_home() -> None:
    """After the task: put the HUD back where it was."""
    from . import winapi

    for hwnd, (left, top) in list(HUD_MOVED.items()):
        try:
            winapi.unminimize_quietly(hwnd)
            winapi.move_window(hwnd, left, top)
        except Exception:
            pass
        HUD_MOVED.pop(hwnd, None)


def check_point(x: float, y: float, target: Target | None = None, d: Desktop | None = None) -> str:
    """Is a desktop point clickable for this task? '' = yes, else the reason (for actuator and resolve)."""
    d = d or desktop()
    if d.monitors and not d.contains(x, y):
        left, top, right, bottom = d.bounds
        return (
            f"({int(x)},{int(y)}) is off every screen (the desktop spans x {left}..{right - 1}, y {top}..{bottom - 1}: "
            f"{d.describe()})."
        )
    under = _window_at(int(x), int(y))
    if under is not None and _is_zuvo(under) and dodge_on() and step_aside(under, x, y):
        under = _window_at(int(x), int(y))  # the HUD moved away from the point: see what is really there
    if under is not None and _is_zuvo(under):
        return f"({int(x)},{int(y)}) is on Zuvo's own window, not the app. Move the HUD or take a new screenshot."
    if target is None or not window_check_on():
        return ""
    if under is not None and (int(under.hwnd) == target.hwnd or int(getattr(under, "pid", -1)) == target.pid):
        return ""  # the window itself, or a menu, dropdown or dialog of the same app
    if under is None and inside(x, y, target.rect):
        return ""  # the OS couldn't say what is there; the point is inside the window
    what = f"'{under.title}'" if under is not None and under.title else "another window or the desktop"
    if inside(x, y, target.rect):
        return f"({int(x)},{int(y)}) is inside '{target.title}', but {what} is on top of it there. Take a new screenshot."
    return (
        f"({int(x)},{int(y)}) is outside the window you are working in ('{target.title}' spans "
        f"{target.rect[0]},{target.rect[1]} to {target.rect[2]},{target.rect[3]}); it would land on {what}."
    )


def resolve(x: float, y: float, frame, target: Target | None = None, kind: str = "click") -> Resolved:
    """Model point -> where to send the cursor, or OutOfBounds with the reason. Logs both outcomes."""
    shot = None
    try:
        sx, sy, note = model_to_shot(x, y, frame.scaled_size)
        shot = (sx, sy)
        px, py = shot_to_physical(sx, sy, frame.scaled_size, frame.original_size, frame.offset)
        d = desktop()
        cal = current(d)
        if cal is None:
            _ask_calibration(d)
        elif cal.ok:
            px, py = cal.capture(px, py)
        if target is not None:
            now = _window_now(target)
            if now is None or getattr(now, "minimized", False) or tuple(now.rect) == (0, 0, 0, 0):
                raise OutOfBounds(f"The window '{target.title}' is gone or minimized since the screenshot. Take a new screenshot.")
            r0, r1 = target.rect, tuple(int(v) for v in now.rect)
            if r0 != r1:
                same_size = (r0[2] - r0[0], r0[3] - r0[1]) == (r1[2] - r1[0], r1[3] - r1[1])
                if not same_size:
                    raise OutOfBounds(
                        f"'{target.title}' changed size since the screenshot, so its contents moved. Take a new screenshot."
                    )
                if inside(px, py, r0):
                    px, py = px + r1[0] - r0[0], py + r1[1] - r0[1]
                    note += f" The window moved by ({r1[0] - r0[0]},{r1[1] - r0[1]}) since the screenshot; I followed it."
                target = Target(target.hwnd, target.pid, target.title, r1, target.app)
        why = check_point(px, py, target, d)
        if why:
            raise OutOfBounds(why)
        send = cal.to_send(px, py) if cal is not None and cal.ok else (px, py)
        mon = d.monitor_at(px, py)
        res = Resolved(
            (float(x), float(y)), (round(sx, 1), round(sy, 1)), (px, py), send, mon.index if mon else 0,
            target.title if target else "", note, bool(cal and cal.ok),
        )
        log(kind, res)
        return res
    except OutOfBounds as e:
        log_refused(kind, (x, y), shot, str(e))
        raise


def log(kind: str, r: Resolved) -> None:
    from . import tracing

    data = {
        "kind": kind, "model": list(r.model), "shot": list(r.shot), "physical": list(r.physical),
        "send": list(r.send), "monitor": r.monitor, "window": r.window[:80], "calibrated": r.calibrated,
    }
    logger.info("click %s", json.dumps(data), extra={"trace_id": tracing.current_trace_id() or ""})
    sp = tracing.current()
    if sp is not None:
        sp.set(click_model=f"{r.model[0]:g},{r.model[1]:g}", click_px=f"{r.physical[0]},{r.physical[1]}",
               click_sent=f"{r.send[0]},{r.send[1]}", click_monitor=r.monitor, click_calibrated=r.calibrated)


def log_refused(kind: str, model, shot, reason: str) -> None:
    from . import tracing

    data = {"kind": kind, "model": list(model) if model else None, "shot": list(shot) if shot else None, "refused": reason[:300]}
    logger.warning("click refused %s", json.dumps(data, default=str), extra={"trace_id": tracing.current_trace_id() or ""})
    sp = tracing.current()
    if sp is not None:
        sp.set(click_refused=reason[:200])


def physical_send(x: float, y: float, kind: str = "move") -> tuple[int, int]:
    """For callers that already have desktop pixels (UI Automation centres, replayed steps, the phone): check the
    screen bounds and Zuvo's own window, apply the input correction, log. Raises OutOfBounds."""
    d = desktop()
    why = check_point(x, y, None, d)
    if why:
        log_refused(kind, None, None, why)
        raise OutOfBounds(why)
    cal = current(d)
    send = cal.to_send(x, y) if cal is not None and cal.ok else (int(x), int(y))
    mon = d.monitor_at(x, y)
    log(kind, Resolved((float(x), float(y)), (float(x), float(y)), (int(x), int(y)), send, mon.index if mon else 0, "",
                       "", bool(cal and cal.ok)))
    return send


def _ask_calibration(d: Desktop) -> None:
    try:
        from . import calibrate

        calibrate.request(d.fingerprint())
    except Exception:
        logger.debug("couldn't ask for a calibration", exc_info=True)


def status() -> dict:
    d = desktop()
    cal = current(d)
    return {
        "desktop": d.describe(),
        "fingerprint": d.fingerprint(),
        "calibrated": bool(cal),
        "usable": bool(cal and cal.ok),
        "at": cal.at if cal else 0,
        "capture_error": cal.capture_error if cal else None,
        "input_error": cal.input_error if cal else None,
        "residual": cal.residual if cal else None,
        "note": cal.note if cal else "not measured on this screen setup yet",
        "window_check": window_check_on(),
    }
