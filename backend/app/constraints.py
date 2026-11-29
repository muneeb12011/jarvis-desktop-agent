"""
Active rules: the user's explicit instructions, turned into constraints the code enforces (INTELLIGENCE-2.md).

On the PC (2026-11-28) Zuvo said "Understood, I will use Chrome for all browser work" and then opened the other
browser again, five times. A rule the model merely reads can be forgotten; a rule here is checked before every
tool call, the same way the permission engine is, and it can only refuse, never allow more.

Three scopes, because "never open Edge" and "use Edge for this task" are both real instructions:

  always   kept across restarts (DATA_DIR/active_rules.json)   "never open Edge", "I told you to use Chrome"
  session  until Zuvo restarts or you say "reset rules"       "work in this folder", "don't modify this file"
  task     only for the request it came with                  "use Edge for this task", "don't open a new window"

A narrower scope wins over a wider one of the same kind: a task rule "use Edge" overrides the standing "Chrome
only" rule for that one request, then the standing rule is back.

Kinds:
  avoid_app      never launch/focus/drive this app           value: "edge"
  browser        which browser web work happens in           value: "chrome" | "edge" | "firefox" | "any"
  reuse_window   don't open new windows/instances            value: "1"
  folder_only    file changes only inside this folder        value: a path
  protect_file   never change this file                      value: a path
  quiet          don't speak replies aloud                    value: "1"
  no_repeat      don't do this exact action again             value: a tool:target key

Only the user's own words (main._handle_user_text: HUD and paired phone) create rules. A web page, a file or the
model cannot. Every rule is listed, can be switched off, and can be deleted (Settings > Learning, /api/learning).
"""

from __future__ import annotations

import json
import os
import re
import threading
import time
import uuid
from dataclasses import asdict, dataclass, field

from . import config

FILE = config.DATA_DIR / "active_rules.json"
_lock = threading.Lock()
SCOPES = ("task", "session", "always")
KINDS = ("avoid_app", "browser", "reuse_window", "folder_only", "protect_file", "quiet", "no_repeat")
APPS = {
    "edge": ("msedge", "microsoft edge", "edge"),
    "chrome": ("chrome", "google chrome"),
    "firefox": ("firefox", "mozilla"),
    "brave": ("brave",),
    "opera": ("opera",),
    "notepad": ("notepad",),
    "word": ("winword", "microsoft word", "word"),
    "excel": ("excel", "microsoft excel"),
    "whatsapp": ("whatsapp",),
    "teams": ("teams", "ms-teams"),
    "outlook": ("outlook",),
    "spotify": ("spotify",),
}
BROWSERS = ("chrome", "edge", "firefox", "brave", "opera")


@dataclass
class Rule:
    kind: str
    value: str
    scope: str = "always"
    said: str = ""  # the user's words it came from (for the Learning panel)
    id: str = field(default_factory=lambda: uuid.uuid4().hex[:8])
    created: float = field(default_factory=time.time)
    on: bool = True
    blocked: int = 0  # how many times it stopped a wrong action (shown, and used by the benchmark)

    def describe(self) -> str:
        v = self.value
        return {
            "avoid_app": f"Never open or use {v.title()}.",
            "browser": "Any browser is fine." if v == "any" else f"Do all web work in your open {v.title()}.",
            "reuse_window": "Use the window that's already open; don't open new windows.",
            "folder_only": f"Only change files inside {v}.",
            "protect_file": f"Never change {v}.",
            "quiet": "Don't speak replies aloud.",
            "no_repeat": f"Don't repeat: {v}.",
        }.get(self.kind, f"{self.kind}: {v}")


_session: list[Rule] = []
_task: list[Rule] = []


def _load() -> list[Rule]:
    try:
        data = json.loads(FILE.read_text(encoding="utf-8"))
        return [Rule(**{k: v for k, v in r.items() if k in Rule.__dataclass_fields__}) for r in data]
    except Exception:
        return []


def _save(rules: list[Rule]) -> None:
    FILE.write_text(json.dumps([asdict(r) for r in rules], indent=2), encoding="utf-8")


def enabled() -> bool:
    return os.environ.get("JARVIS_ACTIVE_RULES", "on").lower() != "off" and os.environ.get("JARVIS_INTEL", "on") != "off"


def all_rules() -> list[Rule]:
    with _lock:
        return [*_task, *_session, *_load()]


