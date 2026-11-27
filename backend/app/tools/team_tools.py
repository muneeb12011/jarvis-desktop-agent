"""
Tools for teams: several agents working on one big task at the same time (see app/team.py).
"""

from __future__ import annotations

import time

from . import ToolResult, tool


@tool(
    "start_team",
    "Split a BIG task into parts and have several agents work on them AT THE SAME TIME, then combine their "
    "results into one answer. Use for tasks with several independent pieces: research a few options and compare "
    "them, gather information from several sources, check several folders or sites, prepare several drafts, or "
    "'research X then write Y'. Also when the user says 'use more agents', 'in parallel', 'split it up', "
    "'team'. Don't use it for one quick action or a single screen task. Optionally pass your own split as "
    "`parts` (2-5); otherwise Zuvo plans it. The user is told when the team finishes.",
    {
        "goal": {"type": "string", "description": "The whole task, complete and self-contained"},
        "title": {"type": "string", "description": "3-6 word label shown in the HUD"},
        "parts": {
            "type": "array",
            "description": "Optional split. Each part must make sense on its own.",
            "items": {
                "type": "object",
                "properties": {
                    "id": {"type": "string", "description": "short id like 'a'"},
                    "title": {"type": "string"},
                    "task": {"type": "string", "description": "complete instructions for this part"},
                    "screen": {"type": "boolean", "description": "true only if it must use mouse/keyboard"},
                    "after": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "ids of parts whose results this part needs",
                    },
                },
                "required": ["task"],
            },
        },
    },
    ["goal"],
    category="jobs",
)
def start_team(goal: str, title: str = "", parts: list | None = None) -> ToolResult:
    return ToolResult(
        "Starting a team of agents.",
        ui={"type": "start_team", "goal": goal, "title": title, "parts": parts if isinstance(parts, list) else None},
    )


def _describe(t: dict) -> str:
    age = int(time.time() - t["started"])
    lines = [f"Team [{t['id']}] \"{t['title']}\": {t['status']} ({age // 60} min)"]
    for a in t["agents"]:
        state = a["status"]
        if a["status"] == "running":
            if a["waiting"]:
                state = "waiting for the user's approval"
            elif a["screen_wait"]:
                state = f"waiting for the screen ({a['screen_wait']} has it)"
            elif a["step"]:
                state = f"running, now: {a['step']} ({a['steps']} steps)"
        after = f", after {', '.join(a['after'])}" if a["after"] else ""
        line = f"  - [{a['id']}] {a['title']}{' (screen)' if a['screen'] else ''}{after}: {state}"
        if a["result"] and a["status"] != "running":
            line += f"\n    result: {a['result'][:300]}"
        lines.append(line)
    if t["result"]:
        lines.append(f"  Combined result: {t['result'][:1500]}")
    return "\n".join(lines)


@tool(
    "team_status",
    "What each team of parallel agents is doing: every agent's part, its current step, whether it is waiting "
    "for the screen or the user's approval, and the results. Pass an id for one team, or nothing for all.",
    {"id": {"type": "string"}},
    category="jobs",
)
def team_status(id: str = "") -> str:  # noqa: A002
    from .. import team

    mgr = team.MANAGER
    items = mgr.list() if mgr else []
    if id.strip():
        items = [t for t in items if t["id"] == id.strip()]
    if not items:
        return "No teams." if not id.strip() else f"I don't have a team with id '{id}'."
    return "\n".join(_describe(t) for t in items[:6])


@tool("cancel_team", "Stop a team of parallel agents (all of its agents) by id.", {"id": {"type": "string"}}, ["id"],
      category="jobs")
def cancel_team(id: str) -> ToolResult:  # noqa: A002
    return ToolResult(f"Cancelling team {id}.", ui={"type": "cancel_team", "id": id})
