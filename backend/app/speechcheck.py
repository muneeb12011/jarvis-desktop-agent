"""Tell real requests apart from garbled speech-to-text output ("PYM JBZ") so noise never interrupts a task."""

from __future__ import annotations

import re

_VOWELLESS_WORDS = {
    "why", "my", "by", "try", "fly", "cry", "shy", "sky", "gym", "hmm", "hm", "shh", "pls", "plz", "thx", "ty",
    "yt", "pc", "tv", "cv", "pdf", "css", "html", "js", "ts", "sql", "brb", "nvm", "idk", "wtf", "lmk", "pr", "ctrl",
    "dm", "vs", "mr", "ms", "dr", "st", "nd", "rd", "th", "www", "jpg", "png", "mp", "gb", "mb", "kb", "km", "kg",
}


_ODD_LATIN = re.compile(r"[ðþæøåłßœđħŋ]", re.I)  # letters neither English nor Roman Urdu uses ("Glóðist ef")


def _repeats(raw: str) -> bool:
    """Whisper's hallucination loop: "who is the sun, who is the sun, who is the sun"."""
    words = re.findall(r"[^\W\d_]+", raw.lower())
    for n in (1, 2, 3, 4):
        grams = [" ".join(words[i:i + n]) for i in range(0, len(words) - n + 1)]
        for g in set(grams):
            if len(g) > 2 and raw.lower().count(g) >= 3 and len(g.split()) * raw.lower().count(g) * 2 >= len(words):
                return True
    return False


def looks_like_noise(text: str) -> bool:
    """True for a short burst of letters that isn't words: what a wake-word or speech model hears in background noise."""
    raw = (text or "").strip()
    if not raw:
        return True
    from . import reply_clean

    if reply_clean.foreign_share(raw) > 0.3:  # Chinese, Hindi, Russian... the user speaks English and Urdu
        return True
    if _ODD_LATIN.search(raw) and len(raw.split()) <= 6:
        return True
    if _repeats(raw):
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
