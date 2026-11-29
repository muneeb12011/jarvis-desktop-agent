"""Checks drafted personal messages in code (the prompt rules alone weren't enough on the PC, 2026-11-29).

A reply that shows message drafts ("Hi Abhijit, ...") is checked here before the user sees it: no filler, no
"let's connect"-style ending instead of an ask, one clear question, not too long, and no two drafts opening the
same way. If a draft breaks a rule the agent is asked once to rewrite them (agent.py), with the reasons.
"""

from __future__ import annotations

import re

# Quoted drafts: "Hi Name, ..." inside straight or curly quotes.
_QUOTED = re.compile(r"[\"“]((?:hi|hey|hello|dear|salam|assalam)\b[^\"”]{20,900})[\"”]", re.I)

FILLER = re.compile(
    r"came across your profile|hope (you'?re|you are) (doing )?(well|great|good)|hope you'?re having a great|"
    r"i'?d love to connect|would love to (stay )?connect(ed)?|let'?s connect|always great to connect|"
    r"great to connect|happy to connect|stay connected|keep in touch|expand my network|grow my network|"
    r"i wanted to reach out|just reaching out|i'?m reaching out to|i noticed your profile|impressive profile",
    re.I,
)
# Saying something was sent or attached when nothing was (the PC log, 2026-11-29: "Sent my CV over to Usama").
FALSE_SENT = re.compile(
    r"\b(i('ve| have)? (just |already )?(sent|attached|shared|emailed|forwarded|dm'?ed|submitted|uploaded)|"
    r"(sent|attached|shared|emailed|forwarded|submitted|uploaded) (you |over |across )?(my|the) (cv|resume|résumé|portfolio|application|proposal)|"
    r"(my|the) (cv|resume|résumé|portfolio) is attached|please find (my |the )?(cv|resume|attached)|"
    r"i('ve| have)? (already )?applied)\b",
    re.I,
)
_CONNECT_END = re.compile(r"\b(connect|connected|network|in touch)\b", re.I)
_SENTENCE = re.compile(r"[^.?!]+[.?!]+|[^.?!]+$")
_GREETING = re.compile(r"^\s*(hi|hey|hello|dear|salam|assalam)\s+[^,]{1,40},\s*", re.I)


def drafts(text: str) -> list[str]:
    """The quoted message drafts in a reply, in order."""
    return [m.group(1).strip() for m in _QUOTED.finditer(text or "")]


def _opening(msg: str) -> str:
    """The first two words after the greeting and name: 'noticed you're', 'saw your'."""
    words = re.findall(r"[a-z']+", _GREETING.sub("", msg).lower())
    return " ".join(words[:2])


def problems(msg: str) -> list[str]:
    out: list[str] = []
    f = FILLER.search(msg)
    if f:
        out.append(f'filler "{f.group(0)}"')
    sent = FALSE_SENT.search(msg)
    if sent:
        out.append(f'says "{sent.group(0)}" but nothing was sent or attached; offer it instead ("happy to send my CV") '
                   "or put the portfolio link in the message")
    parts = [s.strip() for s in _SENTENCE.findall(msg) if s.strip()]
    if "?" not in msg:
        out.append("no clear question to answer")
    elif parts and not parts[-1].endswith("?") and _CONNECT_END.search(parts[-1]):
        out.append("ends with a 'connect' line instead of the question")
    if len(parts) > 5 or len(msg) > 600:
        out.append("too long (keep it to 2-4 short sentences)")
    return out


def review(text: str) -> str:
    """'' when the drafts in this reply are fine (or there are none); otherwise what to fix, for the model."""
    found = drafts(text)
    if not found:
        return ""
    notes: list[str] = []
    for n, msg in enumerate(found, 1):
        p = problems(msg)
        if p:
            notes.append(f"draft {n}: " + ", ".join(p))
    openings = [_opening(m) for m in found]
    seen: dict[str, int] = {}
    for n, op in enumerate(openings, 1):
        if op and op in seen:
            notes.append(f'drafts {seen[op]} and {n} open the same way ("{op}...")')
        seen.setdefault(op, n)
    return "; ".join(notes)


def rewrite_note(issues: str) -> str:
    return (
        f"[Checked in code, the message drafts break the rules: {issues}. Rewrite every draft: start from something "
        "specific in THAT person's headline (their role and company), say in one line what the user offers that "
        "fits it, and END with one direct question they can answer (e.g. \"Are you hiring senior Node.js engineers "
        "at X right now?\"). No 'connect' lines, no filler, 2-4 sentences, each draft opening differently. Reply "
        "with the drafts in quotes as before, and no notes about this check.]"
    )
