"""What this computer is and what Zuvo can really do on it (Windows, macOS, Linux, with or without a screen).

Zuvo was built on Windows. Most of it is plain Python and runs anywhere: files, documents, Excel/Word/PDF, memory,
the web through its own Chrome, connections (Gmail, GitHub...), the agent loop. Some of it needs Windows itself
(UI Automation, Outlook, PowerShell help, volume), and the mouse/keyboard/screen tools need a desktop session.

This module:
- probes the machine once (OS, version, desktop session, admin rights, CPU/RAM/GPU, Chrome, shell, helpers),
- says per tool whether it can work here, and why not (`unavailable`),
- hides the tools that can't work, so the model never plans with them (agent._current_specs),
- refuses a call to one anyway with a plain reason instead of a crash (agent._execute),
- puts one line in the prompt: "This computer: Linux 6.8 (no screen). Off here: ... Works: ...".

Nothing here guesses that a platform works: `PLATFORM.md` lists what was actually run on which system.
JARVIS_PLATFORM_GATE=off shows every tool regardless (for testing).
"""

from __future__ import annotations

import os
import platform
import shutil
import sys
from dataclasses import asdict, dataclass, field
from functools import lru_cache

WINDOWS = sys.platform == "win32"
MAC = sys.platform == "darwin"
LINUX = sys.platform.startswith("linux")

# Tools that call Windows-only APIs (UI Automation, Win32, COM/Outlook, PowerShell-only help, Core Audio).
# Found by reading every tool's code (tests/test_platforms.py keeps this list honest).
WINDOWS_ONLY = frozenset({
    "outlook_email", "outlook_inbox", "intake", "run_sales_job", "read_app", "scan_app_form", "enter_batch",
    "fill_form", "read_window_text", "attach_file", "open_chat_with", "people_on_page", "read_feed",
    "powershell_help", "set_volume", "set_brightness", "save_workspace", "restore_workspace", "ai_agents_overview",
    "ai_agent_detail", "ai_agent_control",
})
# Need a desktop session (a screen to look at, a mouse and keyboard to drive). On Windows and macOS there always
# is one when the app runs; on Linux only with X11 or Wayland.
_SCREEN_TOOLS_EXTRA = frozenset({"screenshot", "save_screenshot", "click", "click_text", "click_element", "type_text",
                                 "press_keys", "scroll", "drag", "zoom", "focus_window", "window_action", "list_windows",
                                 "media_control", "chrome_tab", "run_skill", "run_playbook", "wait"})


@dataclass
class Machine:
    os: str
    version: str
    arch: str
    session: str  # windows | aqua | x11 | wayland | none
    admin: bool
    cpus: int
    ram_gb: float
    gpu: str
    python: str
    shell: str
    chrome: str
    helpers: dict = field(default_factory=dict)

    @property
    def has_screen(self) -> bool:
        return self.session != "none"

    def label(self) -> str:
        name = {"windows": "Windows", "macos": "macOS", "linux": "Linux"}.get(self.os, self.os)
        scr = {"windows": "", "aqua": "", "x11": ", X11 desktop", "wayland": ", Wayland desktop",
               "none": ", no screen"}[self.session]
        return (f"Linux ({self.version}){scr}" if self.os == "linux" else f"{name} {self.version}{scr}")


def _session() -> str:
    if WINDOWS:
        return "windows"
    if MAC:
        return "aqua"
    if os.environ.get("WAYLAND_DISPLAY"):
        return "wayland"
    if os.environ.get("DISPLAY"):
        return "x11"
    return "none"


def _admin() -> bool:
    try:
        if WINDOWS:
            import ctypes

            return bool(ctypes.windll.shell32.IsUserAnAdmin())
        return os.geteuid() == 0
    except Exception:
        return False


def _ram_gb() -> float:
    try:
        import psutil

        return round(psutil.virtual_memory().total / 2**30, 1)
    except Exception:
        return 0.0


