"""
Thin ctypes wrappers over the Win32 calls Zuvo needs for activity tracking,
workspaces and text actions. No pywin32 dependency; every function degrades
to a harmless default on non-Windows so tests run anywhere.
"""

from __future__ import annotations

import ctypes
import time
from dataclasses import dataclass

from .platform_utils import IS_WINDOWS

if IS_WINDOWS:
    from ctypes import wintypes

    user32 = ctypes.windll.user32
    kernel32 = ctypes.windll.kernel32
    dwmapi = ctypes.windll.dwmapi


@dataclass
class WindowInfo:
    hwnd: int
    title: str
    pid: int
    exe: str  # full path ("" if access denied)
    name: str  # process name, e.g. Code.exe
    rect: tuple[int, int, int, int]
    maximized: bool
    minimized: bool


def _title(hwnd: int) -> str:
    n = user32.GetWindowTextLengthW(hwnd)
    buf = ctypes.create_unicode_buffer(n + 1)
    user32.GetWindowTextW(hwnd, buf, n + 1)
    return buf.value


def _pid(hwnd: int) -> int:
    pid = wintypes.DWORD()
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    return int(pid.value)


def _proc(pid: int) -> tuple[str, str]:
    try:
        import psutil

        p = psutil.Process(pid)
        name = p.name()
        try:
            exe = p.exe()
        except Exception:
            exe = ""
        return exe, name
    except Exception:
        return "", ""


def _cloaked(hwnd: int) -> bool:
    val = ctypes.c_int(0)
    try:
        dwmapi.DwmGetWindowAttribute(hwnd, 14, ctypes.byref(val), ctypes.sizeof(val))  # DWMWA_CLOAKED
    except Exception:
        return False
    return val.value != 0


def window_info(hwnd: int) -> WindowInfo:
    rect = wintypes.RECT()
    user32.GetWindowRect(hwnd, ctypes.byref(rect))
    pid = _pid(hwnd)
    exe, name = _proc(pid)
    return WindowInfo(
        hwnd,
        _title(hwnd),
        pid,
        exe,
        name,
        (rect.left, rect.top, rect.right, rect.bottom),
        bool(user32.IsZoomed(hwnd)),
        bool(user32.IsIconic(hwnd)),
    )


def foreground() -> WindowInfo | None:
    if not IS_WINDOWS:
        return None
    hwnd = user32.GetForegroundWindow()
    return window_info(hwnd) if hwnd else None


_SKIP_PROCS = {
    "textinputhost.exe",
    "searchhost.exe",
    "startmenuexperiencehost.exe",
    "shellexperiencehost.exe",
    "lockapp.exe",
    "applicationframehost.exe",
}


def top_windows() -> list[WindowInfo]:
    """Visible, real application windows (no tool windows, cloaked UWP shells, or Zuvo itself)."""
    if not IS_WINDOWS:
        return []
    out: list[WindowInfo] = []
    proto = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

    def cb(hwnd, _lparam):
        if not user32.IsWindowVisible(hwnd) or user32.GetWindow(hwnd, 4):  # GW_OWNER: skip owned popups
            return True
        if user32.GetWindowTextLengthW(hwnd) == 0 or _cloaked(hwnd):
            return True
        ex_style = user32.GetWindowLongW(hwnd, -20)
        if ex_style & 0x80:  # WS_EX_TOOLWINDOW
            return True
        info = window_info(hwnd)
        low = info.name.lower()
        if low in _SKIP_PROCS or info.title == "Program Manager":
            return True
        if is_jarvis(info):
            return True
        out.append(info)
        return True

    user32.EnumWindows(proto(cb), 0)
    return out


def is_jarvis(info: WindowInfo | None) -> bool:
    """Is this one of Zuvo's own windows (the HUD, its settings or pop-ups)?"""
    if info is None:
        return False
    name, exe, title = info.name.lower(), info.exe.lower().replace("/", "\\"), info.title.strip().lower()
    if name in ("jarvis.exe", "zuvo.exe"):
        return True
    if name == "electron.exe" and ("screen-agent" in exe or "jarvis" in exe or "zuvo" in exe):
        return True
    return ("jarvis" in exe or "zuvo" in exe) and title.startswith(("jarvis", "zuvo"))


def work_window() -> WindowInfo | None:
    """The window the person wants Zuvo to work on: the one in front, unless that is Zuvo itself
    (they just typed into the HUD), in which case the app right behind it (the browser, usually)."""
    if not IS_WINDOWS:
        return None
    fg = foreground()
    if fg and not is_jarvis(fg):
        return fg
    for win in top_windows():  # EnumWindows walks top to bottom, so the first one is right behind the HUD
        if not win.minimized:
            return win
    return fg


