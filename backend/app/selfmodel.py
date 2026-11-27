"""
What the assistant knows about itself, from facts rather than guesses.

Two uses:
  - brief(): a few live lines added to every model call, so it knows which brain it is running on, whether it is
    allowed to act without asking, what it has just done in this request, and what it cannot do. That is what
    stops it from claiming abilities it lacks or describing actions it never took.
  - describe(): the longer answer to "what are you / what can you do / what did you just do / why was that slow"
    (the about_me tool).

Everything is read from the running agent. Nothing here changes behaviour except what the model is told.
"""

from __future__ import annotations

import time
from pathlib import Path
from typing import Any

from . import autonomy, config, perf

VERSION = "3.3.0"
BUILD_FILE = (
    Path(__file__).resolve().parents[1] / "BUILD.txt"
)  # written by the update, so you can tell what is installed
_started = time.time()
_bound: Any = None

# Things that are true of this program today. Keep this list short and honest; the model repeats it.
LIMITS = (
    "You see the screen only when you take a screenshot, and hear the user only while the microphone is on.",
    "Shell commands and typed text cannot be undone automatically; file tools can.",
    "Other AI tools' states are read from their window text, so say 'looks like'.",
    "In Talk you only talk. Anything that needs the computer is handed to Work as a task.",
    "Lead tools write drafts only; you never send messages for the user.",
)


def build_id() -> str:
    try:
        return BUILD_FILE.read_text(encoding="utf-8").strip() or "unknown"
    except OSError:
        return "unknown"


def bind(agent: Any) -> None:
    """The main agent registers itself so the about_me tool can look at it."""
    global _bound
    _bound = agent


def bound() -> Any:
    return _bound


def _brain_line(agent: Any) -> str:
    try:
        live = next((b for b in agent.brain.status() if b["configured"] and not b["benched_for"]), None)
    except Exception:
        live = None
    return f"{live['label']} ({live['model']})" if live else "no model reachable right now"


def _actions(agent: Any, limit: int = 8) -> str:
    acts = list(getattr(agent, "run_actions", []) or [])[-limit:]
    return ", ".join(f"{n}{'' if ok else ' (failed)'}" for n, ok in acts) or "nothing yet"


def brief(agent: Any) -> str:
    """A compact block for the system prompt. Kept under ~120 words because it is sent on every step."""
    free = "acting without asking (the user switched it on)" if autonomy.active() else "asking before changes"
    groups = ", ".join(sorted(getattr(agent, "enabled_groups", ()) or [])) or "core only"
    lines = [
        "ABOUT YOU (live; trust this over your own guesses)",
        f"- You are {config.ASSISTANT_NAME} {VERSION}, thinking with {_brain_line(agent)}; {free}.",
        f"- Tools switched on now: {groups}. Done so far in this request: {_actions(agent)}.",
        "- Limits: " + " ".join(LIMITS),
        "- If asked about yourself, answer from this or call about_me. Never claim a capability that is not here, "
        "and never describe an action that a tool result did not confirm.",
    ]
    return "\n" + "\n".join(lines) + "\n"


def describe(agent: Any | None = None) -> str:
    agent = agent or _bound
    if agent is None:
        return f"{config.ASSISTANT_NAME} {VERSION}. I can't look at my own state right now."
    try:
        from . import learning

        lessons = len(learning.all_lessons())
    except Exception:
        lessons = 0
    tools = getattr(agent, "tools", {}) or {}
    mins = int((time.time() - _started) / 60)
    status = getattr(agent, "last_status", "") or "no request yet"
    out = [
        f"I'm {config.ASSISTANT_NAME}, version {VERSION} (build {build_id()}), running on this PC for {mins} minutes.",
        f"Thinking with: {_brain_line(agent)}. Order of fallback: "
        + ", ".join(b["name"] for b in agent.brain.status() if b["configured"]),
        f"Approval: {'acting without asking until told to stop' if autonomy.active() else 'I ask before changes'} "
        f"(approval level {config.CONFIRM_LEVEL}).",
        f"I have {len(tools)} tools; right now these groups are on: "
        + (", ".join(sorted(agent.enabled_groups)) or "core only")
        + ". I switch others on when a request needs them.",
        f"Learned about how you like things: {lessons} rule(s).",
        f"Last request ended: {status}. This request so far: {_actions(agent, 12)}.",
        *([f"Timing of the last request: {perf.last_summary()}"] if perf.last_summary() else []),
        "What I can't do or can't promise:",
        *[f"- {x}" for x in LIMITS],
    ]
    return "\n".join(out)
