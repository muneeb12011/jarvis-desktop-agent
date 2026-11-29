"""
Capability tokens (Phase 2: prompt-injection defense).

Each request gets one capability when it starts, derived in code from what the *user* asked (never from anything
the model or a web page says). It names what the request may touch:

    tools      None (any) or the exact tool names allowed
    read_only  only tools that look and read; nothing that changes anything
    paths      None (any) or the files/folders reads and writes must stay inside
    domains    None (any) or the web domains it may contact
    network    False: no web access at all
    expires    epoch seconds; a used-up or expired capability allows nothing
    max_actions

"Summarize this PDF" (a read-only intent with an attached or named file) gets read-only access to that file
and nothing else: no web, no other files, no writes. A request with no read-only intent gets the broad default
(everything the existing policy allows), so this layer can only narrow what already happens.

Tokens are signed (HMAC-SHA256) with a secret that lives only in this process's memory, so nothing outside
this module (the model, a tool, a web page, a saved file) can mint or widen one. The token never goes into the
model's context.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import re
import secrets
import threading
import time
import urllib.parse
import uuid
from dataclasses import asdict, dataclass, field
from typing import Any

_SECRET = secrets.token_bytes(32)
_lock = threading.Lock()

BROAD_TTL_S = 12 * 3600  # long jobs and teams run for hours
NARROW_TTL_S = 30 * 60
BROAD_MAX_ACTIONS = 5000
NARROW_MAX_ACTIONS = 200

# Read-only intents (English, Roman Urdu, Urdu). A request is read-only only if it has one of these AND none of
# the action words below.
_READ_INTENT = re.compile(
    r"\b(summari[sz]e|summary|sum\s+up|tl;?dr|explain|translate|translation|read|review|describe|what\s+does|"
    r"what\s+is\s+in|what'?s\s+in|tell\s+me\s+(about|what)|look\s+at|analy[sz]e|proofread|check\s+for\s+(errors|typos)|"
    r"key\s+points|main\s+points|outline\s+of|khulasa|khulaasa|samjhao|samjha\s+do|tarjuma|tarjama|parho|parh\s+ke|"
    r"bata[o]?\s+is\s+mein|kya\s+likha)\b"
    r"|خلاصہ|سمجھاؤ|ترجمہ|پڑھو|پڑھ\s*کر|کیا\s*لکھا",
    re.I,
)
_ACTION = re.compile(
    r"\b(send|email|e-mail|mail|post|reply|share|publish|tweet|message|dm|text\s+(him|her|them)|delete|remove|erase|"
    r"wipe|move|rename|copy|write|save|store|create|make|add|put|open|launch|start|run|execute|install|uninstall|"
    r"download|upload|click|type|fill|submit|press|close|kill|stop|set|change|update|edit|fix|correct|replace|"
    r"organi[sz]e|tidy|clean|sort|archive|commit|push|pull|merge|deploy|remind|remember|note|schedule|book|buy|pay|"
    r"order|transfer|lock|unlock|shut\s*down|restart|enter|paste|export|print|play|turn|enable|disable|apply|"
    r"bhejo|bhej\s+do|likho|likh\s+do|mitao|mita\s+do|hatao|chalao|kholo|khol\s+do|band\s+karo|save\s+karo|"
    r"delete\s+karo|install\s+karo|download\s+karo|yaad\s+rakho|badlo|theek\s+karo)\b"
    r"|بھیجو|لکھو|مٹاؤ|ہٹاؤ|چلاؤ|کھولو|بند\s*کرو|محفوظ|انسٹال|ڈاؤن\s*لوڈ|یاد\s*رکھو|بدلو",
    re.I,
)
_WINPATH = re.compile(r"(?:[A-Za-z]:\\|\\\\)[^\s\"'<>|*?]+(?:\s[^\s\"'<>|*?\\]+\.\w{1,5})?")
_QUOTED_FILE = re.compile(r"[\"'“”‘’]([^\"'“”‘’\n]{1,200}\.[A-Za-z0-9]{1,6})[\"'“”‘’]")
_URL = re.compile(r"https?://[^\s<>\"')]+", re.I)

# Tools a read-only capability may use (they only look or read). Anything else is outside its scope.
READ_TOOLS_FILE = {"read_file", "read_table", "list_dir", "find_files", "search_documents", "code_read", "code_outline", "code_search", "code_symbol"}
READ_TOOLS_WEB = {"read_webpage", "web_read"}
READ_TOOLS_ANY = {"web_search", "news_headlines", "weather"}
ALWAYS_OK = {
    "update_plan", "get_datetime", "about_me", "wait", "enable_tools", "screenshot",
    # stopping things is always allowed (as in policy.STOPPERS)
    "cancel_job", "cancel_team", "pause_job", "cancel_reminder", "stop_meeting", "lock_jarvis",
}
PATH_KEYS = ("path", "source", "destination", "root", "folder", "working_folder", "parent", "target", "save_to")
URL_KEYS = ("url",)
NETWORK_TOOLS = READ_TOOLS_WEB | READ_TOOLS_ANY | {"open_url", "web_open", "web_click", "web_type", "web_show", "download_file", "rehearse_web_form", "find_leads", "enrich_lead", "read_feed", "play_youtube"}


@dataclass(frozen=True)
class Capability:
    cap_id: str
    scope: str  # "broad" | "read_only"
    tools: tuple[str, ...] | None
    read_only: bool
    paths: tuple[str, ...] | None
    domains: tuple[str, ...] | None
    network: bool
    issued: float
    expires: float
    max_actions: int
    why: str = ""
    # Screen scope ("only this Chrome page"): the apps the request may act in, and whether it must stay on the
    # page/tab it started on. None = no screen scope.
    apps: tuple[str, ...] | None = None
    page_only: bool = False
    # Scope lock (Phase 2 of the Zuvo brief, SCOPE-LOCK.md). False under a screen scope: no app launches, no
    # window switches (taskbar, Alt+Tab, focus_window), no address outside `urls` (page hosts it may be on).
    launch: bool = True
    switch: bool = True
    urls: tuple[str, ...] | None = None
    grants: tuple[str, ...] = ()  # what your approval cards added, in order

    def body(self) -> dict:
        return asdict(self)


@dataclass
class Token:
    cap: Capability
    sig: str
    used: int = 0
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False, compare=False)


def _sign(cap: Capability) -> str:
    raw = json.dumps(cap.body(), sort_keys=True, separators=(",", ":"), default=list).encode("utf-8")
    return hmac.new(_SECRET, raw, hashlib.sha256).hexdigest()


def mint(cap: Capability) -> Token:
    return Token(cap, _sign(cap))


def valid(tok: Token | None, now: float | None = None) -> str:
    """'' when the token is genuine and current, else why not."""
    if tok is None or not isinstance(tok, Token):
        return "no capability"
    if not hmac.compare_digest(tok.sig, _sign(tok.cap)):
        return "capability signature does not match"
    now = time.time() if now is None else now
    if now >= tok.cap.expires:
        return "capability expired"
    if now + 5 < tok.cap.issued:
        return "capability issued in the future"
    if tok.used >= tok.cap.max_actions:
        return "capability used up"
    return ""


def lock_on() -> bool:
    """JARVIS_SCOPE_LOCK=on (default) | off: off keeps only the older screen-scope checks (no taskbar, click
    target or page address checks, no approval cards to widen, no stopping the task)."""
    from . import config

    return (config._get("JARVIS_SCOPE_LOCK", "on") or "on").strip().lower() not in ("off", "0", "false", "no")


SCOPE_MAX_ACTIONS = 300  # a screen-scoped task's action budget; your approval card can add more
MORE_ACTIONS = 100


class Mismatch(str):
    """A scope refusal (a str, so older callers keep working) that says what would have to be added to the
    token for the call to be inside it (`grant`, offered on an approval card) and whether the task must stop."""

    grant: dict | None = None
    stop: bool = True

    def __new__(cls, text: str, grant: dict | None = None, stop: bool = True):
        obj = super().__new__(cls, text)
        obj.grant, obj.stop = grant, stop
        return obj


def spend(tok: Token) -> None:
    with tok._lock:
        tok.used += 1


def norm_path(p: str) -> str:
    p = str(p or "").strip().strip("\"'")
    if not p:
        return ""
    p = os.path.expandvars(os.path.expanduser(p))
    p = p.replace("/", "\\")
    if p.startswith("\\\\?\\"):
        p = p[4:]
    drive = re.match(r"^[A-Za-z]:", p)
    head, rest = (p[:2], p[2:]) if drive else ("", p)
    parts: list[str] = []
    for part in rest.split("\\"):
        if part in ("", "."):
            continue
        if part == "..":
            if parts:
                parts.pop()
            continue
        parts.append(part.rstrip(". "))  # Windows ignores trailing dots and spaces
    out = head + "\\" + "\\".join(parts) if (head or rest.startswith("\\")) else "\\".join(parts)
    return out.lower()


def inside(path: str, roots: tuple[str, ...]) -> bool:
    p = norm_path(path)
    if not p:
        return False
    for r in roots:
        r = norm_path(r)
        if p == r or p.startswith(r.rstrip("\\") + "\\"):
            return True
    return False


def domain_of(url: str) -> str:
    try:
        u = urllib.parse.urlsplit(str(url).strip())
    except ValueError:
        return ""
    host = (u.hostname or "").lower().rstrip(".")
    try:
        host = host.encode("idna").decode("ascii")
    except UnicodeError:
        pass
    return host[4:] if host.startswith("www.") else host


def domain_ok(url: str, domains: tuple[str, ...]) -> bool:
    host = domain_of(url)
    return bool(host) and any(host == d or host.endswith("." + d) for d in domains)


def mentioned_paths(text: str) -> list[str]:
    out = [m.group(0).rstrip(".,;:!?)") for m in _WINPATH.finditer(text or "")]
    out += [m.group(1) for m in _QUOTED_FILE.finditer(text or "")]
    return list(dict.fromkeys(out))[:10]


def mentioned_domains(text: str) -> list[str]:
    return list(dict.fromkeys(d for d in (domain_of(u) for u in _URL.findall(text or "")) if d))[:10]


def is_read_only_intent(text: str) -> bool:
    t = (text or "")[:2000]
    return bool(_READ_INTENT.search(t)) and not _ACTION.search(t)


# ---------------------------------------------------------------------- screen scope

APP_NAMES = {
    "chrome": ("chrome.exe", "google chrome"),
    "edge": ("msedge.exe", "microsoft edge"),
    "firefox": ("firefox.exe", "mozilla firefox"),
    "brave": ("brave.exe", "brave"),
    "opera": ("opera.exe", "opera"),
    "whatsapp": ("whatsapp.exe", "whatsapp"),
    "telegram": ("telegram.exe", "telegram"),
    "outlook": ("outlook.exe", "olk.exe", "outlook"),
    "teams": ("ms-teams.exe", "teams.exe", "microsoft teams"),
    "slack": ("slack.exe", "slack"),
    "excel": ("excel.exe", "excel"),
    "word": ("winword.exe", "word"),
    "notepad": ("notepad.exe", "notepad"),
    "vscode": ("code.exe", "visual studio code"),
    "explorer": ("explorer.exe", "file explorer"),
}
# Names that are also ordinary words ("only one word", "only the edge") count only as "in/on <name>" or
# "<name> app/window/page/tab".
_WEAK = r"(?:word|edge|opera|teams|slack|explorer|excel)"
_APP_WORD = (
    r"((?:google\s+)?chrome|microsoft\s+edge|firefox|brave|whatsapp|telegram|outlook|notepad|vs\s*code|vscode|browser"
    r"|" + _WEAK + r"(?=\s+(?:app|window|page|tab)\b)"
    r"|(?<=in\s)" + _WEAK + r"|(?<=on\s)" + _WEAK + r")"
)
_SCOPE = re.compile(
    r"\b(only|just|sirf|bas|stay(?:\s+(?:in|on))?|limit(?:ed)?\s+to|restrict(?:ed)?\s+to)\b[^.?!\n]{0,40}?"
    r"\b(?:(?:this|the|current|same|is|isi|my)\s+)?" + _APP_WORD + r"(?:\s+(page|tab|window|app))?"
    r"|\b(only|just|sirf|bas|stay(?:\s+(?:in|on))?)\b[^.?!\n]{0,30}?\b(this|current|the\s+same|is|isi)\s+(page|tab|window|app)\b"
    r"|\b(?:do\s+not|don'?t|never|mat)\s+(?:open|use|switch\s+to|go\s+to|launch)\s+(?:any\s+)?(?:other|another|new|doosr[ai])\s+(apps?|windows?|tabs?|browsers?|programs?)",
    re.I,
)


def screen_scope(text: str, window: str = "") -> tuple[tuple[str, ...] | None, bool]:
    """(apps, page_only) from the user's words. `window` is 'title | exe' of the window the user was looking at
    when they asked (the one behind the HUD); "only this page" with no app named means that window's app."""
    t = (text or "")[:2000]
    hits = list(_SCOPE.finditer(t))
    if not hits:
        return None, False
    apps: list[str] = []
    page = False
    for m in hits:
        words = m.group(0).lower()
        for key, (exe, *names) in APP_NAMES.items():
            spelled = [key] + [n for n in names if " " in n] + (["vs code"] if key == "vscode" else [])
            if any(re.search(r"\b" + re.escape(w) + r"\b", words) for w in spelled):
                apps.append(key)
        if "browser" in words and not apps:
            apps += ["chrome", "edge", "firefox", "brave", "opera"]
        if re.search(r"\b(page|tab)s?\b", words):
            page = True
    if not apps:
        win = (window or "").lower()
        apps = [k for k, (exe, *names) in APP_NAMES.items() if exe in win or any(n in win for n in names)][:1]
        if not apps and win:
            apps = ["window:" + win.split(" | ")[0][:80]]
    return (tuple(dict.fromkeys(apps)) or None), page


