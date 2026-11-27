"""
Who the user is: the profile the setup wizard asks for and every prompt uses.

Name, city and how to address them stay where they always were (config, .env, settings) so nothing that already
reads them changes. Everything else lives here, as one JSON value in memory.db (it survives updates and is
editable from Settings > About you, or by just telling Zuvo):

  role     who they are ("Founder of a small agency", "Final-year CS student")
  work     what they are working on right now
  stack    tools, languages and apps they use every day
  focus    what they want Zuvo to help with most (chips from FOCUS, or their own words)
  tone     how Zuvo should talk to them (one of TONES)
  about    anything else Zuvo should always keep in mind

The agent gets prompt_block() on every call. Talk reads the config mirror (sync_config).
"""

from __future__ import annotations

import json
import re
import time

from . import config, memory

_KV = "profile"

# Field -> max length. Lists are capped per item and in count.
_TEXT = {"role": 120, "work": 400, "about": 600}
_LIST_ITEM = 40
_LIST_MAX = 20

TONES = {
    "friendly": "Warm and relaxed, like a colleague who knows them well.",
    "professional": "Polite and businesslike. No jokes, no slang.",
    "brief": "As few words as possible. Results first, no small talk.",
    "playful": "Light, dry humour and a bit of banter, but never at the cost of getting the job done.",
}
DEFAULT_TONE = "friendly"

# Suggestions the wizard shows as chips. The user can add their own.
FOCUS = [
    "Coding",
    "Lead generation",
    "Outreach and DMs",
    "Social media",
    "Email",
    "Research",
    "Writing",
    "Meetings and notes",
    "Organising files",
    "Studying",
    "Design",
    "Admin and bookkeeping",
]
STACK_SUGGESTIONS = [
    "Python",
    "JavaScript",
    "TypeScript",
    "React",
    "Node.js",
    "Next.js",
    "Java",
    "C#",
    "Go",
    "SQL",
    "VS Code",
    "Git and GitHub",
    "Docker",
    "Figma",
    "Excel",
    "Google Workspace",
    "Notion",
    "Slack",
    "WhatsApp",
    "LinkedIn",
    "Facebook",
    "Instagram",
    "Canva",
    "WordPress",
    "Shopify",
]

_ROLE_SUGGESTIONS = [
    "Software developer",
    "Founder",
    "Freelancer",
    "Agency owner",
    "Student",
    "Designer",
    "Marketer",
    "Sales",
    "Content creator",
]


def _clean_text(value, limit: int) -> str:
    text = re.sub(r"\s+", " ", str(value or "")).strip()
    return text[:limit].rstrip()


def _clean_list(value) -> list[str]:
    if isinstance(value, str):
        value = re.split(r"[,\n;]+", value)
    out: list[str] = []
    seen: set[str] = set()
    for item in value or []:
        t = _clean_text(item, _LIST_ITEM)
        if t and t.lower() not in seen:
            seen.add(t.lower())
            out.append(t)
        if len(out) >= _LIST_MAX:
            break
    return out


def _empty() -> dict:
    return {"role": "", "work": "", "stack": [], "focus": [], "tone": DEFAULT_TONE, "about": "", "updated": 0}


def get() -> dict:
    """The stored profile, always with every field present."""
    out = _empty()
    try:
        raw = json.loads(memory.kv_get(_KV, "{}") or "{}")
    except (json.JSONDecodeError, TypeError):
        raw = {}
    if isinstance(raw, dict):
        for k in _TEXT:
            out[k] = _clean_text(raw.get(k, ""), _TEXT[k])
        out["stack"] = _clean_list(raw.get("stack"))
        out["focus"] = _clean_list(raw.get("focus"))
        tone = str(raw.get("tone") or "").strip().lower()
        out["tone"] = tone if tone in TONES else DEFAULT_TONE
        out["updated"] = raw.get("updated") or 0
    return out


def update(values: dict, merge_lists: bool = False) -> dict:
    """Change some fields. Unknown keys are ignored. With merge_lists, stack and focus are added to, not replaced.
    An explicit empty string or empty list clears a field. Returns the new profile."""
    cur = get()
    changed = False
    for k, limit in _TEXT.items():
        if k in values and values[k] is not None:
            cur[k] = _clean_text(values[k], limit)
            changed = True
    for k in ("stack", "focus"):
        if k in values and values[k] is not None:
            new = _clean_list(values[k])
            cur[k] = _clean_list(cur[k] + new) if merge_lists else new
            changed = True
    if values.get("tone"):
        tone = str(values["tone"]).strip().lower()
        if tone in TONES:
            cur["tone"] = tone
            changed = True
    if changed:
        cur["updated"] = int(time.time())
        memory.kv_set(_KV, json.dumps(cur, ensure_ascii=False))
        sync_config(cur)
    return cur


