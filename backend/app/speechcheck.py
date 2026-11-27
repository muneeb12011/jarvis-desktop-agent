"""Tell real requests apart from garbled speech-to-text output ("PYM JBZ") so noise never interrupts a task."""

from __future__ import annotations

import re

_VOWELLESS_WORDS = {
    "why", "my", "by", "try", "fly", "cry", "shy", "sky", "gym", "hmm", "hm", "shh", "pls", "plz", "thx", "ty",
    "yt", "pc", "tv", "cv", "pdf", "css", "html", "js", "ts", "sql", "brb", "nvm", "idk", "wtf", "lmk", "pr", "ctrl",
    "dm", "vs", "mr", "ms", "dr", "st", "nd", "rd", "th", "www", "jpg", "png", "mp", "gb", "mb", "kb", "km", "kg",
}


def looks_like_noise(text: str) -> bool:
    """True for a short burst of letters that isn't words: what a wake-word or speech model hears in background noise."""
    raw = (text or "").strip()
    if not raw:
        return True
    if re.search(r"\d", raw) or len(raw) > 24:
        return False
    tokens = re.findall(r"[^\W\d_]+", raw)
    if not tokens or len(tokens) > 3:
        return not tokens
    if any(ord(ch) > 0x24F for ch in raw):  # Urdu, Arabic, Hindi... script: leave it to the brain
        return False
    junk = [t for t in tokens if t.lower() not in _VOWELLESS_WORDS and not re.search(r"[aeiou]", t, re.I)]
    return len(junk) * 2 >= len(tokens) and all(len(t) <= 5 for t in tokens)
