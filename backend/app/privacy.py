"""Keep the person's identity out of anything that leaves the app: crash reports, Sentry, exported traces.

security.redact() removes keys and passwords. This removes WHO and WHERE:
- the home folder (C:\\Users\\<name>, /home/<name>, /Users/<name>) becomes ~
- the login name, the computer name and the name/title set in Settings become <user> / <pc>
- email addresses become <email>; phone numbers become <phone>

It works on the running machine's own values, so nothing personal is ever written into the code to do it.
Used by crashlog.py (files and Sentry) and trace_export.py. Cheap, never raises.
"""

from __future__ import annotations

import getpass
import os
import re
import socket
from functools import lru_cache
from pathlib import Path

_EMAIL = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,}\b")
_PHONE = re.compile(r"(?<![\w.])\+?\d[\d\s().-]{8,}\d(?!\w)(?!\.\d)")
# Any user's home folder, even one that isn't this machine's (a path copied from elsewhere).
_HOME_ANY = re.compile(r"(?i)(\b[A-Z]:[\\/]+(?:Users|Documents and Settings)[\\/]+|(?<!\w)/(?:home|Users)/)(?!Public\b|Default\b|Shared\b|<user>)[^\\/\s\"'<>|:]+")
_GENERIC = {"user", "admin", "root", "me", "public", "default", "owner", "pc", "desktop", "localhost", "runner"}


@lru_cache(maxsize=1)
def _machine_names() -> tuple[str, ...]:
    names = set()
    for get in (getpass.getuser, socket.gethostname, lambda: os.environ.get("USERNAME", ""),
                lambda: os.environ.get("COMPUTERNAME", ""), lambda: os.environ.get("USER", "")):
        try:
            v = (get() or "").strip()
        except Exception:
            v = ""
        if len(v) >= 3 and v.lower() not in _GENERIC:
            names.add(v)
            names.add(v.split(".")[0])  # "my-pc.local" -> "my-pc"
    return tuple(sorted((n for n in names if len(n) >= 3), key=len, reverse=True))


def _profile_names() -> list[str]:
    try:
        from . import config

        out = []
        for attr in ("USER_NAME", "USER_TITLE"):
            v = (getattr(config, attr, "") or "").strip()
            if len(v) >= 3 and v.lower() not in _GENERIC:
                out.append(v)
                out += [p for p in v.split() if len(p) >= 3]
        return sorted(set(out), key=len, reverse=True)
    except Exception:
        return []


def _homes() -> list[str]:
    out = []
    for h in (str(Path.home()), os.environ.get("USERPROFILE", ""), os.environ.get("HOME", "")):
        if h and len(h) > 3:
            out += [h, h.replace("\\", "/"), h.replace("\\", "\\\\")]
    return sorted(set(out), key=len, reverse=True)


def scrub(text: str, phones: bool = True) -> str:
    """The text with the person's name, login, computer name, home folder, emails and phone numbers replaced."""
    if not text or not isinstance(text, str):
        return text
    try:
        for h in _homes():
            if h in text:
                text = text.replace(h, "~")
        text = _HOME_ANY.sub(lambda m: m.group(1) + "<user>", text)
        text = _EMAIL.sub("<email>", text)
        if phones:
            text = _PHONE.sub(lambda m: "<phone>" if sum(c.isdigit() for c in m.group(0)) >= 10 else m.group(0), text)
        for n in _machine_names():
            text = re.sub(rf"(?i)(?<![\w]){re.escape(n)}(?![\w])", "<pc>" if n.upper() == os.environ.get("COMPUTERNAME", "").upper() or n == socket.gethostname() else "<user>", text)
        for n in _profile_names():
            text = re.sub(rf"(?i)(?<![\w]){re.escape(n)}(?![\w])", "<user>", text)
    except Exception:
        return text
    return text


def scrub_obj(obj):
    """scrub() over every string in a dict/list structure."""
    if isinstance(obj, str):
        return scrub(obj)
    if isinstance(obj, dict):
        return {k: scrub_obj(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [scrub_obj(v) for v in obj]
    return obj
