"""Dictation anywhere: press Ctrl+Alt+D, talk, and the words are typed into whatever app you're in
(WhatsApp, Word, Gmail in the browser, VS Code, Notepad...). Press again, or just stop talking, to finish.

The HUD records and transcribes (the same /stt the voice loop uses); this module tidies the text and
pastes it at the cursor through the clipboard, which is instant and handles Urdu and emoji, then puts
the person's own clipboard back.
"""

from __future__ import annotations

import re

from . import cliphistory

# Spoken formatting commands, said on their own: "new line", "new paragraph", ...
_COMMANDS = [
    (re.compile(r"[,.]?\s*\b(?:new|next) paragraph\b[,.]?\s*", re.I), "\n\n"),
    (re.compile(r"[,.]?\s*\b(?:new|next) line\b[,.]?\s*", re.I), "\n"),
    (re.compile(r"\s*\bfull stop\b[,.]?", re.I), "."),
    (re.compile(r"\s*\bquestion mark\b[,.?]?", re.I), "?"),
    (re.compile(r"\s*\bexclamation (?:mark|point)\b[,.!]?", re.I), "!"),
]
_FILLERS = re.compile(r"(?:(?<=^)|(?<=[\s,.]))(?:um+|uh+|erm+|hmm+|ah+)(?:[,.]\s*|\s+|$)", re.I)
# Whisper's stock hallucinations on silence.
_JUNK = {"you", "thank you.", "thanks for watching!", "thank you for watching.", "bye.", "."}


def clean(text: str) -> str:
    t = " ".join((text or "").split())
    if t.lower() in _JUNK:
        return ""
    t = _FILLERS.sub("", t).strip()
    for pat, rep in _COMMANDS:
        t = pat.sub(rep, t)
    t = re.sub(r"[ \t]+\n", "\n", t)
    t = re.sub(r"\n[ \t]+", "\n", t)
    t = re.sub(r" +([,.?!])", r"\1", t)
    if t and t[0].islower() and not t.startswith(("http", "www")):
        t = t[0].upper() + t[1:]
    return t.strip(" ")


def type_into_focused_app(text: str) -> bool:
    """Paste text at the cursor of the app in front. A trailing space lets the next dictation follow on."""
    from . import textactions

    if not text:
        return False
    out = text if text.endswith(("\n", " ")) else text + " "
    cliphistory.ignore(out, seconds=3)
    return textactions.paste_back(0, out)