def window_matches(window: str, apps: tuple[str, ...]) -> bool:
    w = (window or "").lower()
    for a in apps:
        if a.startswith("window:"):
            if a[7:] and a[7:] in w:
                return True
            continue
        exe, *names = APP_NAMES.get(a, (a, a))
        if exe in w or any(n in w for n in names):
            return True
    return False


def _foreground() -> str:
    """'title | exe' of the window a screen action would land in ('' when unknown, e.g. not on Windows)."""
    try:
        from . import winapi

        win = winapi.work_window()
        return f"{win.title} | {win.name}" if win else ""
    except Exception:
        return ""


FOREGROUND = _foreground  # tests replace this
# Leaving the window/app: always refused under a screen scope.
_LEAVE_KEYS = {("alt", "tab"), ("win",), ("alt", "esc"), ("ctrl", "esc"), ("win", "d"), ("win", "tab"), ("alt", "f4")}
# Leaving the page/tab: refused when the request must stay on its page.
_TAB_KEYS = {
    ("ctrl", "t"), ("ctrl", "n"), ("ctrl", "shift", "n"), ("ctrl", "tab"), ("ctrl", "shift", "tab"),
    ("ctrl", "pageup"), ("ctrl", "pagedown"), ("ctrl", "l"), ("alt", "d"), ("f6",), ("alt", "left"), ("alt", "right"),
    ("ctrl", "w"), ("ctrl", "shift", "t"), *((("ctrl", str(i)),) for i in range(1, 10)),
}
_LAUNCHERS = {"open_url", "web_open", "open_path", "download_file", "play_youtube", "vscode_open", "vscode_new_project", "run_skill",
              "start_background_job", "start_team", "restore_workspace", "ai_agent_control", "power"}