def sync_config(p: dict | None = None) -> None:
    """Mirror the profile onto config (USER_ROLE, USER_STACK, USER_WORK, USER_ABOUT) for code that reads it there,
    such as Talk's persona."""
    try:
        p = p or get()
    except Exception:  # no database yet (first start, tests): leave config as it is
        return
    config.USER_ROLE = p["role"]
    config.USER_STACK = ", ".join(p["stack"])
    config.USER_WORK = p["work"]
    about = p["about"]
    if p["focus"]:
        about = (about + " " if about else "") + "Wants help most with " + _join(p["focus"]).lower() + "."
    config.USER_ABOUT = about


def remove_from(field: str, items) -> dict:
    """Take items out of stack or focus (case-insensitive)."""
    if field not in ("stack", "focus"):
        return get()
    drop = {i.lower() for i in _clean_list(items)}
    cur = get()
    return update({field: [i for i in cur[field] if i.lower() not in drop]})


def public() -> dict:
    """What the HUD shows and edits: the profile, the identity fields that live in config, and the choices."""
    p = get()
    return {
        **p,
        "name": config.USER_NAME,
        "call_me": config.USER_TITLE,
        "city": config.HOME_CITY,
        "tones": [{"id": k, "label": k.capitalize(), "hint": v} for k, v in TONES.items()],
        "focus_suggestions": FOCUS,
        "stack_suggestions": STACK_SUGGESTIONS,
        "role_suggestions": _ROLE_SUGGESTIONS,
    }


def is_empty() -> bool:
    p = get()
    return not (p["role"] or p["work"] or p["stack"] or p["focus"] or p["about"])


def missing() -> list[str]:
    """The things Zuvo still doesn't know, in the order worth asking about."""
    p = get()
    out = []
    if not config.USER_NAME:
        out.append("their name")
    if not p["role"]:
        out.append("what they do")
    if not p["work"]:
        out.append("what they're working on")
    if not p["stack"]:
        out.append("the tools and apps they use")
    return out


def summary_line() -> str:
    """One plain sentence about the user, e.g. for Talk and for drafting messages in their voice."""
    p = get()
    bits = []
    name = config.USER_NAME
    if p["role"]:
        bits.append(f"{name or 'They'} {'is' if name else 'are'} {_article(p['role'])}")
    if p["work"]:
        bits.append(f"currently working on {p['work'].rstrip('.')}")
    if p["stack"]:
        bits.append("using " + _join(p["stack"][:8]))
    if not bits:
        return ""
    s = ", ".join(bits)
    return s[0].upper() + s[1:] + "."


def _article(role: str) -> str:
    low = role.lower()
    if low.startswith(("a ", "an ", "the ", "my ", "i ")) or not role[0].isalpha():
        return role
    if re.match(r"(founder|owner|ceo|cto|head|lead|co-?founder)\b", low) and " of " in low:
        return role
    return ("an " if low[0] in "aeiou" else "a ") + role


def _join(items: list[str]) -> str:
    if len(items) <= 1:
        return "".join(items)
    return ", ".join(items[:-1]) + " and " + items[-1]


def prompt_block() -> str:
    """The ABOUT THE USER part of the agent's system prompt."""
    p = get()
    lines: list[str] = []
    if config.USER_NAME:
        lines.append(f"- Name: {config.USER_NAME}")
    if config.USER_TITLE:
        lines.append(f'- Wants to be called: "{config.USER_TITLE}"')
    if config.HOME_CITY:
        lines.append(f"- Home city: {config.HOME_CITY}")
    if p["role"]:
        lines.append(f"- Who they are: {p['role']}")
    if p["work"]:
        lines.append(f"- Working on: {p['work']}")
    if p["stack"]:
        lines.append(f"- Their stack and everyday apps: {', '.join(p['stack'])}")
    if p["focus"]:
        lines.append(f"- Wants your help most with: {', '.join(p['focus'])}")
    if p["about"]:
        lines.append(f"- Also keep in mind: {p['about']}")
    lines.append(f"- Tone they prefer: {p['tone']}. {TONES[p['tone']]}")

    use = [
        "Use this quietly, the way a good assistant who knows them would. Don't recite it back.",
        '"My project", "the app", "my site" means what they are working on, unless they say otherwise.',
        "For code, commands and examples, default to their stack. Open their apps, not generic ones.",
        "When writing outreach, comments or emails for them, write as them: their role and their work. "
        "Never invent achievements, prices or clients they didn't give you.",
        "If they tell you something that changes this (new job, new project, new tool, a new name to use), "
        "call update_profile.",
    ]
    gaps = missing()
    if gaps:
        use.append(
            "You don't yet know "
            + _join(gaps)
            + ". If it comes up naturally, ask about ONE of these in a few words and save the answer with "
            "update_profile. Never interrupt a task to ask."
        )
    return "ABOUT THE USER\n" + "\n".join(lines) + "\n" + "\n".join(f"- {u}" for u in use)


sync_config()
