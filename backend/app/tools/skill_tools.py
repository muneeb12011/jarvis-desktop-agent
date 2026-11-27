"""Skills: 'watch me' (show me once), 'save that as a skill' (instant replay) and running them (skills.py)."""

from __future__ import annotations

from .. import autonomy, skills
from ..recorder import RECORDER
from . import ToolResult, tool


def _values(args: dict) -> tuple[skills.Skill | None, dict]:
    s = skills.find(str(args.get("name", "")))
    if not s:
        return None, {}
    try:
        return s, skills.resolve_params(s, args.get("params") if isinstance(args.get("params"), dict) else {})
    except skills.SkillError:
        return s, {}


def _run_confirm(args: dict):
    s, values = _values(args)
    if s is None:
        return None
    try:
        return skills.approval_reason(s, values)
    except Exception:
        return autonomy.HardConfirm(f"Run the skill '{s.name}'?")


@tool(
    "run_skill",
    "Replay a skill (a task the user taught you) directly, in seconds, without clicking step by step yourself. "
    'params = values for the skill\'s parameters, e.g. {"client": "Ali"}. If it stops partway, the result says '
    "which step and what is left: finish those yourself. start_step continues from a step (after a password step).",
    {
        "name": {"type": "string"},
        "params": {"type": "object", "description": "parameter name -> value"},
        "start_step": {"type": "integer"},
    },
    ["name"],
    category="skills",
    ui_thread=True,
    mutates=True,
    confirm=_run_confirm,
)
def run_skill(name: str, params: dict | None = None, start_step: int = 1) -> ToolResult:
    out = skills.run(name, params if isinstance(params, dict) else {}, int(start_step or 1))
    return ToolResult(out.text, ok=out.ok, ui={"type": "skills_changed"})


@tool(
    "list_skills",
    "List the skills the user taught you (recorded tasks you can replay with run_skill), with their steps.",
    {"name": {"type": "string", "description": "show one skill's steps"}},
    category="skills",
)
def list_skills(name: str = "") -> str:
    if name:
        s = skills.find(name)
        if not s:
            return f"No skill called '{name}'."
        ps = ", ".join(f"{p['name']} (e.g. {p['example']})" for p in s.params) or "none"
        steps = "\n".join(f"{i}. {skills.describe_step(st)}" for i, st in enumerate(s.steps, 1))
        return f"Skill '{s.name}': {s.description}\nParameters: {ps}\nRan {s.runs} times.\nSteps:\n{steps}"
    items = skills.all_skills()
    if not items:
        return "No skills yet. Say 'watch me' and do a task once, or ask me to do something and then say 'save that as a skill'."
    return "Skills:\n" + "\n".join(
        f"- {s.name} ({len(s.steps)} steps{', needs ' + ', '.join(skills.params_in(s)) if s.params else ''}): {s.description}"
        for s in items
    )


@tool(
    "delete_skill",
    "Delete a skill by name.",
    {"name": {"type": "string"}},
    ["name"],
    category="skills",
    mutates=True,
)
def delete_skill(name: str) -> ToolResult:
    ok = skills.delete(name)
    return ToolResult(
        f"Deleted the skill '{name}'." if ok else f"No skill called '{name}'.", ok=ok, ui={"type": "skills_changed"}
    )


@tool(
    "start_recording",
    "Start 'show me once': watch the user do a task themselves so you learn it as a skill. Use for 'watch me', "
    "'let me show you how', 'learn how I do this'. Optional name for the skill. Tell them to press Ctrl+Alt+R "
    "when they're done (or say 'stop watching').",
    {"name": {"type": "string"}, "about": {"type": "string", "description": "what the task is, in their words"}},
    category="skills",
)
def start_recording(name: str = "", about: str = "") -> ToolResult:
    err = RECORDER.start(name, about)
    if err:
        return ToolResult(err, ok=False)
    return ToolResult(
        "Watching now. Do the task the way you normally do; press Ctrl+Alt+R when you're done. "
        "I don't keep anything you type into password boxes.",
        ui={"type": "recording_changed"},
    )


@tool(
    "stop_recording",
    "Stop 'show me once' recording now and learn the skill from it.",
    category="skills",
)
def stop_recording() -> ToolResult:
    if not RECORDER.active:
        return ToolResult("I wasn't recording.", ok=False)
    RECORDER.stop("you asked me to stop")
    return ToolResult("Stopped watching. I'm turning it into a skill now.", ui={"type": "recording_changed"})


@tool(
    "save_last_task_as_skill",
    "Save the task you just finished as a skill, so next time it replays in seconds without you. Use for 'save "
    "that as a skill', 'remember how you did that', 'make that a shortcut'. Optional name and description.",
    {"name": {"type": "string"}, "description": {"type": "string"}},
    category="skills",
    mutates=True,
)
def save_last_task_as_skill(name: str = "", description: str = "") -> ToolResult:
    # The model call that names the skill and finds its parameters needs the brain: main.py's hook does it.
    return ToolResult("Saving...", ui={"type": "save_last_skill", "name": name, "description": description})
