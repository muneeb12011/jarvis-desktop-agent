"""
Working on your own code: index a project folder, find things in it, read exact lines, and make careful edits.

Every edit shows you the diff and asks first (unless you switched on work-without-asking), keeps the file's
line endings, refuses .git and binary files, and is journalled with a backup so "undo that" restores it.
"""

from __future__ import annotations

import datetime as dt

from .. import codebase
from ..codebase import CodeError
from . import ToolResult, tool

_WHERE = {"type": "string", "description": "Project folder (e.g. 'D:/work/shop') or the name of a project indexed before; empty = the last one"}


def _safe(fn):
    def run(*args, **kwargs):
        try:
            return fn(*args, **kwargs)
        except CodeError as e:
            return ToolResult(str(e), ok=False)

    run.__name__ = fn.__name__
    run.__doc__ = fn.__doc__
    return run


@tool(
    "code_overview",
    "Understand a code project/folder: index it (fast, local, cached) and get what it is, languages, layout, "
    "manifests and scripts, tests, entry points and README start. Call this FIRST for any question about or change "
    "to the user's codebase. refresh=true re-reads every file.",
    {"project": _WHERE, "refresh": {"type": "boolean"}},
    category="code",
)
@_safe
def code_overview(project: str = "", refresh: bool = False) -> str:
    return codebase.overview(project, refresh=bool(refresh))


@tool(
    "code_projects",
    "List the code projects Zuvo has indexed (name, folder, files, when).",
    {},
    category="code",
)
def code_projects() -> str:
    data = codebase.projects()
    if not data:
        return "No projects indexed yet. Give me a project folder and I'll index it with code_overview."
    lines = ["Projects I know:"]
    for root, meta in sorted(data.items(), key=lambda kv: -kv[1].get("indexed", 0)):
        when = dt.datetime.fromtimestamp(meta.get("indexed", 0)).strftime("%Y-%m-%d %H:%M")
        lines.append(f"- {meta.get('name')}: {root} ({meta.get('files', 0)} files, indexed {when})")
    return "\n".join(lines)


@tool(
    "code_search",
    "Search a code project's source for text or a regex (like grep, skipping node_modules/venv/build). Matching "
    "function/class names come first, then file:line hits. Use glob to narrow, e.g. '*.py' or 'src/*'.",
    {
        "query": {"type": "string"},
        "project": _WHERE,
        "regex": {"type": "boolean"},
        "glob": {"type": "string", "description": "Optional file filter, comma separated: '*.ts,*.tsx'"},
        "limit": {"type": "integer"},
    },
    ["query"],
    category="code",
)
@_safe
def code_search(query: str, project: str = "", regex: bool = False, glob: str = "", limit: int = 40) -> str:
    hits, syms, complete = codebase.search(project, query, bool(regex), glob or "", max(1, min(int(limit or 40), 120)))
    if not hits and not syms:
        return f"Nothing in the project matches {query!r}." + ("" if complete else " (stopped early; narrow with glob)")
    out = []
    if syms:
        out.append("Definitions:")
        out += [f"  {path}:{line}  {kind} {name}" for path, kind, name, line in syms]
    if hits:
        out.append(f"Matches ({len(hits)}{'+' if len(hits) >= limit else ''}):")
        out += [f"  {h.path}:{h.line}: {h.text}" for h in hits]
    if not complete:
        out.append("(Stopped early to stay quick; narrow with glob for the rest.)")
    return "\n".join(out)


@tool(
    "code_symbol",
    "Where a function, class, method or type is defined in a code project and where it is used.",
    {"name": {"type": "string", "description": "e.g. 'handle_login' or 'Agent.submit'"}, "project": _WHERE},
    ["name"],
    category="code",
)
@_safe
def code_symbol(name: str, project: str = "") -> str:
    defs, refs = codebase.find_symbol(project, name)
    if not defs and not refs:
        return f"I couldn't find {name!r} anywhere in the project."
    out = []
    out.append("Defined at:" if defs else f"No definition of {name!r} found (it may come from a library).")
    out += [f"  {path}:{line}  {kind} {sym}" for path, kind, sym, line in defs]
    if refs:
        out.append(f"Used at ({len(refs)}{'+' if len(refs) >= 30 else ''}):")
        out += [f"  {h.path}:{h.line}: {h.text}" for h in refs]
    return "\n".join(out)


@tool(
    "code_outline",
    "List the functions, classes and methods in one source file with their line numbers.",
    {"path": {"type": "string", "description": "File path, absolute or relative to the project"}, "project": _WHERE},
    ["path"],
    category="code",
)
@_safe
def code_outline(path: str, project: str = "") -> str:
    return codebase.outline(path, project)


@tool(
    "code_read",
    "Read a source file with line numbers (up to 400 lines per call). Use before code_edit so you copy text exactly.",
    {
        "path": {"type": "string"},
        "start": {"type": "integer", "description": "First line (1-based)"},
        "end": {"type": "integer", "description": "Last line"},
        "project": _WHERE,
    },
    ["path"],
    category="code",
)
@_safe
def code_read(path: str, start: int = 1, end: int = 0, project: str = "") -> str:
    return codebase.read_lines(path, start, end, project)


def _confirm_edit(args: dict) -> str | None:
    try:
        plan = codebase.plan_edit(
            str(args.get("path", "")), str(args.get("old_text", "")), str(args.get("new_text", "")),
            bool(args.get("replace_all")), str(args.get("project", "")),
        )
    except CodeError:
        return None  # nothing will change; the tool reports why
    except Exception:
        return f"Edit {args.get('path')}?"
    return f"Change {plan.path}?\n{plan.diff(max_chars=1500)}"


@tool(
    "code_edit",
    "Edit an existing source file by replacing an exact piece of text (copy it from code_read, without the line "
    "numbers, with enough surrounding lines to be unique). Shows the user the diff and asks first; undoable. "
    "For a new file use write_file. Make one focused change per call.",
    {
        "path": {"type": "string"},
        "old_text": {"type": "string", "description": "Exact current text, spaces and indentation included"},
        "new_text": {"type": "string", "description": "What it becomes"},
        "replace_all": {"type": "boolean", "description": "Replace every occurrence (default: exactly one)"},
        "project": _WHERE,
    },
    ["path", "old_text", "new_text"],
    category="code",
    confirm=_confirm_edit,
    mutates=True,
)
@_safe
def code_edit(path: str, old_text: str, new_text: str, replace_all: bool = False, project: str = "") -> ToolResult:
    plan = codebase.plan_edit(path, old_text, new_text, bool(replace_all), project)
    diff = codebase.apply_edit(plan)
    times = f" ({plan.count} places)" if plan.count > 1 else ""
    return ToolResult(f"Edited {plan.path}{times}. Say 'undo that' to put it back.\n{diff}")
