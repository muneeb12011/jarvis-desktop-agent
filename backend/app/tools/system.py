"""
System tools: launching and closing apps, windows, media, volume, power,
PowerShell, clipboard, and machine status. These are the "direct" routes -
far faster and more reliable than finding and clicking things on screen.
"""

from __future__ import annotations

import datetime as dt
import difflib
import json
import os
import platform
import re
import shutil
import subprocess
import time
import sys
from pathlib import Path

from ..autonomy import HardConfirm
from ..platform_utils import IS_WINDOWS, powershell, run, startfile
from . import ToolResult, tool

# ------------------------------------------------------------------ time / status


@tool("get_datetime", "Current local date, time, weekday and timezone.", category="system")
def get_datetime() -> str:
    now = dt.datetime.now().astimezone()
    return now.strftime("%A, %d %B %Y, %I:%M %p (%Z, UTC%z)")


@tool("system_status", "CPU, memory, disk, battery, uptime and the heaviest running processes.", category="system")
def system_status() -> str:
    try:
        import psutil
    except ImportError:
        return "psutil is not installed (pip install psutil)."
    vm = psutil.virtual_memory()
    disk = psutil.disk_usage(os.path.abspath(os.sep))
    lines = [
        f"OS: {platform.system()} {platform.release()} ({platform.machine()})",
        f"CPU: {psutil.cpu_percent(interval=0.5):.0f}% across {psutil.cpu_count()} threads",
        f"Memory: {vm.percent:.0f}% used ({vm.used / 2**30:.1f} of {vm.total / 2**30:.1f} GB)",
        f"Disk {os.path.abspath(os.sep)}: {disk.percent:.0f}% used, {disk.free / 2**30:.0f} GB free",
    ]
    battery = psutil.sensors_battery() if hasattr(psutil, "sensors_battery") else None
    if battery:
        state = "charging" if battery.power_plugged else "on battery"
        lines.append(f"Battery: {battery.percent:.0f}% ({state})")
    uptime = time.time() - psutil.boot_time()
    lines.append(f"Uptime: {int(uptime // 3600)}h {int(uptime % 3600 // 60)}m")
    procs = []
    for p in psutil.process_iter(["name", "memory_info"]):
        try:
            procs.append((p.info["memory_info"].rss, p.info["name"]))
        except Exception:
            continue
    procs.sort(reverse=True)
    lines.append("Top memory: " + ", ".join(f"{n} ({r / 2**20:.0f} MB)" for r, n in procs[:5]))
    return "\n".join(lines)


# ------------------------------------------------------------------ apps

_ALIASES = {
    "notepad": "notepad.exe",
    "calculator": "calc.exe",
    "calc": "calc.exe",
    "paint": "mspaint.exe",
    "cmd": "cmd.exe",
    "command prompt": "cmd.exe",
    "powershell": "powershell.exe",
    "terminal": "wt.exe",
    "windows terminal": "wt.exe",
    "file explorer": "explorer.exe",
    "explorer": "explorer.exe",
    "files": "explorer.exe",
    "task manager": "taskmgr.exe",
    "settings": "ms-settings:",
    "control panel": "control.exe",
    "chrome": "chrome",
    "google chrome": "chrome",
    "edge": "msedge",
    "microsoft edge": "msedge",
    "firefox": "firefox",
    "vs code": "code",
    "vscode": "code",
    "visual studio code": "code",
    "code": "code",
    "word": "winword",
    "excel": "excel",
    "powerpoint": "powerpnt",
    "outlook": "outlook",
    "spotify": "spotify:",
    "whatsapp": "whatsapp:",
    "camera": "microsoft.windows.camera:",
    "microsoft store": "ms-windows-store:",
    "store": "ms-windows-store:",
    "clock": "ms-clock:",
    "alarms": "ms-clock:",
    "snipping tool": "ms-screenclip:",
    "calendar": "outlookcal:",
    "mail": "outlookmail:",
    "photos": "ms-photos:",
    "bluetooth": "ms-settings:bluetooth",
    "wifi": "ms-settings:network-wifi",
    "display settings": "ms-settings:display",
    "sound settings": "ms-settings:sound",
}

_start_apps_cache: list[dict] | None = None

