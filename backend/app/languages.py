"""
Urdu and English together.

Pakistani speech mixes the two inside one sentence, so the assistant has to hear both, answer in kind, and be
spoken aloud by a voice that can pronounce each part. Three small pieces live here:

  - split_by_script(): cuts a sentence into Urdu runs (Arabic script) and English runs (Latin script), so each
    run can be spoken by its own voice.
  - rules(): the instruction added to the model's prompt so it answers in the language the person used.
  - has_urdu(): a cheap check.

Urdu is written in Urdu script wherever it will be spoken, because a Latin-letter "Roman Urdu" sentence read by an
English voice is unintelligible. Anything the person must type or read back exactly (file names, paths,
commands) stays as it is.
"""

from __future__ import annotations

import re

from . import config

# Arabic, Arabic Supplement, Arabic Presentation Forms A and B: everything Urdu is written with.
_URDU = re.compile(r"[\u0600-\u06FF\u0750-\u077F\uFB50-\uFDFF\uFE70-\uFEFF]")
_LATIN = re.compile(r"[A-Za-z]")


def has_urdu(text: str) -> bool:
    return bool(_URDU.search(text or ""))


def split_by_script(text: str) -> list[tuple[str, str]]:
    """[("ur", "ہاں جی، ہو گیا۔"), ("en", " Chrome "), ("ur", "کھل گیا ہے۔")]

    Spaces, digits and punctuation stay with the run they sit in, so numbers inside an Urdu sentence are read
    in Urdu and a full stop stays with its sentence.
    """
    runs: list[list[str]] = []  # [script, text]
    pending = ""  # neutral characters seen before the first letter
    for ch in text or "":
        script = "ur" if _URDU.match(ch) else "en" if _LATIN.match(ch) else None
        if script is None:
            if runs:
                runs[-1][1] += ch
            else:
                pending += ch
        elif runs and runs[-1][0] == script:
            runs[-1][1] += ch
        else:
            runs.append([script, pending + ch])
            pending = ""
    if not runs and pending.strip():
        runs.append(["en", pending])
    return [(s, t) for s, t in runs if t.strip()]


def rules(spoken: bool) -> str:
    """The language instruction for the system prompt. Empty when only English is in use and nothing needs saying."""
    from . import standing_prefs

    pure = (" Write only the reply itself: never your private reasoning, plans or notes, and never words in "
            "another language or script (no Chinese, Hindi or other scripts).")
    if standing_prefs.english_only():
        return ("LANGUAGE: The user asked you to talk in English. Reply only in English, even when they write or "
                "speak Urdu or Roman Urdu." + pure + "\n\n")
    if config.LANGUAGE == "en":
        return (
            "LANGUAGE: If the user speaks or writes Urdu (in Urdu script or in Roman letters), answer in Urdu the "
            "same way, keeping English for technical words, app and file names." + pure + "\n\n"
        )
    where = (
        "Your reply is read aloud by an Urdu voice, so write every Urdu word in Urdu script, never in Roman letters."
        if spoken
        else "If they typed Roman Urdu (like 'folder bana do'), you may answer in Roman Urdu; otherwise use Urdu script."
    )
    only = " Reply in Urdu unless they switch to English." if config.LANGUAGE == "ur" else ""
    return (
        "LANGUAGE: The user speaks Urdu and English mixed, the way people in Pakistan do. Answer in the language "
        "they just used: Urdu when they speak Urdu, English when they speak English, a natural mix when they mix."
        f"{only} {where} Keep English for technical words, app and file names, numbers and anything they said in "
        "English, the way a friendly Pakistani colleague talks: 'ہاں جی، ہو گیا۔ Chrome کھل گیا ہے۔' File names, "
        "paths, commands and tool arguments are always exact and never translated." + pure + "\n\n"
    )
