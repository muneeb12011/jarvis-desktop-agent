"""
"Zuvo" must not be misheard: the ways speech-to-text writes the name, in English letters and in Urdu script.

Speech engines don't know the word "Zuvo". English Whisper writes it "Zoovo", "Zubo", "Suvo", "Zu vo"...; Urdu
Whisper writes "زوو", "ذوو", "زُوو"...; Gemini sometimes writes "Juvo" or "Zuvu". So the name is fixed in three places:

1. Hints (voice.py): every engine is told the name and its spelling, in both scripts, and the name is always the
   first of the "Words I use" so it survives the 30-word hint limit.
2. canonical(): the transcript's opening name (alone, or after hey/hi/ok/ارے/سنو...) is rewritten to "Zuvo",
   so the HUD's wake word, "Zuvo stop" and the request text all see one spelling. Only at the start: "the zoo
   was closed" or a dictated sentence is never touched (dictation is not passed through at all).
3. aliases(): the HUD's wake-word list = these spellings + JARVIS_WAKE_ALIASES (sent in the hello message).

Fuzzy rule for spellings not in the list: one or two words at the start that, after folding similar sounds
(z/s/j/zh -> z, v/w/b/bh -> v, u/oo/o/ou/oh -> o), read exactly "zovo". "Subah" (morning, folds to "zova"), "so",
"zoo" and "Java" stay as they are.

Flag: JARVIS_WAKE_FIX=on (default) | off (transcripts pass unchanged; hints stay).
"""

from __future__ import annotations

import re
import unicodedata

from . import config

LATIN = [
    "zuvo", "zoovo", "zuvoh", "zuvu", "zuvo's", "zubo", "zuvoo", "zoovoo", "suvo", "zu vo", "zoo vo", "zoo-vo",
    "zu-vo", "zovo", "zuvva", "zuva", "zoova", "zooba", "zubu", "juvo", "jubo", "zuwo", "zoowo", "zubho", "soovo",
    "zhuvo", "zuvow", "zoovoh",
]
URDU = ["زوو", "زووو", "زیوو", "ذوو", "زُوو", "زوُو", "زووہ", "زوو۔", "ژوو", "زوبو", "ذوبو", "زووُ"]
GREETINGS = r"hey|hi|ok|okay|yo|hello|oye|arey|are|ارے|اے|سنو|ہیلو|اوئے"

_FOLD = [
    (r"zh|dh|j|s|z|x", "z"),
    (r"bh|vh|v|w|b", "v"),
    (r"oo|ou|ow|oh|uu|u|o", "o"),
    (r"aa|ah|a", "a"),
]
_PUNCT = re.compile(r"[\s\-'’.,!?،۔]+")


def _fold(word: str) -> str:
    w = unicodedata.normalize("NFKC", word).lower()
    w = re.sub(r"[^a-z]", "", w)
    for pat, rep in _FOLD:
        w = re.sub(pat, rep, w)
    return re.sub(r"(.)\1+", r"\1", w)  # zzoovvo -> zovo


def _strip_marks(text: str) -> str:
    """Urdu with its short-vowel marks removed (زُوو -> زوو) and a trailing full stop dropped."""
    return "".join(ch for ch in unicodedata.normalize("NFD", text) if not unicodedata.combining(ch)).rstrip("۔.")


_URDU_SET = {_strip_marks(u) for u in URDU}
_LATIN_SET = {_PUNCT.sub("", s.lower()) for s in LATIN}


def is_name(phrase: str) -> bool:
    """Is this one or two words a way of writing 'Zuvo'?"""
    p = phrase.strip()
    if not p:
        return False
    if _strip_marks(_PUNCT.sub("", p)) in _URDU_SET:
        return True
    flat = _PUNCT.sub("", p.lower())
    if flat.endswith("s") and flat[:-1] in _LATIN_SET:  # "Zuvo's"
        return True
    if flat in _LATIN_SET or flat == config.ASSISTANT_NAME.lower():
        return True
    return _fold(flat) == "zovo" and len(flat) <= 8


_HEAD = re.compile(rf"^(\W*)((?:(?:{GREETINGS})[\s,!.،]+)?)", re.I)
_WORD = re.compile(r"[^\s,!?.،۔]+")


def canonical(text: str, name: str | None = None) -> str:
    """'Hey Zoovo, open Chrome' -> 'Hey Zuvo, open Chrome'. Only the name at the very start is touched."""
    if not text or not on():
        return text
    name = name or config.ASSISTANT_NAME or "Zuvo"
    if name.lower() != "zuvo":
        return text  # these spellings are for "Zuvo"; another name (JARVIS_NAME) is left to its own aliases
    m = _HEAD.match(text)
    lead, greet = m.group(1), m.group(2)
    rest = text[m.end():]
    words = list(_WORD.finditer(rest))
    if not words:
        return text
    # One word ("Zoovo"), or two ("Zu vo", "zoo vo") when they belong together.
    for n in (2, 1):
        if len(words) < n:
            continue
        span_end = words[n - 1].end()
        if n == 2 and not re.fullmatch(r"[\s\-]+", rest[words[0].end():words[1].start()]):
            continue
        phrase = rest[: span_end]
        if is_name(phrase):
            if phrase.strip() == name:
                return text
            poss = "'s" if re.search(r"['’]s$", phrase.strip(), re.I) else ""
            return f"{lead}{greet}{name}{poss}{rest[span_end:]}"
    return text


def on() -> bool:
    return (config._get("JARVIS_WAKE_FIX", "on") or "on").strip().lower() not in ("off", "0", "false", "no")


def aliases() -> list[str]:
    """The HUD's extra wake words: the known spellings plus your own (JARVIS_WAKE_ALIASES)."""
    out: list[str] = []
    for a in [*config.WAKE_ALIASES, *LATIN, *URDU]:
        if a and a not in out:
            out.append(a)
    return out


def hint() -> str:
    """What every speech engine is told about the name."""
    n = config.ASSISTANT_NAME or "Zuvo"
    if n.lower() != "zuvo":
        return f"The assistant is called {n}."
    return "The assistant is called Zuvo (Z-U-V-O, sounds like zoo-voh; in Urdu script زوو). Always write it as Zuvo."