# What the model tends to pass (the .exe name) -> what the Start menu calls it.
_EXE_NAMES = {"winword": "word", "excel": "excel", "powerpnt": "powerpoint", "msaccess": "access", "onenote": "onenote",
              "outlook": "outlook", "ms word": "word", "microsoft word": "word", "microsoft excel": "excel",
              "ms excel": "excel", "microsoft powerpoint": "powerpoint", "word sheet": "word", "excel sheet": "excel"}
_OFFICE_WEB = {"word": "https://word.new", "excel": "https://excel.new", "powerpoint": "https://powerpoint.new"}
_OFFICE_EXE = {"word": "WINWORD.EXE", "excel": "EXCEL.EXE", "powerpoint": "POWERPNT.EXE", "outlook": "OUTLOOK.EXE"}


def _onedrive_desktops() -> list[Path]:
    out = []
    for var in ("OneDrive", "OneDriveConsumer", "OneDriveCommercial"):
        if os.environ.get(var):
            out.append(Path(os.environ[var]) / "Desktop")
    out += list(Path.home().glob("OneDrive*/Desktop"))
    return out


def _app_path(exe: str) -> str | None:
    """The registry's App Paths entry (how Run / Start-Process find winword.exe), then Office's own folders."""
    try:
        import winreg

        for hive in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
            try:
                with winreg.OpenKey(hive, rf"Software\Microsoft\Windows\CurrentVersion\App Paths\{exe}") as k:
                    path = (winreg.QueryValue(k, None) or "").strip('"')
                    if path and Path(path).exists():
                        return path
            except OSError:
                continue
    except Exception:
        pass
    for base in (os.environ.get("ProgramFiles"), os.environ.get("ProgramFiles(x86)")):
        if not base:
            continue
        for sub in ("Microsoft Office/root/Office16", "Microsoft Office/Office16", "Microsoft Office/root/Office15"):
            p = Path(base) / sub / exe
            if p.exists():
                return str(p)
    return None


def _start_menu_shortcuts() -> dict[str, Path]:
    """Start-menu and desktop shortcuts by name, cached for 10 minutes (the scan took a second or more each call)."""
    from ..worldstate import cached

    return cached("start_menu_shortcuts", 600, _scan_shortcuts)


def app_known(name: str) -> bool:
    """Is this an app we can launch (an alias, an Office app, a Start-menu shortcut or a Store app)? Fast path only."""
    key = _EXE_NAMES.get(name.lower().strip(), name.lower().strip())
    if not IS_WINDOWS:
        return key in _ALIASES and key not in _OFFICE_EXE
    if key in _OFFICE_EXE:  # an alias isn't proof Office is installed
        if _app_path(_OFFICE_EXE[key]):
            return True
    elif key in _ALIASES:
        return True
    if _best_match(key, list(_start_menu_shortcuts())) or shutil.which(key):
        return True
    from ..worldstate import cached

    apps = cached("start_apps_names", 600, lambda: [a.get("Name", "").lower() for a in _start_apps() if a.get("Name")])
    return bool(_best_match(key, apps))


def _scan_shortcuts() -> dict[str, Path]:
    roots = [
        Path(os.environ.get("ProgramData", r"C:\ProgramData")) / "Microsoft/Windows/Start Menu/Programs",
        Path(os.environ.get("APPDATA", "")) / "Microsoft/Windows/Start Menu/Programs",
        Path.home() / "Desktop",
        *_onedrive_desktops(),  # "Not a folder: C:\\Users\\USER\\Desktop" on the PC: the desktop lives in OneDrive
        Path(os.environ.get("PUBLIC", r"C:\Users\Public")) / "Desktop",
    ]
    found: dict[str, Path] = {}
    for root in roots:
        if not root.exists():
            continue
        for p in root.rglob("*"):
            if p.suffix.lower() in (".lnk", ".url", ".appref-ms"):
                stem = p.stem.lower()
                if "uninstall" not in stem:
                    found.setdefault(stem, p)
    return found


def _start_apps() -> list[dict]:
    """Packaged (Store/UWP) apps, which have no .lnk file."""
    global _start_apps_cache
    if _start_apps_cache is None:
        try:
            out = powershell("Get-StartApps | Select-Object Name, AppID | ConvertTo-Json -Compress", timeout=20)
            data = json.loads(out.stdout or "[]")
            _start_apps_cache = data if isinstance(data, list) else [data]
        except Exception:
            _start_apps_cache = []
    return _start_apps_cache


