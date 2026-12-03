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


def speech_runs(text: str) -> list[tuple[str, str]]:
    """Runs to speak, each with the voice for its script. A short English bit inside an Urdu sentence (an app name,
    "OK", "email") is read by the Urdu voice too, so an Urdu reply sounds like one Urdu speaker instead of jumping
    to an English voice for one word. Longer English stays with the English voice."""
    runs = split_by_script(text)
    if not any(s == "ur" for s, _ in runs):
        return runs
    out: list[list[str]] = []
    for script, part in runs:
        if script == "en" and len(re.findall(r"[A-Za-z0-9]+", part)) <= 3:
            script = "ur"
        if out and out[-1][0] == script:
            out[-1][1] += part
        else:
            out.append([script, part])
    return [(s, t) for s, t in out]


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
    if config.LANGUAGE == "ur":
        # Urdu mode: real Urdu, not English with an Urdu word or two. Before, the rule asked for "a natural mix" and
        # kept English for "anything they said in English", so most replies came out mostly English and were read
        # by the English voice.
        return (
            "LANGUAGE: The user chose Urdu. Reply in proper, natural Urdu (اردو) written in Urdu script, the way an "
            "educated Pakistani speaks it, even when their message has English words in it. Use everyday Urdu words "
            "(شکریہ، ضرور، ابھی، ہو گیا، کھول دیا، بھیج دیا، فائل، فولڈر) instead of English ones, and Urdu, not Hindi, "
            "vocabulary (شکریہ not dhanyavaad). Never write Urdu in Roman letters: your reply is read aloud by an Urdu "
            "voice, and Roman letters are read by the English voice. Leave in Latin letters only names that have no "
            "Urdu form: app and website names, file names, paths, commands, email addresses and code. Example: "
            "'جی، ہو گیا۔ Chrome کھل گیا ہے اور فائل ڈیسک ٹاپ پر محفوظ کر دی ہے۔' Numbers may stay as digits. If they "
            "clearly switch to English and ask for English, answer in English. File names, paths, commands and tool "
            "arguments are always exact and never translated." + pure + "\n\n"
        )
    where = (
        "Your reply is read aloud by an Urdu voice, so write every Urdu word in Urdu script, never in Roman letters."
        if spoken
        else "If they typed Roman Urdu (like 'folder bana do'), you may answer in Roman Urdu; otherwise use Urdu script."
    )
    return (
        "LANGUAGE: The user speaks Urdu and English mixed, the way people in Pakistan do. Answer in the language "
        "they just used: Urdu when they speak Urdu, English when they speak English, a natural mix when they mix."
        f" {where} Keep English for technical words, app and file names, numbers and anything they said in "
        "English, the way a friendly Pakistani colleague talks: 'ہاں جی، ہو گیا۔ Chrome کھل گیا ہے۔' File names, "
        "paths, commands and tool arguments are always exact and never translated." + pure + "\n\n"
    )


