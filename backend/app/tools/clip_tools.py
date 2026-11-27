"""Clipboard history tools (see cliphistory.py for what is and isn't kept)."""

from __future__ import annotations

import datetime as dt

from .. import cliphistory
from . import tool


def _ago(ts: float) -> str:
    secs = max(0, int(dt.datetime.now().timestamp() - ts))
    if secs < 60:
        return "just now"
    if secs < 3600:
        return f"{secs // 60} min ago"
    return dt.datetime.fromtimestamp(ts).strftime("%H:%M")


@tool(
    "clipboard_history",
    "List what the user copied earlier this session (newest first, text only, never passwords or keys). "
    "Use for 'what was that link I copied', 'the address I copied before'. Optional search words.",
    {"search": {"type": "string"}, "limit": {"type": "integer"}},
    category="clipboard",
)
def clipboard_history(search: str = "", limit: int = 10) -> str:
    if not cliphistory.enabled():
        return "Clipboard history is turned off (JARVIS_CLIPBOARD_HISTORY=0)."
    clips = cliphistory.items()
    if search:
        words = search.lower().split()
        clips = [c for c in clips if all(w in c.text.lower() for w in words)]
    if not clips:
        return "Nothing matching in the clipboard history." if search else "Nothing copied since Zuvo started."
    lines = []
    for i, c in enumerate(clips[: max(1, min(int(limit or 10), 40))], 1):
        one = " ".join(c.text.split())
        preview = one if len(one) <= 160 else one[:157] + "..."
        lines.append(f"{i}. ({_ago(c.at)}) {preview}")
    return "Copied earlier (1 = newest):\n" + "\n".join(lines)


@tool(
    "clipboard_restore",
    "Put an earlier clip back on the clipboard so the user can paste it. number = position in "
    "clipboard_history (1 = newest), or give search words to pick the newest matching clip.",
    {"number": {"type": "integer"}, "search": {"type": "string"}},
    category="clipboard",
    mutates=True,
)
def clipboard_restore(number: int = 0, search: str = "") -> str:
    clips = cliphistory.items()
    if search:
        words = search.lower().split()
        clips = [c for c in clips if all(w in c.text.lower() for w in words)]
        pick = clips[0] if clips else None
    else:
        n = int(number or 1)
        pick = clips[n - 1] if 1 <= n <= len(clips) else None
    if pick is None:
        return "I don't have that clip."
    import pyperclip

    cliphistory.ignore(pick.text)
    pyperclip.copy(pick.text)
    one = " ".join(pick.text.split())
    return f"Back on the clipboard, ready to paste: {one[:120]}{'...' if len(one) > 120 else ''}"