def _best_match(query: str, names: list[str]) -> str | None:
    q = query.lower().strip()
    if q in names:
        return q
    starts = [n for n in names if n.startswith(q)]
    if starts:
        return min(starts, key=len)
    contains = [n for n in names if q in n]
    if contains:
        return min(contains, key=len)
    close = difflib.get_close_matches(q, names, n=1, cutoff=0.72)
    return close[0] if close else None


@tool(
    "open_app",
    "Launch an application by name (e.g. 'notepad', 'chrome', 'spotify', 'vs code', 'settings', "
    "'whatsapp'). Searches aliases, Start Menu shortcuts and installed Store apps. ALWAYS prefer this "
    "over clicking through the Start menu.",
    {"name": {"type": "string", "description": "App name as the user said it"}},
    ["name"],
    category="apps",
    mutates=True,
)
def open_app(name: str) -> str:
    if not IS_WINDOWS:
        return "open_app currently supports Windows only."
    key = name.lower().strip().removesuffix(".exe")
    key = _EXE_NAMES.get(key, key)
    if key in _OFFICE_EXE:
        exe = _app_path(_OFFICE_EXE[key])
        if exe:
            subprocess.Popen([exe])
            return f"Launched {key.title()}."
    target = _ALIASES.get(key)
    if target:
        try:
            if ":" in target:  # URI scheme (ms-settings:, spotify:, ...)
                startfile(target)
            elif shutil.which(target):
                subprocess.Popen([shutil.which(target) or target], creationflags=0)
            else:
                startfile(target)  # ShellExecute resolves "App Paths" (chrome, winword...)
            return f"Launched {name}."
        except OSError:
            pass  # fall through to the searches below

    shortcuts = _start_menu_shortcuts()
    match = _best_match(key, list(shortcuts))
    if match:
        startfile(str(shortcuts[match]))
        return f"Launched '{shortcuts[match].stem}' from the Start Menu."

    apps = _start_apps()
    by_name = {a.get("Name", "").lower(): a for a in apps if a.get("Name")}
    match = _best_match(key, list(by_name))
    if match:
        app_id = by_name[match]["AppID"]
        subprocess.Popen(["explorer.exe", f"shell:AppsFolder\\{app_id}"])
        return f"Launched '{by_name[match]['Name']}'."

    exe = shutil.which(key) or shutil.which(key + ".exe")
    if exe:
        subprocess.Popen([exe])
        return f"Launched {exe}."
    if key in _OFFICE_WEB:
        return ToolResult(
            f"{key.title()} isn't installed on this PC (not in the Start menu, App Paths or the Office folder). For a "
            f"new {key.title()} file, open_url('{_OFFICE_WEB[key]}') opens it online in the user's Chrome.", ok=False)
    return (
        f"Couldn't find an app called '{name}'. It may not be installed. You can try the Start menu "
        f"via the screen tools (press_keys ['win'], type_text the name, press Enter)."
    )


def _windows():
    import pygetwindow as gw  # Windows-only dependency, imported lazily

    return [w for w in gw.getAllWindows() if w.title and w.title.strip() and w.width > 50]


def _find_window(title: str):
    t = title.lower()
    wins = _windows()
    exact = [w for w in wins if w.title.lower() == t]
    partial = [w for w in wins if t in w.title.lower()]
    return (exact or partial or [None])[0]


@tool("list_windows", "List open windows (title, size, which one is focused).", category="windows")
def list_windows() -> str:
    if not IS_WINDOWS:
        return "Window listing supports Windows only."
    import pygetwindow as gw

    active = gw.getActiveWindow()
    lines = []
    for w in _windows():
        flag = " [FOCUSED]" if active and w._hWnd == active._hWnd else ""
        state = " (minimized)" if w.isMinimized else ""
        lines.append(f"- {w.title}{state}{flag}")
    return "\n".join(lines) or "No windows open."


@tool(
    "focus_window",
    "Bring a window to the front by (partial) title.",
    {"title": {"type": "string"}},
    ["title"],
    category="windows",
    ui_thread=True,
)
def focus_window(title: str) -> str:
    if not IS_WINDOWS:
        return "Supports Windows only."
    win = _find_window(title)
    if not win:
        return f"No window matching '{title}'. Use list_windows to see what's open."
    if win.isMinimized:
        win.restore()
    try:
        win.activate()
    except Exception:
        # Windows blocks focus-stealing unless the process just got input; an
        # Alt tap satisfies that rule.
        import pyautogui

        pyautogui.press("alt")
        try:
            win.activate()
        except Exception:
            pass
    time.sleep(0.3)
    return f"Focused '{win.title}'."