def _gpu() -> str:
    if shutil.which("nvidia-smi"):
        return "nvidia"
    if MAC and platform.machine() == "arm64":
        return "apple"
    return ""


def _chrome() -> str:
    try:
        from . import chrome

        return chrome.chrome_exe() or ""
    except Exception:
        return ""


def _version() -> str:
    if MAC:
        return platform.mac_ver()[0] or platform.release()
    if WINDOWS:
        return platform.release()
    try:
        info = platform.freedesktop_os_release()
        return f"{info.get('NAME', 'Linux')} {info.get('VERSION_ID', '')}".strip() + f" (kernel {platform.release()})"
    except Exception:
        return platform.release()


@lru_cache(maxsize=1)
def machine() -> Machine:
    shell = "powershell" if WINDOWS else ("bash" if shutil.which("bash") else "sh")
    helpers = {h: bool(shutil.which(h)) for h in ("git", "ffmpeg", "7z", "tesseract", "node", "ollama", "pwsh")}
    return Machine(
        os="windows" if WINDOWS else "macos" if MAC else "linux" if LINUX else sys.platform,
        version=_version(), arch=platform.machine(), session=_session(), admin=_admin(), cpus=os.cpu_count() or 1,
        ram_gb=_ram_gb(), gpu=_gpu(), python=platform.python_version(), shell=shell, chrome=_chrome(), helpers=helpers,
    )


def gate_on() -> bool:
    return os.environ.get("JARVIS_PLATFORM_GATE", "on").strip().lower() not in ("off", "0", "false", "no")


def unavailable(tool) -> str:
    """Why this tool can't work on this computer, or '' when it can."""
    if not gate_on() or getattr(tool, "source", "builtin") != "builtin":
        return ""
    m = machine()
    name = getattr(tool, "name", "")
    if name in WINDOWS_ONLY and m.os != "windows":
        return f"{name} needs Windows (it uses Windows-only parts); this computer runs {m.label()}."
    if (getattr(tool, "ui_thread", False) or name in _SCREEN_TOOLS_EXTRA) and not m.has_screen:
        return f"{name} needs a screen, mouse and keyboard; this computer has no desktop session ({m.label()})."
    return ""


def usable(tools: dict) -> dict:
    """The tools that can work here (all of them on a normal Windows PC)."""
    if not gate_on():
        return tools
    return {n: t for n, t in tools.items() if not unavailable(t)}


def prompt_line(tools: dict | None = None) -> str:
    """One line for the system prompt. Empty on a normal Windows desktop (nothing to adapt)."""
    m = machine()
    if m.os == "windows" and m.has_screen:
        return ""
    off = []
    if m.os != "windows":
        off.append("Windows-only tools (UI Automation, Outlook, volume)")
    if not m.has_screen:
        off.append("screen, mouse and keyboard")
    shell = f"run_powershell runs {m.shell} here: write {m.shell} commands, not PowerShell" if m.os != "windows" else ""
    parts = [f"THIS COMPUTER: {m.label()}."]
    if off:
        parts.append("Off here: " + "; ".join(off) + ".")
    parts.append("Works: files, documents, Excel/Word/PDF, memory, the web" + (" in Chrome" if m.chrome else "")
                 + ", connections" + (f", the terminal ({shell})" if shell else "") + ".")
    parts.append("If a task needs something that is off here, say so plainly and offer the nearest way that works.")
    return " ".join(parts)


def report() -> dict:
    """For Settings and diagnostics: the machine, and how many tools work here."""
    from .tools import REGISTRY

    m = machine()
    off = {n: unavailable(t) for n, t in REGISTRY.items() if unavailable(t)}
    return {"machine": asdict(m) | {"label": m.label(), "has_screen": m.has_screen},
            "tools": len(REGISTRY), "usable": len(REGISTRY) - len(off), "off": sorted(off)}