_WINDOW_TOOLS = {"focus_window": "title", "window_action": "title", "close_app": "name", "open_app": "name"}


def _app_key(window: str) -> str:
    """The APP_NAMES key for 'title | exe' (or 'window:<title>' for an app Zuvo has no name for)."""
    w = (window or "").lower()
    for k, (exe, *names) in APP_NAMES.items():
        if exe in w or any(n in w for n in names):
            return k
    for k, (exe, *_names) in APP_NAMES.items():  # a bare process name: "msedge", "WhatsApp"
        if re.search(r"\b" + re.escape(exe.rsplit(".", 1)[0]) + r"\b", w):
            return k
    return ("window:" + w.split(" | ")[0][:80]) if w else ""


# Windows' own shell surfaces: a click there opens or switches apps.
SHELL_CLASSES = {"Shell_TrayWnd", "Shell_SecondaryTrayWnd", "NotifyIconOverflowWindow", "TopLevelWindowForOverflowXamlIsland",
                 "Windows.UI.Core.CoreWindow", "XamlExplorerHostIslandWindow", "Progman", "WorkerW", "MultitaskingViewFrame"}
_POINT_TOOLS = {"click": (("x", "y"),), "scroll": (("x", "y"),), "drag": (("x1", "y1"), ("x2", "y2"))}


