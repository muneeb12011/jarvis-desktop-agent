"""
Developer mode tools: VS Code, big-repo maps, git, and PowerShell know-how.

What asks first (on top of policy.py, which can only make it stricter):
- git_commit asks with the file list and message (local and undoable, so "work without asking" skips it).
- git_branch: making a branch runs freely, switching asks, deleting always asks.
- git_pull and git_push always ask, even in "work without asking" mode, because they talk to the remote.
  Force-pushing main/master is refused outright. Every call is in the signed action log (audit.py).
"""

from __future__ import annotations

from pathlib import Path

from .. import codebase, devmode
from ..autonomy import HardConfirm
from ..codebase import CodeError
from . import ToolResult, tool

_WHERE = {"type": "string", "description": "Project folder or the name of a known project; empty = the last one"}
_PROTECTED = {"main", "master", "production", "prod", "release"}


def _safe(fn):
    def run(*args, **kwargs):
        try:
            return fn(*args, **kwargs)
        except CodeError as e:
            return ToolResult(str(e), ok=False)

    run.__name__ = fn.__name__
    run.__doc__ = fn.__doc__
    return run


def _files_arg(files) -> list[str]:
    if not files:
        return []
    if isinstance(files, str):
        files = files.replace("\n", ",").split(",")
    return [str(f).strip() for f in files if str(f).strip()][:200]


# ------------------------------------------------------------------ VS Code


@tool(
    "vscode_open",
    "Open a project folder, or a file at a line, in VS Code (the user's editor). Use after finding or editing code "
    "so the user sees it, or when they say 'open X in VS Code / my editor'.",
    {
        "path": {"type": "string", "description": "Folder or file; relative paths are inside the project"},
        "line": {"type": "integer"},
        "column": {"type": "integer"},
        "new_window": {"type": "boolean"},
        "project": _WHERE,
    },
    ["path"],
    category="code",
)
@_safe
def vscode_open(path: str, line: int = 0, column: int = 0, new_window: bool = False, project: str = "") -> str:
    target: Path
    try:
        target, _root = codebase.file_in_project(path, project)
    except CodeError:
        target = codebase.resolve_root(path)
    return devmode.open_in_vscode(target, int(line or 0), int(column or 0), bool(new_window))


@tool(
    "vscode_new_project",
    "Start a new code project: make the folder with starter files (kind: empty, python, node, web, fastapi), "
    "start a git repository, and open it in VS Code. Default location is the user's Projects folder. Undoable.",
    {
        "name": {"type": "string"},
        "kind": {"type": "string", "enum": sorted(devmode.TEMPLATES)},
        "parent": {"type": "string", "description": "Folder to create it in (default ~/Projects)"},
        "git_init": {"type": "boolean", "description": "Default true"},
        "open": {"type": "boolean", "description": "Open in VS Code (default true)"},
    },
    ["name"],
    category="code",
    mutates=True,
)
@_safe
def vscode_new_project(name: str, kind: str = "empty", parent: str = "", git_init: bool = True, open: bool = True) -> ToolResult:  # noqa: A002
    folder, made = devmode.scaffold(name, parent, kind)
    notes = [f"Made {folder} ({kind}) with " + ", ".join(p.relative_to(folder).as_posix() for p in made) + "."]
    if git_init is not False:
        try:
            devmode.git_check(folder, "init", "-b", "main")
            notes.append("Started a git repository on branch main.")
        except CodeError as e:
            notes.append(f"No git repository: {e}")
    try:
        codebase.index(folder)
    except CodeError:
        pass
    if open is not False:
        try:
            notes.append(devmode.open_in_vscode(folder))
        except CodeError as e:
            notes.append(str(e))
    notes.append("Say 'undo that' to remove it.")
    return ToolResult(" ".join(notes), undo={"copied": [str(folder)]})


# ------------------------------------------------------------------ big repos


@tool(
    "code_map",
    "Repo map for big codebases: the files the rest of the project depends on most, each with its main classes and "
    "functions and line numbers, cut to fit. Pass focus (words from the task, e.g. 'login session') to rank the "
    "files that matter to it first. Use after code_overview, before reading files.",
    {"project": _WHERE, "focus": {"type": "string"}, "budget": {"type": "integer", "description": "Characters, default 6000"}},
    category="code",
)
@_safe
def code_map(project: str = "", focus: str = "", budget: int = 6000) -> str:
    return devmode.repo_map(project, focus or "", int(budget or 6000))