# Closing these can throw away unsaved work, so they ask even when "work without asking" is on.
_DOCUMENT_APPS = re.compile(
    r"(word|winword|excel|powerpoint|powerpnt|onenote|notepad|code|cursor|windsurf|devenv|idea|pycharm|webstorm|"
    r"photoshop|illustrator|premiere|aftereffects|resolve|blender|obs|figma|obsidian|typora|sublime|vim|nvim|emacs)",
    re.IGNORECASE,
)
_UNSAVED_TITLE = re.compile(r"(^\*|\s\*\s|\u25cf|\bunsaved\b|\buntitled\b)", re.IGNORECASE)


def _close_reason(label: str, text: str) -> str:
    risky = bool(_DOCUMENT_APPS.search(label) or _UNSAVED_TITLE.search(label))
    return HardConfirm(text) if risky else text


def _confirm_close(args: dict) -> str | None:
    if args.get("action") == "close":
        title = str(args.get("title", ""))
        return _close_reason(title, f"Close '{title}'? Unsaved work in it could be lost.")
    return None


@tool(
    "window_action",
    "Minimize, maximize, restore or close a window by (partial) title.",
    {"title": {"type": "string"}, "action": {"type": "string", "enum": ["minimize", "maximize", "restore", "close"]}},
    ["title", "action"],
    category="windows",
    ui_thread=True,
    confirm=_confirm_close,
    mutates=True,
)
def window_action(title: str, action: str) -> str:
    if not IS_WINDOWS:
        return "Supports Windows only."
    win = _find_window(title)
    if not win:
        return f"No window matching '{title}'."
    getattr(win, action)()
    return f"{action.capitalize()}d '{win.title}'."


@tool(
    "close_app",
    "Close an application gracefully (like clicking X) by window title or process name.",
    {"name": {"type": "string"}},
    ["name"],
    category="apps",
    confirm=lambda a: _close_reason(str(a.get("name", "")), f"Close {a.get('name')}? Unsaved work could be lost."),
    mutates=True,
)
def close_app(name: str) -> str:
    if not IS_WINDOWS:
        return "Supports Windows only."
    closed = []
    for w in _windows():
        if name.lower() in w.title.lower():
            try:
                w.close()
                closed.append(w.title)
            except Exception:
                pass
    if closed:
        return "Closed: " + "; ".join(closed)
    exe = name if name.lower().endswith(".exe") else name.replace(" ", "") + ".exe"
    out = run(["taskkill", "/IM", exe], timeout=10)
    return (out.stdout or out.stderr).strip() or f"Asked {exe} to close."


# ------------------------------------------------------------------ media / volume / display

_MEDIA_KEYS = {
    "play_pause": "playpause",
    "next": "nexttrack",
    "previous": "prevtrack",
    "stop": "stop",
    "volume_up": "volumeup",
    "volume_down": "volumedown",
    "mute": "volumemute",
}


@tool(
    "media_control",
    "Media keys: play/pause, next/previous track, volume up/down, mute.",
    {
        "action": {"type": "string", "enum": list(_MEDIA_KEYS)},
        "steps": {"type": "integer", "description": "Repeat count for volume up/down (each ~2%)"},
    },
    ["action"],
    category="media",
    ui_thread=True,
)
def media_control(action: str, steps: int = 1) -> str:
    import pyautogui

    key = _MEDIA_KEYS[action]
    n = max(1, min(int(steps or 1), 50)) if action.startswith("volume_") else 1
    pyautogui.press(key, presses=n, interval=0.02)
    return f"Pressed {action} x{n}."


@tool(
    "set_volume",
    "Set the master volume to a percentage (0-100).",
    {"percent": {"type": "integer"}},
    ["percent"],
    category="media",
    ui_thread=True,
)
def set_volume(percent: int) -> str:
    percent = max(0, min(100, int(percent)))
    try:  # precise path if pycaw is installed
        from ctypes import POINTER, cast

        from comtypes import CLSCTX_ALL  # type: ignore
        from pycaw.pycaw import AudioUtilities, IAudioEndpointVolume  # type: ignore

        speakers = AudioUtilities.GetSpeakers()
        iface = speakers.Activate(IAudioEndpointVolume._iid_, CLSCTX_ALL, None)
        vol = cast(iface, POINTER(IAudioEndpointVolume))
        vol.SetMasterVolumeLevelScalar(percent / 100, None)
        return f"Volume set to {percent}%."
    except Exception:
        import pyautogui

        pyautogui.press("volumedown", presses=50, interval=0.01)
        pyautogui.press("volumeup", presses=round(percent / 2), interval=0.01)
        return f"Volume set to about {percent}%."