def _points(name: str, args: dict) -> list[tuple[int, int]]:
    """Desktop pixels a screen tool would act on, from the latest screenshot (no calibration: this only asks
    which window is there). Points that can't be mapped are left to grounding, which refuses them."""
    try:
        from . import grounding
        from .tools import screen

        if name == "click_element":
            el = next((e for e in screen.STATE["elements"] if e.id == int(args.get("id", -1))), None)
            return [tuple(int(v) for v in el.center)] if el is not None else []
        f = screen.STATE.get("frame")
        if f is None or name not in _POINT_TOOLS:
            return []
        out = []
        for kx, ky in _POINT_TOOLS[name]:
            if args.get(kx) is None or args.get(ky) is None:
                continue
            x, y, _ = grounding.model_to_shot(args[kx], args[ky], f.scaled_size)
            out.append(grounding.shot_to_physical(x, y, f.scaled_size, f.original_size, f.offset))
        return out
    except Exception:
        return []


def _window_at(x: int, y: int) -> tuple[str, str] | None:
    """('title | exe', window class) of the top-level window under a desktop point; None when unknown."""
    try:
        from . import winapi

        info = winapi.window_at(x, y)
        if info is None:
            return None
        if winapi.is_jarvis(info):
            return None  # Zuvo's own window: grounding refuses that click with its own reason
        return f"{info.title} | {info.name}", winapi.class_name(info.hwnd)
    except Exception:
        return None