@tool(
    "code_areas",
    "Summary of a big repo part by part: each area (folder) with its size, languages, key file and what it defines. "
    "Good first answer to 'explain this codebase' or 'where does X live'.",
    {"project": _WHERE},
    category="code",
)
@_safe
def code_areas(project: str = "") -> str:
    return devmode.areas(project)


# ------------------------------------------------------------------ git (read)


@tool(
    "git_status",
    "Git status of a project in plain words: branch, what's changed or staged, commits not pushed or pulled, last "
    "commit, local branches.",
    {"project": _WHERE},
    category="git",
)
@_safe
def git_status(project: str = "") -> str:
    return devmode.status_text(devmode.repo_root(project))


@tool(
    "git_diff",
    "Show what changed: the unstaged changes (default), staged=true for what will be committed, or against a branch/"
    "commit (e.g. 'main' or 'HEAD~3'). path narrows to one file or folder.",
    {
        "project": _WHERE,
        "path": {"type": "string"},
        "staged": {"type": "boolean"},
        "against": {"type": "string"},
    },
    category="git",
)
@_safe
def git_diff(project: str = "", path: str = "", staged: bool = False, against: str = "") -> str:
    root = devmode.repo_root(project)
    args = ["diff"]
    if staged:
        args.append("--cached")
    if against.strip():
        if against.strip().startswith("-"):
            raise CodeError("Give a branch or commit name to compare against.")
        args.append(against.strip())
    tail = ["--", path] if path.strip() else []
    stat = devmode.git_check(root, *args, "--stat", *tail)
    if not stat.strip():
        if not staged and devmode.staged_files(root):
            return "No unstaged changes, but some are staged: ask for the staged diff."
        untracked = [p for w, u, p in devmode.parse_status(devmode.run_git(root, "status", "--porcelain=v1").stdout) if u == "new"]
        return "No changes." + (f" New files not tracked yet: {', '.join(untracked[:15])}" if untracked else "")
    patch = devmode.git_check(root, *args, "-U2", *tail)
    cut = len(patch) > 9000
    return f"{stat}\n\n{patch[:9000]}" + ("\n... (diff cut short; pass path to see one file)" if cut else "")


@tool(
    "git_log",
    "Recent commits (hash, author, when, message), optionally for one file or folder.",
    {"project": _WHERE, "count": {"type": "integer"}, "path": {"type": "string"}},
    category="git",
)
@_safe
def git_log(project: str = "", count: int = 15, path: str = "") -> str:
    root = devmode.repo_root(project)
    n = max(1, min(int(count or 15), 60))
    tail = ["--", path] if path.strip() else []
    out = devmode.git_check(root, "log", f"-n{n}", "--format=%h  %an  %ar  %s", *tail)
    return out or "No commits yet."


# ------------------------------------------------------------------ git (changes)


def _confirm_commit(args: dict) -> str | None:
    try:
        root = devmode.repo_root(str(args.get("project", "")))
        files = _files_arg(args.get("files"))
        if not files:
            files = devmode.changed_files(root) if args.get("all") else devmode.staged_files(root)
    except Exception:
        return None  # the tool will explain the problem; nothing changes
    if not files:
        return None
    branch = devmode.current_branch(root) or "a new branch"
    listed = "\n".join(f"- {f}" for f in files[:25]) + (f"\n- ... and {len(files) - 25} more" if len(files) > 25 else "")
    return f"Commit {len(files)} file(s) on {branch} with the message \"{str(args.get('message', ''))[:200]}\"?\n{listed}"


