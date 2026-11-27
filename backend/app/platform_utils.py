"""
OS helpers. Zuvo targets Windows, but every module stays importable on
Linux/macOS so tests and CI run anywhere.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

IS_WINDOWS = sys.platform == "win32"
NO_WINDOW = 0x08000000 if IS_WINDOWS else 0  # CREATE_NO_WINDOW: no console flash


def lower_priority() -> bool:
    """Run Zuvo just below normal priority on Windows, so the app in front of you always gets the CPU first.
    Skipped when JARVIS_PRIORITY=normal. Returns True when it changed anything."""
    if not IS_WINDOWS or os.environ.get("JARVIS_PRIORITY", "below").strip().lower() == "normal":
        return False
    try:
        import psutil

        proc = psutil.Process()
        if proc.nice() == psutil.NORMAL_PRIORITY_CLASS:  # don't touch it if it was already set deliberately
            proc.nice(psutil.BELOW_NORMAL_PRIORITY_CLASS)
            return True
    except Exception:
        pass
    return False


def enable_dpi_awareness() -> None:
    """Without this, on a 125%/150% scaled display, screenshots, UI
    Automation rectangles and mouse coordinates disagree and every click
    lands off-target. Must run before mss/pyautogui touch the screen."""
    if not IS_WINDOWS:
        return
    import ctypes

    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)  # per-monitor aware
    except Exception:
        try:
            ctypes.windll.user32.SetProcessDPIAware()
        except Exception:
            pass


def run(cmd: list[str] | str, timeout: int = 30, shell: bool = False) -> subprocess.CompletedProcess:
    return subprocess.run(
        cmd,
        capture_output=True,
        text=True,
        timeout=timeout,
        shell=shell,
        creationflags=NO_WINDOW,
        encoding="utf-8",
        errors="replace",
    )


def powershell(command: str, timeout: int = 60) -> subprocess.CompletedProcess:
    exe = "powershell" if IS_WINDOWS else "pwsh"
    return run(
        [exe, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-Command", command], timeout=timeout
    )


def startfile(target: str) -> None:
    if IS_WINDOWS:
        os.startfile(target)  # type: ignore[attr-defined]
    elif sys.platform == "darwin":
        subprocess.Popen(["open", target])
    else:
        subprocess.Popen(["xdg-open", target])


_KNOWN_FOLDERS = {
    "desktop": "Desktop",
    "downloads": "Downloads",
    "documents": "Documents",
    "docs": "Documents",
    "pictures": "Pictures",
    "photos": "Pictures",
    "music": "Music",
    "videos": "Videos",
    "home": "",
}


def resolve_path(raw: str) -> Path:
    """Expand ~, %ENV% vars and bare names like 'downloads' or 'desktop/notes.txt'.

    While a rehearsal is running on this thread (sandbox.py), the answer is the path's shadow copy instead.
    """
    from . import sandbox

    p = _resolve_real(raw)
    return sandbox.redirect(p) if sandbox.current() is not None else p


def _resolve_real(raw: str) -> Path:
    text = os.path.expandvars(os.path.expanduser(raw.strip().strip('"')))
    first, _, rest = text.replace("\\", "/").partition("/")
    key = first.lower()
    if key in ("zuvo", "jarvis") and rest and not Path(text).is_absolute():
        from . import save_places  # "jarvis/report.md": the folder chosen in Settings > Save locations

        return save_places.get("files") / rest
    if key in _KNOWN_FOLDERS and not Path(text).is_absolute():
        base = Path.home() / _KNOWN_FOLDERS[key]
        # OneDrive often redirects Desktop/Documents on Windows.
        onedrive = os.environ.get("OneDrive")
        if onedrive and not base.exists() and (Path(onedrive) / _KNOWN_FOLDERS[key]).exists():
            base = Path(onedrive) / _KNOWN_FOLDERS[key]
        return base / rest if rest else base
    p = Path(text)
    return p if p.is_absolute() else Path.home() / p


_awake = {"thread": None, "stop": None}


def keep_awake(on: bool) -> bool:
    """Stop Windows from going to sleep (the screen may still turn off) while phone access is on, so tasks you
    send from the phone still run. JARVIS_KEEP_AWAKE=0 turns it off. Returns True when the state changed."""
    if not IS_WINDOWS or os.environ.get("JARVIS_KEEP_AWAKE", "1").strip().lower() in ("0", "false", "no", "off"):
        return False
    import threading

    if on and _awake["thread"] is None:
        stop = threading.Event()

        def hold() -> None:
            import ctypes

            ES_CONTINUOUS, ES_SYSTEM_REQUIRED = 0x80000000, 0x00000001
            ctypes.windll.kernel32.SetThreadExecutionState(ES_CONTINUOUS | ES_SYSTEM_REQUIRED)
            stop.wait()
            ctypes.windll.kernel32.SetThreadExecutionState(ES_CONTINUOUS)

        t = threading.Thread(target=hold, name="jarvis-keep-awake", daemon=True)
        _awake.update(thread=t, stop=stop)
        t.start()
        return True
    if not on and _awake["thread"] is not None:
        _awake["stop"].set()
        _awake.update(thread=None, stop=None)
        return True
    return False
