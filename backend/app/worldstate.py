"""
Working context: what Zuvo is working in right now, so follow-ups land in the same place (INTELLIGENCE-2.md).

"Open Chrome" -> "use the existing window" -> "open a new tab" -> "search Microsoft 365" is one workflow. Before
this, each message started from nothing: "open a new tab" could go to any window, and "search" went to a separate
browser. Now every step that touches a window records it here, and:

  - the system prompt says which window, tab, folder and file "it", "that window", "the tab" refer to;
  - the fast path (fastpath.py) sends "new tab" / "search X" / "close it" to that exact window;
  - constraints.py can tell whether an app is already open (reuse instead of launching again).

It also caches what's slow to look up and rarely changes (the installed-app list), with a short lifetime.
Nothing here is saved to disk: it's about this session's screen, not about the user.
"""

from __future__ import annotations

import re
import threading
import time
from dataclasses import dataclass, field

from .platform_utils import IS_WINDOWS

_lock = threading.Lock()
STALE_S = 20 * 60  # a window worked in 20 minutes ago is no longer "it"


@dataclass
class Place:
    kind: str  # "window" | "tab" | "folder" | "file" | "url"
    label: str
    hwnd: int = 0
    app: str = ""  # process name, e.g. chrome.exe
    at: float = field(default_factory=time.time)


_state: dict[str, Place] = {}
_cache: dict[str, tuple[float, object]] = {}

# Tests replace this: () -> list of objects with hwnd, title, name.
WINDOWS = None


def _windows() -> list:
    if WINDOWS is not None:
        return list(WINDOWS())
    if not IS_WINDOWS:
        return []
    try:
        from . import winapi

        return winapi.top_windows()
    except Exception:
        return []


def note(kind: str, label: str, hwnd: int = 0, app: str = "") -> None:
    if not label:
        return
    with _lock:
        _state[kind] = Place(kind, label[:200], hwnd, app.lower())


def get(kind: str) -> Place | None:
    with _lock:
        p = _state.get(kind)
    if p and time.time() - p.at > STALE_S:
        return None
    return p


def clear() -> None:
    with _lock:
        _state.clear()


def cached(key: str, ttl: float, make):
    """make() at most once per `ttl` seconds (installed apps, Start-menu shortcuts)."""
    now = time.time()
    hit = _cache.get(key)
    if hit and now - hit[0] < ttl:
        return hit[1]
    value = make()
    _cache[key] = (now, value)
    return value


def window_alive(hwnd: int) -> bool:
    return any(getattr(w, "hwnd", None) == hwnd for w in _windows())


def browser_window():
    """The Chrome window we were last working in if it's still open, else the user's most recent Chrome window."""
    wins = [w for w in _windows() if (getattr(w, "name", "") or "").lower() == "chrome.exe"]
    last = get("window")
    if last and last.app == "chrome.exe":
        for w in wins:
            if w.hwnd == last.hwnd:
                return w
    return wins[0] if wins else None


def app_is_open(name: str) -> bool:
    n = (name or "").lower().strip()
    if not n:
        return False
    from .constraints import APPS

    names = next((v for k, v in APPS.items() if n == k or n in v), (n,))
    for w in _windows():
        proc = (getattr(w, "name", "") or "").lower().removesuffix(".exe")
        title = (getattr(w, "title", "") or "").lower()
        if any(proc == x.replace(" ", "") or x in title for x in names):
            return True
    return False


# ------------------------------------------------------------------ fed by the agent after each step

_URL = re.compile(r"\bOpened (\S+)")


def after_step(name: str, args: dict, ok: bool, text: str) -> None:
    """Record where a successful step happened."""
    if not ok:
        return
    try:
        if name in ("open_path", "list_dir", "make_folder", "organize_folder", "find_files", "search_files"):
            path = str(args.get("path") or args.get("folder") or "")
            if path:
                note("folder" if name != "open_path" or "." not in path.rsplit("\\", 1)[-1] else "file", path)
        if name in ("write_file", "read_file", "edit_file", "open_document", "read_document"):
            if args.get("path"):
                note("file", str(args["path"]))
        if name in ("open_url", "chrome_tab", "play_youtube"):
            m = _URL.search(text or "")
            note("url", m.group(1) if m else str(args.get("url") or args.get("query") or ""))
        if name in ("open_url", "chrome_tab", "focus_window", "open_app", "click", "click_element", "type_text",
                    "press_keys", "window_action"):
            _note_foreground()
    except Exception:
        pass


def _note_foreground() -> None:
    if not IS_WINDOWS:
        return
    from . import winapi

    w = winapi.work_window()
    if w is not None and w.title:
        note("window", w.title, w.hwnd, w.name)
        if (w.name or "").lower() == "chrome.exe":
            note("tab", re.sub(r"\s+-\s+Google Chrome$", "", w.title), w.hwnd, w.name)


def prompt_block() -> str:
    lines = []
    w, tab, url, folder, file = get("window"), get("tab"), get("url"), get("folder"), get("file")
    if w:
        lines.append(f"- Window you're working in: '{w.label}'" + (f" ({w.app})" if w.app else ""))
    if tab and w and tab.hwnd == w.hwnd:
        lines.append(f"- Tab in front there: '{tab.label}'")
    if url:
        lines.append(f"- Last page opened: {url.label}")
    if folder:
        lines.append(f"- Folder in use: {folder.label}")
    if file:
        lines.append(f"- File in use: {file.label}")
    if not lines:
        return ""
    return ("WORKING CONTEXT (what 'it', 'that window', 'the tab', 'there', 'this folder' mean in a follow-up; keep "
            "working there unless the user names something else):\n" + "\n".join(lines) + "\n\n")