@tool(
    "git_commit",
    "Commit changes with a message. files = the paths to include (they get staged), or all=true for every changed "
    "file; with neither, commits what is already staged. Asks first with the list; files that look like secrets "
    "(.env, keys) are always left out. Undoable until pushed. Write a short, specific message.",
    {
        "message": {"type": "string"},
        "files": {"type": "array", "items": {"type": "string"}},
        "all": {"type": "boolean"},
        "project": _WHERE,
    },
    ["message"],
    category="git",
    confirm=_confirm_commit,
    mutates=True,
)
@_safe
def git_commit(message: str, files: list[str] | None = None, all: bool = False, project: str = "") -> ToolResult:  # noqa: A002
    message = (message or "").strip()
    if not message:
        raise CodeError("A commit needs a message saying what changed.")
    root = devmode.repo_root(project)
    paths = _files_arg(files)
    if paths:
        devmode.git_check(root, "add", "--", *paths)
    elif all:
        devmode.git_check(root, "add", "-A")
    staged = devmode.staged_files(root)
    secret = [f for f in staged if devmode.SECRET_FILE.search(f)]
    if secret:
        devmode.git_check(root, "reset", "-q", "--", *secret)
        staged = [f for f in staged if f not in secret]
    if not staged:
        extra = f" (I left out {', '.join(secret)} because it looks like a secret.)" if secret else ""
        raise CodeError("Nothing is staged to commit. Tell me which files, or say commit everything." + extra)
    devmode.git_check(root, "commit", "-q", "-m", message)
    full = devmode.git_check(root, "rev-parse", "HEAD").strip()
    branch = devmode.current_branch(root)
    text = f"Committed {len(staged)} file(s) on {branch} as {full[:8]}: {message}"
    if secret:
        text += f"\nLeft out {', '.join(secret)} because it looks like a secret (add it to .gitignore)."
    text += "\nNot pushed yet. Say 'undo that' to take the commit back (your changes stay)."
    return ToolResult(text, undo={"root": str(root), "commit": full})


def _confirm_branch(args: dict) -> str | None:
    action = str(args.get("action", "")).lower()
    name = str(args.get("name", ""))
    if action == "switch":
        return f"Switch to branch {name}? Your files will change to that branch's version."
    if action == "delete":
        return HardConfirm(f"Delete the local branch {name}? (Only if it's fully merged; the remote isn't touched.)")
    return None


@tool(
    "git_branch",
    "Make a new branch (and switch to it), switch to another branch, or delete a merged local branch. "
    "Switching asks first; deleting always asks. List branches with git_status.",
    {
        "action": {"type": "string", "enum": ["create", "switch", "delete"]},
        "name": {"type": "string"},
        "start_point": {"type": "string", "description": "create only: branch or commit to start from (default: current)"},
        "project": _WHERE,
    },
    ["action", "name"],
    category="git",
    confirm=_confirm_branch,
    mutates=True,
)
@_safe
def git_branch(action: str, name: str, start_point: str = "", project: str = "") -> str:
    name = (name or "").strip()
    if not name or name.startswith("-") or " " in name:
        raise CodeError("Give the branch a name without spaces, like feature/login.")
    root = devmode.repo_root(project)
    action = (action or "").lower()
    if action == "create":
        extra = [start_point.strip()] if start_point.strip() and not start_point.strip().startswith("-") else []
        devmode.git_check(root, "switch", "-c", name, *extra)
        return f"Made branch {name} and switched to it. Your changes came along."
    if action == "switch":
        devmode.git_check(root, "switch", name)
        return f"Switched to {name}."
    if action == "delete":
        if name == devmode.current_branch(root):
            raise CodeError("That's the branch you're on. Switch to another one first.")
        devmode.git_check(root, "branch", "-d", name)
        return f"Deleted the local branch {name}."
    raise CodeError("action must be create, switch or delete.")


@tool(
    "git_init",
    "Make a folder a git repository (branch main) so changes can be tracked and committed.",
    {"project": _WHERE},
    category="git",
    mutates=True,
)
@_safe
def git_init(project: str = "") -> str:
    root = codebase.resolve_root(project)
    if (root / ".git").exists():
        return f"{root} is already a git repository."
    devmode.git_check(root, "init", "-b", "main")
    return f"{root} is now a git repository on branch main. Nothing is committed yet."


def _confirm_pull(args: dict) -> str | None:
    try:
        root = devmode.repo_root(str(args.get("project", "")))
        up = devmode.upstream(root) or "the remote"
        branch = devmode.current_branch(root)
    except Exception:
        return HardConfirm("Pull from the remote?")
    return HardConfirm(f"Pull from {up} into {branch}? This downloads new commits and updates your files (fast-forward only, no merges).")


