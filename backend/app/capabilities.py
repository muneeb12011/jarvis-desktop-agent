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
READ_TOOLS_WEB = {"read_webpage"}
READ_TOOLS_ANY = {"web_search", "news_headlines", "weather"}
ALWAYS_OK = {
    "update_plan", "get_datetime", "about_me", "wait", "enable_tools", "screenshot",
    # stopping things is always allowed (as in policy.STOPPERS)
    "cancel_job", "cancel_team", "pause_job", "cancel_reminder", "stop_meeting", "lock_jarvis",
}
PATH_KEYS = ("path", "source", "destination", "root", "folder", "working_folder", "parent", "target", "save_to")
URL_KEYS = ("url",)
NETWORK_TOOLS = READ_TOOLS_WEB | READ_TOOLS_ANY | {"open_url", "download_file", "rehearse_web_form", "find_leads", "enrich_lead", "read_feed", "play_youtube"}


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
_LAUNCHERS = {"open_url", "open_path", "download_file", "play_youtube", "vscode_open", "vscode_new_project", "run_skill",
              "start_background_job", "start_team", "restore_workspace", "ai_agent_control", "power"}
_WINDOW_TOOLS = {"focus_window": "title", "window_action": "title", "close_app": "name", "open_app": "name"}


def _scope_check(cap: Capability, name: str, tool: Any, args: dict, read_only_tool: bool) -> str:
    where = ", ".join(a[7:] if a.startswith("window:") else a for a in cap.apps or ()) or "this window"
    stay = f"you asked me to stay in {where}" + (" (this page)" if cap.page_only else "")
    if name in _LAUNCHERS:
        return f"{name.replace('_', ' ')} would open something else, and {stay}"
    if name == "run_powershell" and not read_only_tool:
        return f"a command could open or change other apps, and {stay}"
    if name in _WINDOW_TOOLS:
        target = str(args.get(_WINDOW_TOOLS[name], ""))
        if name == "open_app" and cap.page_only:
            return f"opening an app (even {target or 'the same one'} again) leaves this page, and {stay}"
        if not window_matches(target, cap.apps or ()) and not any(a in target.lower() for a in (cap.apps or ())):
            return f"{target[:60]!r} is outside the scope: {stay}"
        return ""
    if name == "press_keys":
        from .actuator import normalize_keys

        combo = tuple(normalize_keys(args.get("keys") or []))
        if combo in _LEAVE_KEYS or (cap.page_only and combo in _TAB_KEYS):
            return f"{'+'.join(combo)} would leave {'this page' if cap.page_only else where}, and {stay}"
    if name == "click_element" and cap.page_only:
        try:
            from .tools import screen

            el = next((e for e in screen.STATE["elements"] if e.id == int(args.get("id", -1))), None)
        except Exception:
            el = None
        if el is not None and (el.control_type == "TabItem" or el.name.strip().lower() in ("new tab", "new window")):
            return f"[{el.id}] '{el.name}' is another tab, and {stay}"
    if getattr(tool, "ui_thread", False) and cap.apps:
        fg = FOREGROUND()
        if fg and not window_matches(fg, cap.apps):
            return f"the window in front is {fg.rsplit(' | ', 1)[0][:60]!r}, not {where}: {stay}"
    return ""


def derive(text: str, files: list[str] | None = None, automated: bool = False, now: float | None = None,
           window: str = "") -> Token:
    """The capability for a request, from the user's own words and attachments (and, for "only this page",
    the window the user was looking at when they asked)."""
    tok = _derive(text, files, automated, now)
    apps, page = screen_scope(text, window)
    if apps:
        import dataclasses

        cap = dataclasses.replace(tok.cap, apps=apps, page_only=page, why=tok.cap.why + f"; stay in {', '.join(apps)}")
        tok = mint(cap)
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
    if cap.apps is not None or cap.page_only:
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
    }