def _page_host() -> str:
    """The host in the address bar of the browser window in front ('' when it can't be read quickly)."""
    try:
        from pywinauto.uia_element_info import UIAElementInfo

        from . import winapi
        from .feedread import _value

        win = winapi.work_window()
        if win is None or not window_matches(f"{win.title} | {win.name}", ("chrome", "edge", "firefox", "brave", "opera")):
            return ""
        deadline = time.monotonic() + 0.8
        root = UIAElementInfo(win.hwnd)
        walker = getattr(root, "iter_descendants", None)
        for info in (walker() if walker else root.descendants()):
            if time.monotonic() > deadline:
                return ""
            try:
                if info.control_type == "Edit" and "address" in (info.name or "").lower():
                    url = _value(info).strip()
                    return domain_of(url if url.lower().startswith("http") else "https://" + url) if url else ""
            except Exception:
                continue
    except Exception:
        return ""
    return ""


WINDOW_AT = _window_at  # tests replace these three
PAGE_HOST = _page_host


def _chrome_in_scope(cap: Capability) -> bool:
    try:
        from . import standing_prefs

        return standing_prefs.chrome_only() and bool(cap.apps) and "chrome" in cap.apps
    except Exception:
        return False


def _scope_check(cap: Capability, name: str, tool: Any, args: dict, read_only_tool: bool) -> str:
    """The deterministic scope gate: run before every action (policy_engine). '' = inside the token."""
    lock = lock_on()
    where = ", ".join(a[7:] if a.startswith("window:") else a for a in cap.apps or ()) or "this window"
    stay = f"you asked me to stay in {where}" + (" (this page)" if cap.page_only else "")

    def no(text: str, grant: dict | None = None, stop: bool = True) -> str:
        return Mismatch(text, grant, stop) if lock else text

    # With the lock off, a screen scope still refuses launches and leaving keys (the checks from before).
    scoped = cap.apps is not None or cap.page_only
    launch = cap.launch and (lock or not scoped)
    switch = cap.switch and (lock or not scoped)

    if name in ("open_url", "web_open", "play_youtube") and not launch and not cap.page_only and _chrome_in_scope(cap):
        pass  # "use Chrome only": open_url opens a tab in that same Chrome (CHROME-ONLY.md), so it stays in scope
    elif name in _LAUNCHERS and not launch:
        return no(f"{name.replace('_', ' ')} would open something else, and {stay}", {"launch": True})
    if name == "run_powershell" and not read_only_tool and not launch:
        return no(f"a command could open or change other apps, and {stay}", {"launch": True})
    if name in _WINDOW_TOOLS:
        target = str(args.get(_WINDOW_TOOLS[name], ""))
        in_scope = window_matches(target, cap.apps or ()) or any(a in target.lower() for a in (cap.apps or ()))
        if name == "open_app" and not launch and (cap.page_only or not in_scope):
            return no(f"opening {target[:60] or 'an app'} would leave {where}, and {stay}",
                      {"launch": True, "apps": _app_key(target) or target[:60]})
        if scoped and not in_scope:
            return no(f"{target[:60]!r} is outside the scope: {stay}", {"apps": _app_key(target) or target[:60], "switch": True})
        if not cap.apps and not switch and name in ("focus_window", "open_app"):
            return no(f"switching to {target[:60]!r} isn't allowed for this task", {"switch": True})
        return ""
    if name == "press_keys":
        from .actuator import normalize_keys

        combo = tuple(normalize_keys(args.get("keys") or []))
        if combo in _LEAVE_KEYS and not switch:
            return no(f"{'+'.join(combo)} would leave {where}, and {stay}", {"switch": True})
        if cap.page_only and combo in _TAB_KEYS:
            return no(f"{'+'.join(combo)} would leave this page, and {stay}", {"page_only": False})
    if name == "click_element" and cap.page_only:
        try:
            from .tools import screen

            el = next((e for e in screen.STATE["elements"] if e.id == int(args.get("id", -1))), None)
        except Exception:
            el = None
        if el is not None and (el.control_type == "TabItem" or el.name.strip().lower() in ("new tab", "new window")):
            return no(f"[{el.id}] '{el.name}' is another tab, and {stay}", {"page_only": False})
    ui = getattr(tool, "ui_thread", False)
    if lock and ui and (not switch or cap.apps) and name in (*_POINT_TOOLS, "click_element"):
        for x, y in _points(name, args):
            hit = WINDOW_AT(x, y)
            if hit is None:
                continue
            win, cls = hit
            if cls in SHELL_CLASSES and not switch:
                return no(f"({x}, {y}) is on the Windows taskbar or Start menu, which opens or switches apps, and {stay}",
                          {"switch": True})
            if cap.apps and cls not in SHELL_CLASSES and not window_matches(win, cap.apps):
                return no(f"({x}, {y}) is on {win.rsplit(' | ', 1)[0][:60]!r}, not {where}: {stay}",
                          {"apps": _app_key(win)})
    if ui and cap.apps:
        fg = FOREGROUND()
        if fg and not window_matches(fg, cap.apps):
            # Already outside: something switched windows. Not offered as a widening; the task stops.
            return no(f"the window in front is {fg.rsplit(' | ', 1)[0][:60]!r}, not {where}: {stay}")
    if lock and ui and cap.urls and name != "screenshot":
        host = PAGE_HOST()
        if host and not any(host == u or host.endswith("." + u) for u in cap.urls):
            return no(f"the page is now on {host}, not {', '.join(cap.urls)}: {stay}", {"urls": host})
    return ""