@tool(
    "git_pull",
    "Get the latest commits from the remote (fast-forward only, so it never makes a merge). Always asks first.",
    {"project": _WHERE},
    category="git",
    confirm=_confirm_pull,
    mutates=True,
)
@_safe
def git_pull(project: str = "") -> str:
    root = devmode.repo_root(project)
    out = devmode.run_git(root, "pull", "--ff-only", timeout=120)
    if out.returncode != 0:
        raise CodeError(devmode.plain_git_error((out.stderr or "") + (out.stdout or "")))
    text = (out.stdout or "").strip()
    if "Already up to date" in text:
        return "Already up to date."
    last = [ln for ln in text.splitlines() if "changed" in ln or "file" in ln][-1:]
    return "Pulled the latest commits." + (f" {last[0].strip()}" if last else "")


def _confirm_push(args: dict) -> str | None:
    try:
        root = devmode.repo_root(str(args.get("project", "")))
        branch = str(args.get("branch") or "") or devmode.current_branch(root)
        up = devmode.upstream(root)
        if up:
            log = devmode.run_git(root, "log", "--format=- %h %s", "@{u}..HEAD", "-n10").stdout.strip()
            what = f"Push to {up}:\n{log}" if log else f"Push {branch} to {up}? (nothing new to push)"
        else:
            what = f"Push the new branch {branch} to {args.get('remote') or 'origin'}?"
    except Exception:
        what = "Push to the remote?"
    if args.get("force"):
        what = "FORCE push (overwrites the remote branch's history). " + what
    return HardConfirm(what + "\nOther people will see this, and it can't be taken back.")


@tool(
    "git_push",
    "Push commits to the remote (GitHub etc.). Always asks first, showing the commits. A branch that isn't on the "
    "remote yet is pushed and tracked. force=true uses --force-with-lease and is refused for main/master.",
    {
        "project": _WHERE,
        "remote": {"type": "string", "description": "Default: the branch's remote, else origin"},
        "branch": {"type": "string", "description": "Default: the current branch"},
        "force": {"type": "boolean"},
    },
    category="git",
    confirm=_confirm_push,
    mutates=True,
)
@_safe
def git_push(project: str = "", remote: str = "", branch: str = "", force: bool = False) -> str:
    root = devmode.repo_root(project)
    branch = (branch or "").strip() or devmode.current_branch(root)
    if not branch or branch == "HEAD":
        raise CodeError("You're not on a branch (detached HEAD). Switch to or make a branch first.")
    if branch.startswith("-") or (remote or "").startswith("-"):
        raise CodeError("That doesn't look like a branch or remote name.")
    if force and branch.lower() in _PROTECTED:
        raise CodeError(f"I won't force-push {branch}: it rewrites shared history. Do that yourself if you're sure.")
    remotes = devmode.git_check(root, "remote").split()
    if not remotes:
        raise CodeError("This repository has no remote to push to. Add one with: git remote add origin <url>")
    up = devmode.upstream(root) if branch == devmode.current_branch(root) else ""
    target = (remote or "").strip() or (up.split("/", 1)[0] if up else ("origin" if "origin" in remotes else remotes[0]))
    args = ["push", "--porcelain"]
    if force:
        args.append("--force-with-lease")
    if not up:
        args.append("-u")
    args += [target, branch]
    out = devmode.run_git(root, *args, timeout=120)
    if out.returncode != 0:
        raise CodeError(devmode.plain_git_error((out.stderr or "") + (out.stdout or "")))
    said = (out.stderr or "") + (out.stdout or "")
    links = [ln.replace("remote:", "").strip() for ln in said.splitlines() if "http" in ln and "remote:" in ln][:2]
    text = "Up to date: nothing new to push." if "[up to date]" in said else f"Pushed {branch} to {target}."
    if not up and "[up to date]" not in said:
        text += f" It now tracks {target}/{branch}."
    if links:
        text += "\n" + "\n".join(links)
    return text


# ------------------------------------------------------------------ PowerShell


@tool(
    "powershell_help",
    "Curated PowerShell idioms and rules for a topic or question (files, search, processes, services, network, "
    "system, packages, env, data, scripting, registry, tasks, dev). Check it before writing a PowerShell command "
    "you're unsure of.",
    {"topic": {"type": "string", "description": "A topic name or a short question, e.g. 'which process uses port 3000'"}},
    category="shell",
)
def powershell_help(topic: str = "") -> str:
    return devmode.powershell_help(topic)
