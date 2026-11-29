"""
Fast path: ordinary one-line commands run without asking the model (INTELLIGENCE-2.md).

"Open Notepad", "set volume to 30", "open my Downloads folder", "create a folder called Projects", "open a new
tab", "search Microsoft 365", "close this tab" each took one to three model calls (and sometimes the wrong tool).
They're recognised here by plain patterns and turned into the same step list a compiled shortcut uses
(compiler.py), so they run through agent._execute: the permission engine, active rules, contracts, undo and the
action log all still apply. Anything longer, vaguer or with more than one request goes to the model as before.

Rules of thumb that keep this safe:
  - only short, single-clause commands ("open notepad and email Ali" is not one);
  - only apps that are really installed (an alias or a Start-menu name), so "open the report" isn't an app;
  - a follow-up ("new tab", "search X", "close it") goes to the window we were working in (worldstate.py).

JARVIS_FASTPATH=off turns it off.
"""

from __future__ import annotations

import os
import re

_POLITE = re.compile(r"^\W*(?:(?:hey|ok|okay|please|pls|zuvo|jarvis|can you|could you|now|just|bro)\W+)*", re.I)
_TAIL = re.compile(r"(?:\W+(?:please|pls|now|right now|for me|bro|thanks|thank you))*\W*$", re.I)
_MULTI = re.compile(r"\b(and then|then|after that|also|aur|phir)\b|[,;]\s*\w+\s+\w+", re.I)

_FOLDERS = {"downloads": "downloads", "download": "downloads", "documents": "documents", "docs": "documents",
            "desktop": "desktop", "pictures": "pictures", "photos": "pictures", "music": "music", "videos": "videos"}
_SITE = r"(?P<site>(?:https?://)?(?:www\.)?[\w-]+(?:\.[\w-]+)*\.(?:com|org|net|io|pk|co|ai|dev|app|new|edu|gov|me|tv|uk|in)(?:/\S*)?)"

PATTERNS: list[tuple[str, re.Pattern]] = [
    ("volume", re.compile(r"^(?:set |turn |put )?(?:the )?(?:volume|sound|awaz)(?: level)?(?: to| at)? (?P<n>\d{1,3})(?: ?%| percent)?$", re.I)),
    ("mute", re.compile(r"^(?:mute|unmute)(?: the)?(?: sound| volume| audio)?$", re.I)),
    ("folder", re.compile(r"^(?:open|show)(?: me)?(?: my| the)? (?P<f>downloads?|documents|docs|desktop|pictures|photos|music|videos)(?: folder)?$", re.I)),
    ("mkdir", re.compile(r"^(?:create|make|new)(?: a)?(?: new)? folder(?: called| named)? [\"']?(?P<name>[\w .()-]{1,60}?)[\"']?"
                         r"(?: (?:in|on|inside) (?:my |the )?(?P<where>downloads?|documents|docs|desktop|pictures|music|videos|[a-z]:\\[^\"']+))?$", re.I)),
    ("newtab", re.compile(r"^(?:open |make |create )?(?:a |the |one )?new tab(?: (?:in|on) (?:the )?(?:existing |same |open |my )?chrome)?"
                          r"(?:(?: and)? (?:search(?: for)?|go to|open) (?P<q>.{2,80}))?$", re.I)),
    ("search", re.compile(r"^(?:search|google|look up)(?: for)? (?P<q>.{2,80}?)(?: on google| in chrome| on chrome| there)?$", re.I)),
    ("closetab", re.compile(r"^close (?:this|the|that) tab$", re.I)),
    ("site", re.compile(r"^(?:open|go to|visit)(?: the)? " + _SITE + r"(?: (?:in|on) (?:my )?chrome)?$", re.I)),
    ("app", re.compile(r"^(?:open|launch|start|run)(?: the| my)? (?P<app>[a-z][\w .+-]{1,30}?)(?: app| application)?$", re.I)),
]

_NOT_APPS = {"file", "folder", "tab", "new tab", "it", "that", "this", "them", "window", "the file", "browser", "page",
             "link", "website", "site", "document", "pdf", "sheet", "excel sheet", "word file", "email", "mail"}


def enabled() -> bool:
    return os.environ.get("JARVIS_FASTPATH", "on").lower() != "off" and os.environ.get("JARVIS_INTEL", "on") != "off"


def _clean(text: str) -> str:
    t = _POLITE.sub("", (text or "").strip())
    return _TAIL.sub("", t).strip()


def _app_known(name: str) -> bool:
    n = name.lower().strip()
    if n in _NOT_APPS or len(n) < 2:
        return False
    try:
        from .tools import system

        return system.app_known(n)
    except Exception:
        return False


def classify(text: str) -> tuple[str, dict] | None:
    """(intent, slots) for a simple command, else None."""
    t = _clean(text)
    if not t or len(t) > 90 or len(t.split()) > 12 or "\n" in t:
        return None
    for intent, rx in PATTERNS:
        m = rx.match(t)
        if not m:
            continue
        slots = {k: (v or "").strip() for k, v in m.groupdict().items()}
        if intent not in ("newtab",) and _MULTI.search(t):
            return None
        if intent == "app" and not _app_known(slots["app"]):
            return None
        if intent == "search" and re.search(r"\b(files?|folders?|downloads|documents|desktop|pc|computer|emails?|inbox|"
                                            r"drive|disk)\b", slots["q"], re.I):
            return None  # "search my files for X" is a file search, not the web
        return intent, slots
    return None


def _step(tool: str, **args) -> dict:
    return {"tool": tool, "args": args}


def route(text: str) -> dict | None:
    """A step plan in the compiler's shape, or None to let the model handle it."""
    if not enabled():
        return None
    hit = classify(text)
    if hit is None:
        return None
    intent, s = hit
    from . import standing_prefs, worldstate

    if intent == "volume":
        steps = [_step("set_volume", percent=max(0, min(100, int(s["n"]))))]
    elif intent == "mute":
        steps = [_step("media_control", action="mute")]
    elif intent == "folder":
        steps = [_step("open_path", path=_FOLDERS[s["f"].lower()])]
    elif intent == "mkdir":
        where = s.get("where") or ""
        base = _FOLDERS.get(where.lower(), where) if where else ""
        if not base:
            last = worldstate.get("folder")
            base = last.label if last else "desktop"
        sep = "\\" if re.match(r"^[a-z]:\\", base, re.I) else "/"
        steps = [_step("make_folder", path=base.rstrip("\\/") + sep + s["name"].strip())]
    elif intent in ("newtab", "search", "closetab"):
        if not standing_prefs.chrome_only():
            if intent == "search":
                import urllib.parse

                steps = [_step("open_url", url="https://www.google.com/search?q=" + urllib.parse.quote_plus(s["q"]))]
            else:
                return None  # another browser: the model drives it with the screen tools
        elif intent == "closetab":
            steps = [_step("chrome_tab", action="close")]
        else:
            steps = [_step("chrome_tab", action="new_tab", text=s.get("q", ""))]
    elif intent == "site":
        steps = [_step("open_url", url=s["site"])]
    elif intent == "app":
        steps = [_step("open_app", name=s["app"])]
    else:
        return None
    from . import experience

    if any(experience.failed_before(st["tool"], st["args"]) for st in steps):
        return None  # this failed here before: let the model choose another way (it sees the pitfall)
    return {"id": None, "name": intent, "status": "builtin", "builtin": True, "steps": steps}