@tool(
    "set_brightness",
    "Set screen brightness (laptop displays) to a percentage.",
    {"percent": {"type": "integer"}},
    ["percent"],
    category="display",
)
def set_brightness(percent: int) -> str:
    percent = max(0, min(100, int(percent)))
    out = powershell(
        f"(Get-WmiObject -Namespace root/WMI -Class WmiMonitorBrightnessMethods).WmiSetBrightness(1,{percent})"
    )
    if out.returncode != 0:
        return "This display doesn't support software brightness control (external monitors usually don't)."
    return f"Brightness set to {percent}%."


def _confirm_power(args: dict) -> str | None:
    action = args.get("action")
    if action in ("shutdown", "restart", "sleep", "sign_out"):
        return HardConfirm(f"{action.replace('_', ' ').capitalize()} the computer?")
    return None


@tool(
    "power",
    "Lock, sleep, restart, shut down or sign out. Shutdown/restart wait 30s so they can be "
    "cancelled with action 'cancel'.",
    {"action": {"type": "string", "enum": ["lock", "sleep", "restart", "shutdown", "sign_out", "cancel"]}},
    ["action"],
    category="system",
    confirm=_confirm_power,
    mutates=True,
)
def power(action: str) -> str:
    if not IS_WINDOWS:
        return "Supports Windows only."
    cmds = {
        "lock": ["rundll32.exe", "user32.dll,LockWorkStation"],
        "sleep": ["rundll32.exe", "powrprof.dll,SetSuspendState", "0,1,0"],
        "restart": ["shutdown", "/r", "/t", "30"],
        "shutdown": ["shutdown", "/s", "/t", "30"],
        "sign_out": ["shutdown", "/l"],
        "cancel": ["shutdown", "/a"],
    }
    subprocess.Popen(cmds[action])
    return {"restart": "Restarting in 30 seconds.", "shutdown": "Shutting down in 30 seconds."}.get(
        action, f"Done: {action}."
    )


# ------------------------------------------------------------------ shell

_READ_ONLY = re.compile(
    r"^\s*(get-|test-|measure-|select-|where-|sort-|format-|out-string|resolve-|find-|search-|"
    r"dir\b|ls\b|echo\b|write-output|whoami|hostname|ipconfig|systeminfo|tasklist|ping|nslookup|"
    r"\$psversiontable|\[environment\]|python --version|node --version|git status|git log|git diff|git branch\s*$|git remote -v)",
    re.IGNORECASE,
)
_DANGER_HINTS = re.compile(
    r"(remove-|del\b|rm\b|rmdir|format\b|stop-|kill|set-|new-|>|reg\b|"
    r"invoke-webrequest|iwr\b|curl\b|start-process|-force|install|uninstall)",
    re.IGNORECASE,
)


# Commands that still ask when "work without asking" is on: they delete in bulk, reformat, change the system
# or its security, run code fetched from the internet, or are hard to take back.
_HARD_SHELL = re.compile(
    r"(remove-item\b[^|;]*-recurse|\b(?:rm|rd|rmdir)\b[^|;]*(?:-r\b|-rf\b|-recurse|/s\b)|\bdel\b[^|;]*/[sfq]\b|\berase\b"
    r"|\bformat\b|format-volume|diskpart|clear-disk|initialize-disk|remove-partition|\bcipher\b[^|;]*/w"
    r"|clear-recyclebin|stop-computer|restart-computer|\bshutdown\b|bcdedit"
    r"|\breg(?:\.exe)?\s+(?:delete|add|import|load)|(?:set|new|remove)-itemproperty\b[^|;]*hk(?:lm|cu|ey_)"
    r"|\bsc(?:\.exe)?\s+(?:delete|config|create|stop)|new-service|set-service|set-executionpolicy|\bnetsh\b|\bschtasks\b"
    r"|disable-\w+|uninstall|msiexec[^|;]*/x|\bnet\s+(?:user|localgroup)|takeown|icacls|-verb\s+runas"
    r"|\biex\b|invoke-expression|downloadstring|\b(?:iwr|invoke-webrequest|curl|wget)\b[^|;]*\|\s*(?:iex|invoke-expression|powershell|cmd)"
    r"|\bcmdkey\b|get-credential|\.ssh\b|id_rsa"
    # git that talks to the remote or throws work away: the git_* tools ask the same way
    r"|\bgit\s+(?:push|pull|reset\s+--hard|clean\b[^|;]*-\w*f|checkout\s+--?\s|restore\b|rebase|branch\s+-D|stash\s+(?:drop|clear)|filter-branch|filter-repo)"
    r"|--force(?:-with-lease)?\b)",
    re.IGNORECASE,
)