def active(kind: str) -> list[Rule]:
    """Rules of one kind in force now, narrowest scope first."""
    if not enabled():
        return []
    return [r for r in all_rules() if r.on and r.kind == kind]


def effective(kind: str) -> Rule | None:
    """The one rule of a single-valued kind (browser, quiet) that applies: task beats session beats always."""
    rules = active(kind)
    return rules[0] if rules else None


def add(kind: str, value: str, scope: str = "always", said: str = "") -> Rule:
    """Add a rule, replacing one of the same kind and value (or, for single-valued kinds, the same kind) in that
    scope: "use Edge" after "use Chrome" is an updated value, not a conflict to keep."""
    assert kind in KINDS and scope in SCOPES
    rule = Rule(kind, value.strip(), scope, said[:200])
    single = kind in ("browser", "quiet", "reuse_window")
    with _lock:
        store = _load() if scope == "always" else (_session if scope == "session" else _task)
        keep = [r for r in store if not (r.kind == kind and (single or r.value.lower() == rule.value.lower()))]
        if kind == "browser" and value != "any":
            # "Use Chrome" contradicts an older "never use Chrome": the newer instruction wins.
            keep = [r for r in keep if not (r.kind == "avoid_app" and r.value == value)]
        if kind == "avoid_app":
            keep = [r for r in keep if not (r.kind == "browser" and r.value == value)]
        keep.insert(0, rule)
        if scope == "always":
            _save(keep)
        else:
            store[:] = keep
    _sync_prefs(rule)
    return rule


def _sync_prefs(rule: Rule) -> None:
    """The browser rule and the Chrome-only preference (standing_prefs.py) are one setting."""
    if rule.kind != "browser" or rule.scope != "always":
        return
    from . import standing_prefs

    standing_prefs.set("browser", "chrome" if rule.value == "chrome" else "any")


def remove(rule_id: str) -> bool:
    with _lock:
        for store in (_task, _session):
            for r in list(store):
                if r.id == rule_id:
                    store.remove(r)
                    return True
        saved = _load()
        left = [r for r in saved if r.id != rule_id]
        if len(left) != len(saved):
            _save(left)
            return True
    return False


def set_on(rule_id: str, on: bool) -> bool:
    with _lock:
        for r in [*_task, *_session]:
            if r.id == rule_id:
                r.on = on
                return True
        saved = _load()
        for r in saved:
            if r.id == rule_id:
                r.on = on
                _save(saved)
                return True
    return False


def end_task() -> None:
    with _lock:
        _task.clear()


def reset_session() -> None:
    with _lock:
        _task.clear()
        _session.clear()


def note_block(rule: Rule) -> None:
    rule.blocked += 1
    if rule.scope == "always":
        with _lock:
            saved = _load()
            for r in saved:
                if r.id == rule.id:
                    r.blocked += 1
            _save(saved)


def public_list() -> list[dict]:
    return [{**asdict(r), "text": r.describe()} for r in all_rules()]


# ------------------------------------------------------------------ the user's words

def _app_in(text: str) -> str:
    low = text.lower()
    for key, names in APPS.items():
        if any(re.search(r"\b" + re.escape(n) + r"\b", low) for n in names):
            return key
    return ""


_TASK = re.compile(r"\b(for this (task|one|time)|this time|just (now|this once)|right now only|is (task|baar) ke liye|abhi ke liye)\b", re.I)
_ALWAYS = re.compile(r"\b(always|never|from now on|next time|every time|remember|i told you|i said|i already said|"
                     r"going forward|hamesha|kabhi (bhi )?nahi|aage se)\b", re.I)
_USE_APP = re.compile(r"\b(use|only|strictly|work (on|in)|do (it|everything|all|work) (on|in))\b", re.I)
_REUSE = re.compile(r"\b(don'?t|dont|do not|never|stop)\b[^.?!]{0,25}\b(open|create|make|launch)(ing)?\b[^.?!]{0,15}"
                    r"\b(new|another|second|other)\b[^.?!]{0,10}\b(window|instance|browser|chrome)\b|"
                    r"\b(use|work (on|in)|in|on) (the )?(existing|same|open|opened|current|already open(ed)?) "
                    r"(window|browser|chrome|tab)\b|\bwhy (do )?(you )?(always )?(need|open) (a )?new chrome\b", re.I)