def bring_work_window_forward() -> WindowInfo | None:
    """When the HUD has focus, put the app behind it in front so clicks, typing and reading land there."""
    if not IS_WINDOWS:
        return None
    fg = foreground()
    if fg and not is_jarvis(fg):
        return fg
    win = work_window()
    if win and not is_jarvis(win):
        try:
            focus(win.hwnd)
        except Exception:
            pass
    return win


_BROWSERS = ("chrome.exe",)


def bring_browser_forward() -> WindowInfo | None:
    """The browser window to read a web page from: the one in front if it is Chrome, otherwise the topmost
    Chrome window (restored and focused). None when Chrome isn't open. Used by tools that read a page as
    text, so another app in front (a chat app, an editor) is never mistaken for the page."""
    if not IS_WINDOWS:
        return None
    fg = foreground()
    if fg and fg.name.lower() in _BROWSERS:
        return fg
    for win in top_windows():
        if win.name.lower() in _BROWSERS:
            try:
                focus(win.hwnd)
                time.sleep(0.3)
                return window_info(win.hwnd)
            except Exception:
                return win
    return None


def idle_seconds() -> float:
    if not IS_WINDOWS:
        return 0.0

    class LASTINPUTINFO(ctypes.Structure):
        _fields_ = [("cbSize", wintypes.UINT), ("dwTime", wintypes.DWORD)]

    lii = LASTINPUTINFO()
    lii.cbSize = ctypes.sizeof(lii)
    if not user32.GetLastInputInfo(ctypes.byref(lii)):
        return 0.0
    return max(0.0, (kernel32.GetTickCount() - lii.dwTime) / 1000.0)


def focus(hwnd: int) -> bool:
    """Bring a window to the front despite Windows' focus-stealing rules."""
    if not IS_WINDOWS:
        return False
    if user32.IsIconic(hwnd):
        user32.ShowWindow(hwnd, 9)  # SW_RESTORE
    # Pressing and releasing Alt marks this process as having had input, which unlocks SetForegroundWindow.
    user32.keybd_event(0x12, 0, 0, 0)
    user32.keybd_event(0x12, 0, 2, 0)
    ok = bool(user32.SetForegroundWindow(hwnd))
    time.sleep(0.12)
    return ok


def place(hwnd: int, rect: tuple[int, int, int, int], maximized: bool) -> None:
    if not IS_WINDOWS:
        return
    user32.ShowWindow(hwnd, 9)  # restore first so the move applies
    left, top, right, bottom = rect
    user32.MoveWindow(hwnd, left, top, right - left, bottom - top, True)
    if maximized:
        user32.ShowWindow(hwnd, 3)  # SW_MAXIMIZE


def class_name(hwnd: int) -> str:
    if not IS_WINDOWS or not hwnd:
        return ""
    buf = ctypes.create_unicode_buffer(256)
    user32.GetClassNameW(hwnd, buf, 256)
    return buf.value


def window_at(x: int, y: int) -> WindowInfo | None:
    """The top-level window under a screen point (what a click there lands in)."""
    if not IS_WINDOWS:
        return None
    hwnd = user32.WindowFromPoint(wintypes.POINT(int(x), int(y)))
    if not hwnd:
        return None
    root = user32.GetAncestor(hwnd, 2)  # GA_ROOT
    return window_info(root or hwnd)


def work_area_at(x: int, y: int) -> tuple[int, int, int, int] | None:
    """The work area (screen minus the taskbar) of the monitor under a point."""
    if not IS_WINDOWS:
        return None
    try:
        class MONITORINFO(ctypes.Structure):
            _fields_ = [("cbSize", wintypes.DWORD), ("rcMonitor", wintypes.RECT), ("rcWork", wintypes.RECT),
                        ("dwFlags", wintypes.DWORD)]

        user32.MonitorFromPoint.restype = wintypes.HMONITOR
        mon = user32.MonitorFromPoint(wintypes.POINT(int(x), int(y)), 2)  # MONITOR_DEFAULTTONEAREST
        info = MONITORINFO()
        info.cbSize = ctypes.sizeof(MONITORINFO)
        if not user32.GetMonitorInfoW(mon, ctypes.byref(info)):
            return None
        r = info.rcWork
        return (r.left, r.top, r.right, r.bottom)
    except Exception:
        return None


def move_window(hwnd: int, left: int, top: int) -> bool:
    """Move a window without resizing, activating it or changing its z-order (the HUD stepping aside)."""
    if not IS_WINDOWS or not hwnd:
        return False
    return bool(user32.SetWindowPos(hwnd, 0, int(left), int(top), 0, 0, 0x0001 | 0x0004 | 0x0010))


def minimize_quietly(hwnd: int) -> bool:
    if not IS_WINDOWS or not hwnd:
        return False
    return bool(user32.ShowWindow(hwnd, 7))  # SW_SHOWMINNOACTIVE


def unminimize_quietly(hwnd: int) -> None:
    if IS_WINDOWS and hwnd and user32.IsIconic(hwnd):
        user32.ShowWindow(hwnd, 4)  # SW_SHOWNOACTIVATE