# macOS and Linux: the same tool runs the command in bash (or sh), with POSIX rules of the same strictness.
_POSIX_READ_ONLY = re.compile(
    r"^\s*(ls|pwd|echo|cat|head|tail|wc|which|type|whoami|hostname|uname|date|df|du|free|uptime|ps|id|file|stat|"
    r"grep|rg|tree|sw_vers|lsb_release|nproc|lscpu|ip\s+(?:a|addr)\b|ifconfig|ping\s+-c|"
    r"find\b(?![^|;&]*-(?:delete|exec|ok|fprint))|python3?\s+--version|node\s+--version|"
    r"git\s+(?:status|log|diff|show|branch\s*$|remote\s+-v))(\s|$)",
    re.IGNORECASE,
)
_POSIX_DANGER = re.compile(
    r"(\brm\b|\brmdir\b|\bmv\b|\bcp\b|>|\btee\b|\bsudo\b|\bsu\b|\bchmod\b|\bchown\b|\bkill|\bdd\b|\bmkfs|"
    r"\bcurl\b|\bwget\b|install|\bapt|\bbrew\b|\bpip3?\b|\bnpm\b|\bsed\b[^|;&]*\s-i|\btruncate\b|\bln\b|"
    r"\btouch\b|\bmkdir\b|\bcrontab\b|\bsystemctl\b|\blaunchctl\b|\$\(|`|\beval\b|\bexec\b|\bsource\b|^\s*\.)",
    re.IGNORECASE,
)
_POSIX_HARD = re.compile(
    r"(\bsudo\b|\bsu\b\s|\bdoas\b|\brm\b[^|;&]*\s-\w*[rR]|\brm\b[^|;&]*--recursive|\bmkfs|\bdd\b[^|;&]*\bof=|"
    r"\bshutdown\b|\breboot\b|\bhalt\b|\bpoweroff\b|\bchmod\s+-R|\bchown\s+-R|"
    r"\b(?:curl|wget)\b[^;&]*\|\s*(?:ba|z|da)?sh\b|>\s*/dev/(?:sd|nvme|disk|hd)|\bcrontab\s+-r|"
    r"\bsystemctl\s+(?:disable|stop|mask)|\blaunchctl\s+(?:unload|remove|bootout)|\.ssh\b|id_rsa|keychain|"
    r"\bsecurity\s+(?:delete|find)-|\buserdel\b|\bpasswd\b|\biptables\b|\bufw\b|"
    r"\bgit\s+(?:push|pull|reset\s+--hard|clean\b[^|;&]*-\w*f|rebase|branch\s+-D|filter-branch|filter-repo)|"
    r"--force(?:-with-lease)?\b|:\(\)\s*\{)",
    re.IGNORECASE,
)


def _posix() -> bool:
    """bash/sh rules and execution (macOS, Linux), or PowerShell (Windows). JARVIS_SHELL_DIALECT overrides."""
    d = os.environ.get("JARVIS_SHELL_DIALECT", "").strip().lower()
    if d in ("powershell", "posix"):
        return d == "posix"
    return not IS_WINDOWS


def _shell_name() -> str:
    return "bash" if (_posix() and shutil.which("bash")) else ("sh" if _posix() else "PowerShell")


def _confirm_shell(args: dict) -> str | None:
    cmd = str(args.get("command", ""))
    if _posix():
        if re.search(r"\.ssh\b|\bid_(?:rsa|ed25519|ecdsa)\b|keychain|\bsecurity\s+find-|(^|[\s/\"'])\.env\b|"
                     r"\.aws/credentials|\.git-credentials|\.netrc", cmd, re.IGNORECASE):
            return HardConfirm(f"This {_shell_name()} command touches passwords or keys. Run it?\n{cmd}")
        segments = re.split(r"[;|&\n]", cmd)
        if all(_POSIX_READ_ONLY.match(s) for s in segments if s.strip()) and not _POSIX_DANGER.search(cmd):
            return None
        reason = f"Run this {_shell_name()} command?\n{cmd}"
        return HardConfirm(reason) if _POSIX_HARD.search(cmd) else reason
    segments = re.split(r"[;|&]", cmd)
    if all(_READ_ONLY.match(s) for s in segments if s.strip()) and not _DANGER_HINTS.search(cmd):
        return None
    reason = f"Run this PowerShell command?\n{cmd}"
    return HardConfirm(reason) if _HARD_SHELL.search(cmd) else reason