_FOLDER = re.compile(r"\b(work|stay|only work|keep)\b[^.?!]{0,10}\b(in|inside)\b\s+(this folder|the folder\s+|folder\s+)?"
                     r"(?P<path>[A-Za-z]:\\[^\s\"']+|~[/\\][^\s\"']+)", re.I)
_PROTECT = re.compile(r"\b(don'?t|dont|do not|never)\b\s+(modify|change|edit|touch|delete|overwrite)\s+"
                      r"(?P<path>[A-Za-z]:\\[^\s\"']+|[\w.-]+\.\w{1,5})", re.I)
_QUIET = re.compile(r"\b(stop talking|don'?t (talk|speak)|be quiet|no voice|chup (raho|karo)|mat bolo)\b", re.I)
_TALK = re.compile(r"\b(you can talk|talk again|speak again|start talking|bol sakte ho)\b", re.I)
_ANY = re.compile(r"\b(any browser is fine|use (the )?default browser|any browser)\b", re.I)


def _wanted_browser(clause: str) -> str:
    """The browser the user asks FOR, not one they complain about: in "you again opened Edge, I said use Chrome
    only" that's Chrome."""
    names = {n: k for k in BROWSERS for n in APPS[k]}
    alt = "|".join(sorted((re.escape(n) for n in names), key=len, reverse=True))
    m = re.search(r"\b(?:use|using|work (?:on|in)|do (?:it|everything|all|work) (?:on|in)|only (?:on|in)|on|in)\s+"
                  r"(?:my |the |your |existing |open |opened |only |same )*(" + alt + r")\b", clause, re.I)
    if not m:
        m = re.search(r"\b(" + alt + r")\s+only\b", clause, re.I)
    return names.get(m.group(1).lower(), "") if m else ""


def _never_this_app(clause: str, app: str) -> bool:
    """'never open Edge' / 'don't use edge' / 'edge mat kholo': the app must be what's being refused, so
    "don't open a new window, use the existing chrome" is not a rule against Chrome."""
    names = "|".join(re.escape(n) for n in APPS[app])
    return bool(re.search(r"\b(never|don'?t|dont|do not|stop|no more)\s+(ever\s+)?(again\s+)?(open|use|launch|start|go to)(ing)?\s+"
                          r"(the\s+|a\s+|any\s+|that\s+|microsoft\s+|google\s+)?(" + names + r")\b", clause, re.I)
                or re.search(r"\b(" + names + r")\s+(mat|na|nahi|kabhi nahi)\s+(kholo|kholna|chalao|use karo)", clause, re.I)
                or re.search(r"\b(close|kill)\s+(the\s+)?(" + names + r")\b.*\b(never|don'?t)\s+(open|use)\s+(it|that)\b",
                             clause, re.I))


def learn(text: str) -> list[Rule]:
    """Turn explicit instructions in the user's own words into rules. Returns the rules added."""
    if not enabled():
        return []
    t = (text or "")[:600]
    out: list[Rule] = []
    scope_default = "task" if _TASK.search(t) else "always"
    for clause in re.split(r"(?<=[.!?])\s+|\band (?:also )?(?=(?:never|don'?t|use|only)\b)", t):
        if not clause or not clause.strip():
            continue
        c = clause.strip()
        app = _app_in(c)
        scope = "task" if _TASK.search(c) else scope_default
        if _ANY.search(c):
            out.append(add("browser", "any", scope, c))
            continue
        if app and _never_this_app(c, app) and not re.search(r"\bonly\b", c, re.I):
            out.append(add("avoid_app", app, scope, c))
            continue
        wanted = _wanted_browser(c)
        if wanted:
            app = wanted
        if wanted and (_ALWAYS.search(c) or re.search(r"\bonly|strictly|existing|for this\b", c, re.I)):
            out.append(add("browser", app, scope, c))
            if app == "chrome" and scope == "always" and not any(r.value == "edge" for r in active("avoid_app")):
                out.append(add("avoid_app", "edge", "always", c))
    if _REUSE.search(t):
        out.append(add("reuse_window", "1", "task" if _TASK.search(t) else "always" if _ALWAYS.search(t) else "session", t))
    m = _FOLDER.search(t)
    if m:
        out.append(add("folder_only", m.group("path").rstrip(".,"), "task" if _TASK.search(t) else "session", t))
    m = _PROTECT.search(t)
    if m:
        out.append(add("protect_file", m.group("path").rstrip(".,"), "session", t))
    if _QUIET.search(t):
        out.append(add("quiet", "1", "session", t))
    elif _TALK.search(t):
        for r in active("quiet"):
            remove(r.id)
    return [r for r in out if r]


