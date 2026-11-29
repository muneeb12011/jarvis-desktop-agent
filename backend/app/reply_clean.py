"""
Keep what the user sees pure: no leaked model thinking, no stray foreign-script tokens, and a check that the
reply is in a language the user speaks (English, or Urdu / Roman Urdu).

Seen on the real PC (2026-11-28, Gemini): a text part that began with "吉thought" and then the model's whole
private plan, with the real answer glued on after the last full stop ("...press Enter.I see the Chrome window
now"); single stray tokens like "श्रेष्ठ" or "Sterling," between steps; and a reply in Chinese.
"""

from __future__ import annotations

import os
import re

# Latin (with accents), Arabic-script (Urdu), digits, punctuation, emoji are fine. These scripts are not.
_FOREIGN = re.compile(
    r"[Ѐ-ӿͰ-Ͽऀ-෿฀-໿ᄀ-ᇿ぀-ヿ㐀-䶿一-鿿"
    r"가-힯֐-׿Ⴀ-ჿ]"
)
_LETTER = re.compile(r"[^\W\d_]")
_THOUGHT_HEAD = re.compile(r"^\s*\S{0,3}\s*(thought|thinking|thoughts)\s*[:\n]", re.I)
_GLUE = re.compile(r"[.!?)](?=[A-Z][a-z' ])")  # "Enter.I see" - the answer glued straight after the plan
_PLAN_LINE = re.compile(r"^\s*(plan:|wait,|actually,|let'?s do that|\d+\.\s|the user\b|i should\b|i will\b|maybe\b)", re.I)


def foreign_share(text: str) -> float:
    letters = _LETTER.findall(text or "")
    if not letters:
        return 0.0
    return sum(1 for ch in letters if _FOREIGN.match(ch)) / len(letters)


def wrong_language(text: str) -> bool:
    """Mostly in a script the user doesn't use (Chinese, Hindi, Russian...)."""
    if os.environ.get("JARVIS_INTEL", "on") == "off":
        return False
    return foreign_share(text) > 0.3


def _drop_thought(text: str) -> str:
    if not _THOUGHT_HEAD.match(text):
        return text
    body = _THOUGHT_HEAD.sub("", text, count=1)
    glued = list(_GLUE.finditer(body))
    if glued:
        return body[glued[-1].end():].strip()
    paras = [p.strip() for p in re.split(r"\n\s*\n", body) if p.strip()]
    keep = [p for p in paras if not _PLAN_LINE.match(p)]
    return (keep[-1] if keep else "").strip()


def clean(text: str) -> str:
    """The reply as the user should see it."""
    if not text or os.environ.get("JARVIS_INTEL", "on") == "off":
        return text
    out = _drop_thought(text)
    # Lines that are only a stray foreign-script token ("श्रेष्ठ", "吉").
    lines = [ln for ln in out.splitlines() if not (ln.strip() and foreign_share(ln) > 0.5 and len(ln.split()) <= 2)]
    out = "\n".join(lines)
    out = re.sub(r"^[\s　]*" + _FOREIGN.pattern + r"+\s*", "", out)  # a stray character at the very start
    return out.strip()


def clean_narration(text: str) -> str:
    """Between-step remarks: drop them entirely when they're leaked thinking or junk."""
    t = clean(text)
    if not t or wrong_language(t) or len(_LETTER.findall(t)) < 3:
        return ""
    return t