@tool(
    "run_powershell",
    ("Run a PowerShell command and return its output. Use for anything the other tools can't do "
     "(file management, network info, installed programs, git, system settings). Read-only commands run "
     "immediately; anything that changes the system asks the user first.") if IS_WINDOWS else
    (f"Run a shell command in {'bash' if shutil.which('bash') else 'sh'} on this "
     f"{'Mac' if sys.platform == 'darwin' else 'Linux computer'} and return its output (write bash/POSIX "
     "commands, not PowerShell). Use for anything the other tools can't do (files, git, installed programs, "
     "network info). Read-only commands run immediately; anything that changes the system asks the user first."),
    {
        "command": {"type": "string"},
        "timeout_seconds": {"type": "integer"},
        "working_folder": {"type": "string", "description": "Folder to run in, e.g. a project folder for its tests"},
    },
    ["command"],
    category="shell",
    confirm=_confirm_shell,
    mutates=True,
)
def run_powershell(command: str, timeout_seconds: int = 60, working_folder: str = "") -> ToolResult:
    timeout = max(5, min(int(timeout_seconds or 60), 600))
    if _posix():
        return _run_posix(command, timeout, working_folder)
    if working_folder and working_folder.strip():
        from ..platform_utils import resolve_path

        folder = resolve_path(working_folder)
        if not folder.is_dir():
            return ToolResult(f"{folder} isn't a folder.", ok=False)
        command = "Set-Location -LiteralPath '" + str(folder).replace("'", "''") + "'; " + command
    try:
        out = powershell(command, timeout=timeout)
    except subprocess.TimeoutExpired:
        return ToolResult(f"Command timed out after {timeout}s.", ok=False)
    except FileNotFoundError:
        return ToolResult("PowerShell isn't available on this system.", ok=False)
    text = (out.stdout or "").strip()
    err = (out.stderr or "").strip()
    body = text[:6000] or "(no output)"
    if err:
        body += f"\n[stderr]\n{err[:2000]}"
    return ToolResult(f"exit code {out.returncode}\n{body}", ok=out.returncode == 0)


def _run_posix(command: str, timeout: int, working_folder: str = "") -> ToolResult:
    """macOS/Linux: the command in bash (or sh), in the folder asked for, with a time limit. No stdin."""
    shell = shutil.which("bash") or shutil.which("sh") or "/bin/sh"
    cwd = None
    if working_folder and working_folder.strip():
        from ..platform_utils import resolve_path

        cwd = str(resolve_path(working_folder))
    try:
        out = subprocess.run([shell, "-c", command], capture_output=True, text=True, timeout=timeout, cwd=cwd,
                             stdin=subprocess.DEVNULL, encoding="utf-8", errors="replace")
    except subprocess.TimeoutExpired:
        return ToolResult(f"Command timed out after {timeout}s.", ok=False)
    except OSError as e:
        return ToolResult(f"Couldn't start the shell: {e}", ok=False)
    text = (out.stdout or "").strip()
    err = (out.stderr or "").strip()
    body = text[:6000] or "(no output)"
    if err:
        body += f"\n[stderr]\n{err[:2000]}"
    return ToolResult(f"exit code {out.returncode}\n{body}", ok=out.returncode == 0)


# ------------------------------------------------------------------ clipboard


@tool("clipboard_read", "Read the text currently on the clipboard.", category="clipboard")
def clipboard_read() -> str:
    import pyperclip

    text = pyperclip.paste() or ""
    return text[:5000] if text else "(clipboard is empty)"


@tool(
    "clipboard_write",
    "Put text on the clipboard.",
    {"text": {"type": "string"}},
    ["text"],
    category="clipboard",
    mutates=True,
)
def clipboard_write(text: str) -> str:
    import pyperclip

    pyperclip.copy(text)
    return f"Copied {len(text)} characters to the clipboard."