# ---------------------------------------------------------------------- widening a token (approval card only)

@dataclass(frozen=True)
class Extension:
    """An offer to widen one token, made by the policy engine when a call falls outside it. Signed and single
    use; `extend()` applies it only after the user pressed Allow on the card (agent._confirm). The model can
    neither make one nor apply one: neither is a tool, and the token never enters its context."""

    cap_id: str
    grant: str  # JSON
    nonce: str
    expires: float
    sig: str = ""

    def body(self) -> bytes:
        return f"ext|{self.cap_id}|{self.grant}|{self.nonce}|{self.expires:.3f}".encode()


_spent_nonces: set[str] = set()


def offer(tok: Token, grant: dict, ttl_s: float | None = None) -> Extension:
    from . import config

    ttl = ttl_s if ttl_s is not None else float(getattr(config, "CONFIRM_TIMEOUT_SECONDS", 120)) + 30
    raw = Extension(tok.cap.cap_id, json.dumps(grant, sort_keys=True), secrets.token_hex(8), time.time() + ttl)
    return Extension(raw.cap_id, raw.grant, raw.nonce, raw.expires, hmac.new(_SECRET, raw.body(), hashlib.sha256).hexdigest())


def describe(grant: dict) -> str:
    """What a widening allows, in plain words (shown on the card)."""
    parts = []
    if grant.get("apps"):
        a = str(grant["apps"])
        parts.append(f"work in {a[7:] if a.startswith('window:') else a} too")
    if grant.get("launch"):
        parts.append("open apps, files or links")
    if grant.get("switch"):
        parts.append("switch windows (taskbar, Alt+Tab)")
    if grant.get("page_only") is False:
        parts.append("use other tabs")
    if grant.get("urls"):
        parts.append(f"use pages on {grant['urls']}")
    if grant.get("more"):
        parts.append(f"take {int(grant['more'])} more actions")
    return ", ".join(parts) or "go a little further"


