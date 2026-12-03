"""
Web work in the user's own Chrome (CHROME-ONLY.md).

When the user says "use Chrome only" / "the Chrome I already have open", every web step goes to their real,
signed-in Chrome window:

  - open_url / play_youtube open a tab there. If the front Chrome window is on a blank "New Tab" the user opened
    for us, we type the address into that tab instead of making another one.
  - The Playwright "browser" tools (a separate automation browser with an empty, signed-out profile) are hidden
    from the model and refused if it calls them anyway.
  - Edge is never launched: open_app("edge"), "Start-Process msedge" and microsoft-edge: links are refused.

The preference itself lives in standing_prefs.py, so it survives restarts.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import time
import sys
import webbrowser
from pathlib import Path

from . import standing_prefs
from .platform_utils import IS_WINDOWS

CHROME_PROC = "chrome.exe"
_NEW_TAB = re.compile(r"^(\(\d+\)\s*)?(new tab|untitled)\s+-\s+google chrome$", re.I)
_EDGE = re.compile(r"\bmsedge(\.exe)?\b|\bmicrosoft[- ]edge\b|microsoft-edge:|\bedge\b", re.I)
_EDGE_CMD = re.compile(r"\bmsedge(\.exe)?\b|microsoft-edge:|\bmicrosoft edge\b", re.I)
_PLAYWRIGHT = re.compile(r"playwright|^browser_|^mcp_browser|^browser__", re.I)

# Tests replace these.
LAUNCH = subprocess.Popen
WINDOWS = None  # callable returning WindowInfo-like objects, topmost first; None = winapi.top_windows


def chrome_exe() -> str | None:
    """chrome.exe from App Paths (what 'Start-Process chrome' uses), then the usual install folders.
    macOS: the Google Chrome app. Linux: google-chrome, then Chromium (Chrome's open-source build). JARVIS_CHROME_PATH
    overrides all of it."""
    override = os.environ.get("JARVIS_CHROME_PATH", "").strip().strip('"')
    if override and Path(override).exists():
        return override
    if sys.platform == "darwin":
        for base in ("/Applications", str(Path.home() / "Applications")):
            p = Path(base) / "Google Chrome.app/Contents/MacOS/Google Chrome"
            if p.exists():
                return str(p)
        return None
    if not IS_WINDOWS:
        import shutil

        for name in ("google-chrome", "google-chrome-stable", "chrome", "chromium", "chromium-browser"):
            found = shutil.which(name)
            if found:
                return found
        return None
    try:
        import winreg

        for hive in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
            try:
                with winreg.OpenKey(hive, r"Software\Microsoft\Windows\CurrentVersion\App Paths\chrome.exe") as k:
                    path = winreg.QueryValue(k, None)
                    if path and Path(path.strip('"')).exists():
                        return path.strip('"')
            except OSError:
                continue
    except Exception:
        pass
    for base in (os.environ.get("ProgramFiles"), os.environ.get("ProgramFiles(x86)"), os.environ.get("LOCALAPPDATA")):
        if base:
            p = Path(base) / "Google/Chrome/Application/chrome.exe"
            if p.exists():
                return str(p)
    return None


def profile_dir() -> str:
    """The Chrome profile folder to use ('' = whichever profile Chrome used last).

    JARVIS_CHROME_PROFILE (or the saved preference) may be the folder ("Profile 1") or the name Chrome shows
    on the profile button ("Sam"); a name is looked up in Chrome's Local State file."""
    want = (os.environ.get("JARVIS_CHROME_PROFILE") or standing_prefs.get("chrome_profile") or "").strip()
    if not want:
        return ""
    if re.fullmatch(r"Default|Profile \d+", want, re.I):
        return want
    try:
        state = Path(os.environ.get("LOCALAPPDATA", "")) / "Google/Chrome/User Data/Local State"
        cache = json.loads(state.read_text(encoding="utf-8")).get("profile", {}).get("info_cache", {})
        for folder, info in cache.items():
            names = {str(info.get(k, "")).lower() for k in ("name", "gaia_name", "gaia_given_name", "user_name")}
            if want.lower() in names or any(want.lower() in n for n in names if n):
                return folder
    except Exception:
        pass
    return ""


def _windows() -> list:
    if WINDOWS is not None:
        return list(WINDOWS())
    if not IS_WINDOWS:
        return []
    from . import winapi

    return winapi.top_windows()


def chrome_windows() -> list:
    """The user's Chrome windows, the one used most recently first."""
    return [w for w in _windows() if (getattr(w, "name", "") or "").lower() == CHROME_PROC]


def _type_into_blank_tab(win, url: str) -> bool:
    from . import actuator, winapi

    if not winapi.focus(win.hwnd):
        return False
    actuator.hotkey(["ctrl", "l"])
    time.sleep(0.15)
    actuator.type_text(url)
    time.sleep(0.05)
    actuator.hotkey(["enter"])
    return True


def open_url(url: str) -> str:
    """Open `url` in the user's own Chrome. Returns what happened, in plain words."""
    exe = chrome_exe()
    wins = chrome_windows()
    if wins and _NEW_TAB.match((wins[0].title or "").strip()):
        try:
            if _type_into_blank_tab(wins[0], url):
                return f"Opened {url} in the new tab of your Chrome."
        except Exception:
            pass  # fall back to asking Chrome itself
    if not exe:
        if not IS_WINDOWS:
            webbrowser.open(url)
            return f"Opened {url}"
        return ("Chrome isn't installed (or I can't find chrome.exe), and you asked me to use only Chrome, so I "
                "didn't open another browser.")
    if wins:
        try:  # Chrome puts the new tab in its most recently active window: make that the one you see
            from . import winapi

            winapi.focus(wins[0].hwnd)
        except Exception:
            pass
    args = [exe]
    prof = profile_dir()
    if prof:
        args.append(f"--profile-directory={prof}")
    LAUNCH(args + [url])
    where = "a new tab of your open Chrome" if wins else "your Chrome"
    return f"Opened {url} in {where}."


def is_playwright_tool(name: str, tool=None) -> bool:
    src = f"{getattr(tool, 'source', '')} {getattr(tool, 'category', '')}".lower()
    return src.strip().endswith(":browser") or "mcp:browser" in src or bool(_PLAYWRIGHT.search(name or ""))


_HINT = ("The user wants ALL web work in their own, already-open, signed-in Chrome. Use open_url (it opens a tab "
         "in that Chrome, or types into the blank New Tab they opened), or focus the Chrome window and use the "
         "address bar with the screen tools. Never the separate automation browser, never Edge.")


def blocked(name: str, tool, args: dict) -> str:
    """Why this call breaks the Chrome-only preference ('' = fine)."""
    if not standing_prefs.chrome_only():
        return ""
    if is_playwright_tool(name, tool):
        return f"Not done: {name} drives a separate browser that isn't signed in. {_HINT}"
    blob = json.dumps(args or {}, ensure_ascii=False)
    if name in ("open_app", "focus_window") and _EDGE.search(blob):
        return f"Not done: you asked me to use only Chrome, so I won't open Edge. {_HINT}"
    if name in ("run_powershell", "run_command", "open_path") and _EDGE_CMD.search(blob) and not re.search(
            r"stop-process|taskkill|kill", blob, re.I):
        return f"Not done: that command would open Edge, and you asked for Chrome only. {_HINT}"
    if name == "run_powershell" and re.search(r"start-process\s+[\\'\"]*(https?:|www\.)", blob, re.I):
        return f"Not done: that would open the default browser (Edge). {_HINT}"
    return ""


def prompt_rule() -> str:
    if not standing_prefs.chrome_only():
        return ""
    return (
        "BROWSER (the user's standing rule): do every web task in the user's own Chrome window that is already "
        "open and signed in. open_url opens the page there (in the blank New Tab if they opened one). To work on "
        "the page, focus_window 'Google Chrome' and use the screen tools (ctrl+l for the address bar). Never use "
        "a separate or automation browser, never open Edge, and never say the user isn't signed in before "
        "looking at their Chrome. A new Word/Excel/PowerPoint/Google doc: open_url word.new, excel.new, "
        "powerpoint.new, docs.new or sheets.new in their Chrome.\n\n"
    )


# ------------------------------------------------------------------ one tab in the window we're working in

def _search_url(query: str) -> str:
    import urllib.parse

    q = query.strip()
    if re.fullmatch(r"(https?://)?[\w-]+(\.[\w-]+)+(/\S*)?", q):
        return q if q.startswith("http") else "https://" + q
    return "https://www.google.com/search?q=" + urllib.parse.quote_plus(q)


def tab(action: str, text: str = "") -> str:
    """new_tab [url or search], search <words> (in the tab in front), go <url>, close. In the Chrome window we were
    working in (worldstate.py), never a separate browser."""
    from . import actuator, winapi, worldstate

    win = worldstate.browser_window()
    if win is None:
        if action == "close":
            return "No Chrome window is open."
        return open_url(_search_url(text) if text else "chrome://newtab")
    if not winapi.focus(win.hwnd):
        return "Couldn't bring your Chrome window to the front."
    worldstate.note("window", win.title, win.hwnd, win.name)
    if action == "close":
        actuator.hotkey(["ctrl", "w"])
        return f"Closed the tab '{re.sub(r' - Google Chrome$', '', win.title)}'."
    blank = bool(_NEW_TAB.match((win.title or "").strip()))
    if action == "new_tab" and not (blank and text):
        actuator.hotkey(["ctrl", "t"])
        time.sleep(0.35)
    elif action in ("search", "go") or (action == "new_tab" and blank):
        pass  # type into the tab in front (the blank one the user opened, or the one we just made)
    else:
        return f"Unknown tab action '{action}'. Use new_tab, search, go or close."
    if not text:
        return "Opened a new tab in your Chrome."
    actuator.hotkey(["ctrl", "l"])
    time.sleep(0.12)
    url = _search_url(text)
    actuator.type_text(url if action == "go" or url.startswith("http") and "google.com/search" not in url else text)
    time.sleep(0.05)
    actuator.hotkey(["enter"])
    what = "Searched for" if "google.com/search" in url else "Opened"
    return f"{what} {text} in {'a new tab of ' if action == 'new_tab' and not blank else ''}your Chrome window."