# ------------------------------------------------------------------ enforcement

_LAUNCH_TOOLS = {"open_app", "focus_window", "window_action", "run_powershell", "open_path", "open_url", "play_youtube"}
_FILE_CHANGE_KEYS = ("path", "src", "dst", "source", "destination", "folder", "target", "file", "new_path")
_CHANGE_TOOLS = {"write_file", "append_file", "edit_file", "make_folder", "copy_path", "move_path", "rename_path",
                 "delete_path", "organize_folder", "code_edit", "code_write", "enter_rows"}


def _blob(args: dict) -> str:
    return json.dumps(args or {}, ensure_ascii=False).lower()


def _norm(p: str) -> str:
    return os.path.normcase(os.path.normpath(os.path.expandvars(os.path.expanduser(p.strip().strip('"')))))


def _mentions_app(blob: str, app: str) -> bool:
    return any(re.search(r"(?<![a-z])" + re.escape(n) + r"(?![a-z])", blob) for n in APPS.get(app, (app,)))


def _closing(name: str, blob: str) -> bool:
    return name in ("close_app",) or bool(re.search(r"stop-process|taskkill|\"close\"|\"minimize\"", blob))


def check(name: str, tool, args: dict) -> tuple[str, Rule | None]:
    """('', None) when the call is fine; otherwise why not and the rule that refused it."""
    if not enabled():
        return "", None
    blob = _blob(args)
    if name in _LAUNCH_TOOLS and not _closing(name, blob):
        browser = effective("browser")
        for r in active("avoid_app"):
            if browser and browser.value == r.value and SCOPES.index(browser.scope) < SCOPES.index(r.scope):
                continue  # "use Edge for this task" overrides "never Edge" for this task
            if _mentions_app(blob, r.value):
                return f"Not done: you told me {r.describe().lower()}", r
        if browser and browser.value not in ("any",):
            for other in BROWSERS:
                if other != browser.value and _mentions_app(blob, other) and name != "open_url":
                    return (f"Not done: you asked for {browser.value.title()} only, and this would open "
                            f"{other.title()}."), browser
    reuse = effective("reuse_window")
    if reuse and name == "press_keys":
        keys = [str(k).lower() for k in (args.get("keys") or [])]
        if set(keys) in ({"ctrl", "n"}, {"ctrl", "shift", "n"}):
            return "Not done: you asked me not to open new windows. Use the window that's already open.", reuse
    if reuse and name == "open_app":
        target = str(args.get("name", ""))
        from . import worldstate

        if worldstate.app_is_open(target):
            return (f"Not done: {target} is already open and you asked me to use the existing window. "
                    f"Use focus_window instead."), reuse
    if name in _CHANGE_TOOLS or name == "run_powershell":
        paths = [str(v) for k, v in (args or {}).items() if k in _FILE_CHANGE_KEYS and isinstance(v, str)]
        for r in active("protect_file"):
            want = _norm(r.value)
            base = os.path.basename(want)
            for p in paths or [blob]:
                pn = _norm(p) if paths else p
                if pn == want or (os.sep not in r.value and "/" not in r.value and os.path.basename(pn) == base) \
                        or (not paths and base and base in pn and name == "run_powershell"):
                    return f"Not done: you told me {r.describe().lower()}", r
        roots = active("folder_only")
        if roots and paths:
            from .platform_utils import resolve_path

            for p in paths:
                real = _norm(str(resolve_path(p)))
                if not any(real == _norm(r.value) or real.startswith(_norm(r.value) + os.sep) for r in roots):
                    return f"Not done: you asked me to only work inside {roots[0].value}.", roots[0]
    return "", None


def prompt_block() -> str:
    rules = [r for r in all_rules() if r.on and r.kind != "no_repeat"]
    if not rules or not enabled():
        return ""
    seen, lines = set(), []
    for r in rules:
        key = (r.kind, r.value)
        if key in seen:
            continue
        seen.add(key)
        lines.append(f"- {r.describe()}" + (" (this task)" if r.scope == "task" else ""))
    return ("ACTIVE RULES (the user's own instructions; code refuses any step that breaks them, so plan around "
            "them instead of trying):\n" + "\n".join(lines[:12]) + "\n\n")