def extend(tok: Token, ext: Extension, now: float | None = None) -> Token:
    """The widened token. Raises ValueError for a forged, reused, expired or foreign offer."""
    now = time.time() if now is None else now
    if not isinstance(ext, Extension) or not isinstance(tok, Token):
        raise ValueError("not an extension")
    good = hmac.new(_SECRET, Extension(ext.cap_id, ext.grant, ext.nonce, ext.expires).body(), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(ext.sig, good):
        raise ValueError("extension signature does not match")
    if ext.cap_id != tok.cap.cap_id:
        raise ValueError("extension is for another task")
    if now > ext.expires:
        raise ValueError("extension expired")
    if valid(tok, now) not in ("", "capability used up"):
        raise ValueError(valid(tok, now))
    with _lock:
        if ext.nonce in _spent_nonces:
            raise ValueError("extension already used")
        _spent_nonces.add(ext.nonce)
    import dataclasses

    g = json.loads(ext.grant)
    c = tok.cap
    ch: dict = {"grants": c.grants + (describe(g),)}
    if g.get("apps") and c.apps is not None:
        ch["apps"] = tuple(dict.fromkeys(c.apps + (str(g["apps"]),)))
    if g.get("launch"):
        ch["launch"] = True
    if g.get("switch"):
        ch["switch"] = True
    if g.get("page_only") is False:
        ch["page_only"] = False
    if g.get("urls") and c.urls is not None:
        ch["urls"] = tuple(dict.fromkeys(c.urls + (str(g["urls"]),)))
    if g.get("more"):
        ch["max_actions"] = c.max_actions + max(1, min(int(g["more"]), 1000))
    new = mint(dataclasses.replace(c, **ch))
    new.used = tok.used
    return new


def derive(text: str, files: list[str] | None = None, automated: bool = False, now: float | None = None,
           window: str = "") -> Token:
    """The capability for a request, from the user's own words and attachments (and, for "only this page",
    the window the user was looking at when they asked)."""
    tok = _derive(text, files, automated, now)
    apps, page = screen_scope(text, window)
    if apps:
        import dataclasses

        ch: dict = {"apps": apps, "page_only": page, "why": tok.cap.why + f"; stay in {', '.join(apps)}"}
        if lock_on():
            ch.update(launch=False, switch=False, max_actions=min(tok.cap.max_actions, SCOPE_MAX_ACTIONS))
            host = PAGE_HOST() if page else ""
            if host:
                ch["urls"] = (host,)
        tok = mint(dataclasses.replace(tok.cap, **ch))
    return tok


def _derive(text: str, files: list[str] | None = None, automated: bool = False, now: float | None = None) -> Token:
    now = time.time() if now is None else now
    cid = uuid.uuid4().hex[:12]
    if not automated and is_read_only_intent(text):
        paths = [f for f in (files or []) if f] + mentioned_paths(text)
        domains = mentioned_domains(text)
        if paths:
            cap = Capability(cid, "read_only", tuple(sorted(READ_TOOLS_FILE | ALWAYS_OK)), True,
                             tuple(dict.fromkeys(paths)), (), False, now, now + NARROW_TTL_S, NARROW_MAX_ACTIONS,
                             "read-only request about a file you named")
        elif domains:
            cap = Capability(cid, "read_only", tuple(sorted(READ_TOOLS_WEB | ALWAYS_OK)), True, (), tuple(domains),
                             True, now, now + NARROW_TTL_S, NARROW_MAX_ACTIONS, "read-only request about a page you named")
        else:
            cap = Capability(cid, "read_only", None, True, None, None, True, now, now + NARROW_TTL_S,
                             NARROW_MAX_ACTIONS, "read-only request")
        return mint(cap)
    return mint(Capability(cid, "broad", None, False, None, None, True, now, now + BROAD_TTL_S, BROAD_MAX_ACTIONS,
                           "a request from you" if not automated else "a routine or trigger"))


def check(tok: Token, tool: Any, args: dict, read_only_tool: bool) -> str:
    """'' when this call is inside the capability, else why not. Does not spend it."""
    cap = tok.cap
    name = getattr(tool, "name", "") if not isinstance(tool, str) else tool
    if name in ALWAYS_OK:
        return ""
    if cap.tools is not None and name not in cap.tools:
        return f"this request ({cap.why}) may only use {', '.join(t for t in cap.tools if t not in ALWAYS_OK)}"
    if cap.read_only and not read_only_tool:
        return f"this request ({cap.why}) is read-only, and {name.replace('_', ' ')} changes things"
    if not cap.network and name in NETWORK_TOOLS:
        return f"this request ({cap.why}) has no web access"
    args = args or {}
    if cap.paths is not None:
        for k in PATH_KEYS:
            v = args.get(k)
            if isinstance(v, str) and v.strip() and not inside(v, cap.paths) and not _same_name(v, cap.paths):
                return f"{v[:80]!r} is outside what this request may touch ({', '.join(p[:60] for p in cap.paths)})"
        if name in ("find_files", "search_documents", "list_dir", "code_search") and not any(isinstance(args.get(k), str) and args.get(k) for k in PATH_KEYS):
            return "this request may only look inside the file you named"
    if cap.apps is not None or cap.page_only or not cap.launch or not cap.switch:
        why = _scope_check(cap, name, tool, args, read_only_tool)
        if why:
            return why
    if cap.domains is not None:
        for k in URL_KEYS:
            v = args.get(k)
            if isinstance(v, str) and v.strip() and not domain_ok(v, cap.domains):
                return f"{domain_of(v) or v[:60]!r} is not a site this request may contact ({', '.join(cap.domains) or 'none'})"
    return ""


def _same_name(path: str, roots: tuple[str, ...]) -> bool:
    """A bare file name the user quoted ("report.pdf") matches that same name given with a folder."""
    p = norm_path(path)
    for r in roots:
        r = norm_path(r)
        if "\\" not in r and (p == r or p.endswith("\\" + r)):
            return True
        if "\\" not in p and r.endswith("\\" + p):
            return True
    return False


def public(tok: Token | None) -> dict:
    if tok is None:
        return {}
    c = tok.cap
    return {
        "id": c.cap_id,
        "scope": c.scope,
        "read_only": c.read_only,
        "tools": list(c.tools) if c.tools is not None else None,
        "paths": list(c.paths) if c.paths is not None else None,
        "domains": list(c.domains) if c.domains is not None else None,
        "network": c.network,
        "expires_in_s": max(0, round(c.expires - time.time())),
        "used": tok.used,
        "why": c.why,
        "apps": list(c.apps) if c.apps is not None else None,
        "page_only": c.page_only,
        "launch": c.launch,
        "switch": c.switch,
        "urls": list(c.urls) if c.urls is not None else None,
        "max_actions": c.max_actions,
        "grants": list(c.grants),
    }
