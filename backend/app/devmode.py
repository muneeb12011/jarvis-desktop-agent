"""
Developer mode: VS Code, big codebases, git and PowerShell know-how.

Builds on codebase.py (the local project index) and adds:
- VS Code: find the `code` command line, open a folder or a file at a line, scaffold a new project and open it.
- Big repos: a ranked "repo map" (the files other files depend on most, with their main definitions, cut to a size
  budget) and an "areas" summary (what each part of the repo holds), both from the cached index, no AI call.
- Git: status, diff, log, commit, branch, pull, push, init through the real `git` with no prompts and no pager.
  The tool layer (tools/dev_tools.py) decides what asks first: pull, push and deleting a branch always ask, even in
  "work without asking" mode, and every action lands in the signed action log like any other tool call.
- PowerShell: a curated set of idioms per topic, so the model reaches for the right cmdlet first time.
"""

from __future__ import annotations

import math
import os
import posixpath
import re
import shutil
import subprocess
from collections import Counter, defaultdict
from pathlib import Path

from . import codebase
from .codebase import CodeError
from .platform_utils import IS_WINDOWS, NO_WINDOW


class GitError(CodeError):
    """A git problem worth telling the person in plain words."""


# ------------------------------------------------------------------ VS Code


def find_vscode() -> str | None:
    """The VS Code command line (code / code.cmd), or None."""
    for name in ("code", "code.cmd", "code-insiders", "code-insiders.cmd"):
        hit = shutil.which(name)
        if hit:
            return hit
    if IS_WINDOWS:
        bases = [os.environ.get("LOCALAPPDATA", ""), os.environ.get("ProgramFiles", ""), os.environ.get("ProgramFiles(x86)", "")]
        for base in filter(None, bases):
            for sub in ("Programs/Microsoft VS Code/bin/code.cmd", "Microsoft VS Code/bin/code.cmd"):
                cand = Path(base) / sub
                if cand.exists():
                    return str(cand)
    return None


def vscode_args(cli: str, target: Path, line: int = 0, column: int = 0, new_window: bool = False) -> list[str]:
    args = [cli]
    if new_window:
        args.append("-n")
    if target.is_file():
        root = codebase.find_project_root(target)
        if root != target.parent or (root / ".git").exists():
            args.append(str(root))  # open the project too, so search and git work in VS Code
        args += ["-g", f"{target}:{max(1, int(line or 1))}:{max(1, int(column or 1))}"]
    else:
        args.append(str(target))
    return args


def open_in_vscode(target: Path, line: int = 0, column: int = 0, new_window: bool = False) -> str:
    cli = find_vscode()
    if not cli:
        raise CodeError(
            "I can't find VS Code. Install it (winget install Microsoft.VisualStudioCode) and tick "
            "'Add to PATH', then ask again."
        )
    if not target.exists():
        raise CodeError(f"{target} doesn't exist.")
    subprocess.Popen(  # noqa: S603 - fixed program, path arguments
        vscode_args(cli, target, line, column, new_window),
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        creationflags=NO_WINDOW,
    )
    where = f" at line {line}" if line and target.is_file() else ""
    return f"Opened {target}{where} in VS Code."


_GITIGNORE_PY = "__pycache__/\n*.pyc\n.venv/\nvenv/\n.env\n.pytest_cache/\ndist/\nbuild/\n"
_GITIGNORE_NODE = "node_modules/\ndist/\n.env\nnpm-debug.log*\n.DS_Store\n"

TEMPLATES: dict[str, dict[str, str]] = {
    "empty": {"README.md": "# {name}\n", ".gitignore": ".env\n.vscode/*\n!.vscode/settings.json\n"},
    "python": {
        "README.md": "# {name}\n\n```powershell\npython -m venv .venv\n.venv\\Scripts\\Activate.ps1\npip install -r requirements.txt\npython main.py\npytest\n```\n",
        ".gitignore": _GITIGNORE_PY,
        "requirements.txt": "pytest\n",
        "main.py": 'def main() -> None:\n    print("Hello from {name}")\n\n\nif __name__ == "__main__":\n    main()\n',
        "tests/test_main.py": "from main import main\n\n\ndef test_main_runs(capsys):\n    main()\n    assert \"{name}\" in capsys.readouterr().out\n",
    },
    "node": {
        "README.md": "# {name}\n\n```powershell\nnpm install\nnpm start\n```\n",
        ".gitignore": _GITIGNORE_NODE,
        "package.json": '{{\n  "name": "{slug}",\n  "version": "0.1.0",\n  "type": "module",\n  "scripts": {{\n    "start": "node index.js",\n    "test": "node --test"\n  }}\n}}\n',
        "index.js": 'console.log("Hello from {name}");\n',
    },
    "web": {
        "README.md": "# {name}\n\nOpen index.html in a browser.\n",
        ".gitignore": ".DS_Store\n",
        "index.html": '<!doctype html>\n<html lang="en">\n<head>\n  <meta charset="utf-8">\n  <meta name="viewport" content="width=device-width, initial-scale=1">\n  <title>{name}</title>\n  <link rel="stylesheet" href="style.css">\n</head>\n<body>\n  <h1>{name}</h1>\n  <script src="script.js"></script>\n</body>\n</html>\n',
        "style.css": "body {{ font-family: system-ui, sans-serif; margin: 2rem; }}\n",
        "script.js": 'console.log("{name} loaded");\n',
    },
    "fastapi": {
        "README.md": "# {name}\n\n```powershell\npython -m venv .venv\n.venv\\Scripts\\Activate.ps1\npip install -r requirements.txt\nuvicorn app.main:app --reload\n```\n",
        ".gitignore": _GITIGNORE_PY,
        "requirements.txt": "fastapi\nuvicorn[standard]\npytest\nhttpx\n",
        "app/__init__.py": "",
        "app/main.py": 'from fastapi import FastAPI\n\napp = FastAPI(title="{name}")\n\n\n@app.get("/")\ndef home() -> dict:\n    return {{"hello": "{name}"}}\n',
        "tests/test_app.py": "from fastapi.testclient import TestClient\n\nfrom app.main import app\n\n\ndef test_home():\n    assert TestClient(app).get(\"/\").status_code == 200\n",
    },
}


def default_projects_dir() -> Path:
    return Path(os.environ.get("JARVIS_PROJECTS_DIR") or (Path.home() / "Projects"))


def scaffold(name: str, parent: str = "", kind: str = "empty") -> tuple[Path, list[Path]]:
    """Create a new project folder from a template. Returns (folder, files). Never touches an existing folder."""
    from .platform_utils import resolve_path

    name = name.strip()
    if not name or not re.fullmatch(r"[\w .\-]{1,80}", name) or name.strip(".") == "":
        raise CodeError("Give the project a simple name (letters, numbers, spaces, - or _).")
    kind = (kind or "empty").lower()
    if kind not in TEMPLATES:
        raise CodeError(f"I can start a project as one of: {', '.join(TEMPLATES)}.")
    base = resolve_path(parent) if parent.strip() else default_projects_dir()
    folder = base / name
    if folder.exists() and any(folder.iterdir()):
        raise CodeError(f"{folder} already exists and isn't empty. Pick another name or open it instead.")
    slug = re.sub(r"[^a-z0-9\-]+", "-", name.lower()).strip("-") or "app"
    made: list[Path] = []
    for rel, body in TEMPLATES[kind].items():
        p = folder / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(body.format(name=name, slug=slug), encoding="utf-8")
        made.append(p)
    return folder, made


# ------------------------------------------------------------------ big repos: repo map and areas


def _module_keys(rel: str) -> list[str]:
    base = rel.rsplit(".", 1)[0]
    for tail in ("/index", "/__init__", "/mod", "/main"):
        if base.endswith(tail) and "/" in base:
            base = base[: -len(tail)]
    parts = base.split("/")
    return ["/".join(parts[i:]) for i in range(len(parts))]


def _resolve_import(src: str, imp: str, lang: str) -> str:
    imp = imp.strip()
    folder = posixpath.dirname(src)
    if lang == "Python":
        level = len(imp) - len(imp.lstrip("."))
        rest = imp.lstrip(".").replace(".", "/")
        if level:
            up = folder.split("/") if folder else []
            up = up[: max(0, len(up) - (level - 1))]
            return posixpath.join(*(up + ([rest] if rest else []))) if (up or rest) else ""
        return rest
    if imp.startswith("."):
        target = posixpath.normpath(posixpath.join(folder, imp))
        return target.rsplit(".", 1)[0] if re.search(r"\.(js|ts|tsx|jsx|mjs|cjs|vue|svelte)$", target) else target
    imp = re.sub(r"\.(h|hh|hpp|js|jsx|ts|tsx|mjs|cjs|rb|php)$", "", imp)
    return imp.replace("::", "/").replace("\\", "/").replace(".", "/").lstrip("@/").removeprefix("crate/")


def dependency_counts(idx: codebase.Index) -> tuple[Counter, dict[str, set[str]]]:
    """How many other files import each file, and who they are."""
    keys: dict[str, set[str]] = defaultdict(set)
    for rel in idx.files:
        for k in _module_keys(rel):
            keys[k].add(rel)
    users: dict[str, set[str]] = defaultdict(set)
    for rel, f in idx.files.items():
        for imp in f.imports:
            target = _resolve_import(rel, imp, f.lang)
            if not target:
                continue
            hits = keys.get(target)
            if not hits:
                # 'app.codebase' from a sibling package, or 'components/Button' with a base-path alias
                tail = "/".join(target.split("/")[-2:])
                hits = keys.get(tail) if "/" in tail else None
            if hits and len(hits) <= 3:
                for h in hits:
                    if h != rel:
                        users[h].add(rel)
    return Counter({k: len(v) for k, v in users.items()}), users


_KIND_ORDER = {"class": 0, "interface": 1, "type": 1, "function": 2, "enum": 2, "impl": 3, "constant": 4, "method": 5}


def _terms(focus: str) -> list[str]:
    return [t for t in re.findall(r"[a-z0-9_]{3,}", focus.lower()) if t not in {"the", "and", "for", "with", "code"}]


def repo_map(where: str, focus: str = "", budget: int = 6000) -> str:
    idx = codebase.cached_or_build(where)
    if not idx.files:
        return f"{idx.name} has no source files I can read."
    budget = max(1500, min(int(budget or 6000), 20000))
    counts, _users = dependency_counts(idx)
    terms = _terms(focus)

    def score(f: codebase.FileInfo) -> float:
        s = counts.get(f.path, 0) * 3 + math.log1p(len(f.symbols)) + math.log1p(f.lines) * 0.3
        if re.search(r"(^|/)(tests?|__tests__|spec|fixtures?|examples?|docs?)(/|$)|\.(test|spec)\.", f.path):
            s *= 0.4
        if terms:
            low = f.path.lower()
            names = " ".join(str(sym[1]).lower() for sym in f.symbols)
            s += sum(12 for t in terms if t in low) + sum(10 for t in terms if t in names)
        return s

    ranked = sorted(idx.files.values(), key=lambda f: -score(f))
    head = f"Repo map of {idx.name} ({len(idx.files)} files): most depended-on first" + (f", focused on {focus!r}" if focus else "")
    out = [head, "file (lines, used by N files): main definitions with line numbers"]
    used = sum(len(x) + 1 for x in out)
    shown = 0
    for f in ranked:
        if not f.symbols and shown > 10:
            continue
        syms = sorted(f.symbols, key=lambda s: (_KIND_ORDER.get(s[0], 6), s[2]))[:14]
        sym_txt = ", ".join(f"{s[0][:5]} {s[1]}:{s[2]}" for s in sorted(syms, key=lambda s: s[2]))
        by = counts.get(f.path, 0)
        line = f"{f.path} ({f.lines} lines" + (f", used by {by}" if by else "") + ")" + (f": {sym_txt}" if sym_txt else "")
        if used + len(line) > budget:
            break
        out.append(line)
        used += len(line) + 1
        shown += 1
    if shown < len(ranked):
        out.append(f"... {len(ranked) - shown} more files not shown. Pass focus (e.g. 'login', 'payments') to zoom in, or use code_areas.")
    return "\n".join(out)


def areas(where: str, max_areas: int = 30) -> str:
    idx = codebase.cached_or_build(where)
    if not idx.files:
        return f"{idx.name} has no source files I can read."
    total = len(idx.files)

    def area_of(rel: str, depth: int) -> str:
        parts = rel.split("/")[:-1]
        return "/".join(parts[:depth]) or "(top level)"

    groups: dict[str, list[codebase.FileInfo]] = defaultdict(list)
    for f in idx.files.values():
        groups[area_of(f.path, 1)].append(f)
    # A folder holding most of the repo (src/, packages/) is split one level deeper so the summary says something.
    for big in [a for a, fs in groups.items() if len(fs) > total * 0.4 and a != "(top level)"]:
        for f in groups.pop(big):
            groups[area_of(f.path, 2)].append(f)
    counts, _ = dependency_counts(idx)
    root = Path(idx.root)
    out = [f"{idx.name}: {total} source files in {len(groups)} areas (biggest first)"]
    for area, fs in sorted(groups.items(), key=lambda kv: -sum(f.lines for f in kv[1]))[:max_areas]:
        lines = sum(f.lines for f in fs)
        langs = Counter(f.lang for f in fs).most_common(2)
        hub = max(fs, key=lambda f: (counts.get(f.path, 0), len(f.symbols)))
        names = [s[1] for f in sorted(fs, key=lambda f: -counts.get(f.path, 0)) for s in f.symbols if s[0] in ("class", "function", "interface", "type")][:6]
        desc = ""
        if area != "(top level)":
            for readme in ("README.md", "readme.md", "README.txt"):
                p = root / area / readme
                if p.exists():
                    first = next((ln.strip("# ").strip() for ln in codebase._read_head(p, 600).splitlines() if ln.strip() and not ln.startswith("#")), "")
                    desc = f" - {first[:120]}" if first else ""
                    break
        out.append(
            f"- {area}/: {len(fs)} files, {lines:,} lines, {'/'.join(l for l, _ in langs)}{desc}\n"
            f"    key file {hub.path}" + (f" (used by {counts[hub.path]})" if counts.get(hub.path) else "")
            + (f"; defines {', '.join(names)}" if names else "")
        )
    if len(groups) > max_areas:
        out.append(f"... and {len(groups) - max_areas} smaller areas.")
    out.append("Next: code_map with a focus word for the files that matter to a task, then code_outline / code_read.")
    return "\n".join(out)


# ------------------------------------------------------------------ git


def git_exe() -> str:
    exe = shutil.which("git")
    if not exe and IS_WINDOWS:
        for base in (os.environ.get("ProgramFiles", ""), os.environ.get("LOCALAPPDATA", "") + "/Programs"):
            cand = Path(base) / "Git" / "cmd" / "git.exe"
            if base and cand.exists():
                exe = str(cand)
                break
    if not exe:
        raise GitError("Git isn't installed. Install it with: winget install Git.Git (then restart Zuvo).")
    return exe


def run_git(root: Path, *args: str, timeout: int = 30) -> subprocess.CompletedProcess:
    env = dict(os.environ, GIT_TERMINAL_PROMPT="0", GIT_PAGER="cat", PAGER="cat", GIT_EDITOR="true", GCM_INTERACTIVE="never")
    try:
        return subprocess.run(  # noqa: S603
            [git_exe(), "-C", str(root), "-c", "color.ui=false", "-c", "core.quotepath=false", *args],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            env=env,
            creationflags=NO_WINDOW,
        )
    except subprocess.TimeoutExpired as e:
        raise GitError(
            f"git {args[0]} took longer than {timeout}s. If it's waiting for a sign-in, run it once in a terminal "
            "so Git Credential Manager can remember you."
        ) from e


def plain_git_error(err: str) -> str:
    low = err.lower()
    if "not a git repository" in low:
        return "This folder isn't a git repository yet. Say 'make it a git repo' to start one."
    if "could not read username" in low or "authentication failed" in low or "terminal prompts disabled" in low or "permission denied (publickey)" in low:
        return "Git needs you to sign in to the remote. Run the same git command once in a terminal (or VS Code) so it remembers you, then ask again."
    if "non-fast-forward" in low or "fetch first" in low or "[rejected]" in low:
        return "The remote has commits you don't have yet. Pull first (I'll ask before I do), then push."
    if "not possible to fast-forward" in low or "diverging branches" in low or "have diverged" in low:
        return "Your branch and the remote have both changed, so a simple pull isn't possible. Merge or rebase in VS Code, or ask me to show both sides."
    if "please commit your changes or stash them" in low or "would be overwritten" in low:
        return "You have uncommitted changes that this would overwrite. Commit them first (or stash them in VS Code)."
    if "nothing to commit" in low:
        return "There's nothing to commit: no changed files."
    if "please tell me who you are" in low or "user.email" in low:
        return "Git doesn't know your name and email yet. Run: git config --global user.name \"Your Name\"; git config --global user.email you@example.com"
    if "no upstream" in low or "has no upstream branch" in low:
        return "This branch isn't on the remote yet. Push it and I'll set that up."
    if "could not resolve host" in low or "unable to access" in low:
        return "Git couldn't reach the remote. Check the internet connection."
    if "does not appear to be a git repository" in low or "no configured push destination" in low:
        return "This repository has no remote to push to. Add one with: git remote add origin <url>"
    lines = [ln for ln in err.strip().splitlines() if ln.strip() and not ln.startswith("hint:")]
    return ("Git said: " + " ".join(lines[-3:]))[:600] if lines else "Git failed without saying why."


def git_check(root: Path, *args: str, timeout: int = 30) -> str:
    out = run_git(root, *args, timeout=timeout)
    if out.returncode != 0:
        raise GitError(plain_git_error((out.stderr or "") + "\n" + (out.stdout or "")))
    return (out.stdout or "").rstrip()


def repo_root(where: str = "") -> Path:
    try:
        start = codebase.resolve_root(where)
    except CodeError:
        from .platform_utils import resolve_path

        start = resolve_path(where) if where else None
        if not start or not start.exists():
            raise
    start = start if start.is_dir() else start.parent
    out = run_git(start, "rev-parse", "--show-toplevel")
    if out.returncode != 0:
        raise GitError(plain_git_error(out.stderr or "not a git repository"))
    return Path(out.stdout.strip())


def current_branch(root: Path) -> str:
    out = run_git(root, "symbolic-ref", "--short", "-q", "HEAD")  # works before the first commit too
    if out.returncode == 0 and out.stdout.strip():
        return out.stdout.strip()
    out = run_git(root, "rev-parse", "--short", "HEAD")
    return out.stdout.strip() if out.returncode == 0 else ""


def upstream(root: Path) -> str:
    out = run_git(root, "rev-parse", "--abbrev-ref", "--symbolic-full-name", "@{u}")
    return out.stdout.strip() if out.returncode == 0 else ""


def ahead_behind(root: Path) -> tuple[int, int]:
    out = run_git(root, "rev-list", "--left-right", "--count", "HEAD...@{u}")
    if out.returncode != 0:
        return 0, 0
    a, _, b = out.stdout.strip().partition("\t")
    try:
        return int(a or 0), int(b or 0)
    except ValueError:
        return 0, 0


_STATUS_WORDS = {"M": "changed", "A": "added", "D": "deleted", "R": "renamed", "C": "copied", "U": "conflict", "?": "new", "T": "type changed"}


def parse_status(porcelain: str) -> list[tuple[str, str, str]]:
    """[(staged_word, unstaged_word, path)] from `git status --porcelain=v1`."""
    rows = []
    for ln in porcelain.splitlines():
        if ln.startswith("##") or len(ln) < 4:
            continue
        x, y, path = ln[0], ln[1], ln[3:]
        if " -> " in path:
            path = path.split(" -> ", 1)[1]
        rows.append((_STATUS_WORDS.get(x, "") if x not in " ?" else "", _STATUS_WORDS.get(y, "") if y != " " else "", path.strip('"')))
    return rows


def status_text(root: Path) -> str:
    raw = git_check(root, "status", "--porcelain=v1", "-b", "--untracked-files=normal")
    branch = current_branch(root) or "(unknown)"
    up = upstream(root)
    ahead, behind = ahead_behind(root) if up else (0, 0)
    out = [f"{root.name}: on branch {branch}" + (f", tracking {up}" if up else ", not on the remote yet")]
    if ahead or behind:
        out.append(f"{ahead} commit(s) to push, {behind} to pull." if behind else f"{ahead} commit(s) not pushed yet.")
    rows = parse_status(raw)
    staged = [(w, p) for w, _u, p in rows if w]
    unstaged = [(u, p) for _w, u, p in rows if u]
    if not rows:
        out.append("Working tree clean: nothing changed since the last commit.")
    if staged:
        out.append(f"Ready to commit ({len(staged)}):")
        out += [f"  {w}: {p}" for w, p in staged[:40]]
    if unstaged:
        out.append(f"Changed, not staged ({len(unstaged)}):")
        out += [f"  {u}: {p}" for u, p in unstaged[:60]]
        if len(unstaged) > 60:
            out.append(f"  ... and {len(unstaged) - 60} more")
    last = run_git(root, "log", "-1", "--format=%h %s (%cr, %an)")
    if last.returncode == 0 and last.stdout.strip():
        out.append("Last commit: " + last.stdout.strip())
    br = run_git(root, "branch", "--format=%(refname:short)")
    if br.returncode == 0:
        names = [b for b in br.stdout.split() if b]
        if len(names) > 1:
            out.append("Local branches: " + ", ".join(names[:20]))
    return "\n".join(out)


SECRET_FILE = re.compile(
    r"(^|/)(\.env(\.[\w.-]+)?|id_rsa|id_ed25519|.*\.(pem|key|pfx|p12|kdbx)|credentials(\.json)?|secrets?\.(json|ya?ml|toml)|"
    r"service[-_]account.*\.json|\.npmrc|\.pypirc)$",
    re.IGNORECASE,
)


def staged_files(root: Path) -> list[str]:
    out = run_git(root, "diff", "--cached", "--name-only")
    return [ln.strip() for ln in out.stdout.splitlines() if ln.strip()] if out.returncode == 0 else []


def changed_files(root: Path) -> list[str]:
    out = run_git(root, "status", "--porcelain=v1", "--untracked-files=all")
    return [p for _w, _u, p in parse_status(out.stdout)] if out.returncode == 0 else []


def is_pushed(root: Path, commit: str) -> bool:
    out = run_git(root, "branch", "-r", "--contains", commit)
    return out.returncode == 0 and bool(out.stdout.strip())


# ------------------------------------------------------------------ PowerShell know-how

POWERSHELL_RULES = """\
Rules that avoid most PowerShell mistakes (Windows PowerShell 5.1 unless the user has pwsh 7):
- Chain with ';' (5.1 has no && / ||). For "only if it worked": cmd1; if ($?) { cmd2 }. After a native exe check $LASTEXITCODE.
- Quote every path: -LiteralPath 'C:\\My Folder\\a[1].txt' (single quotes = no $ expansion; -LiteralPath = no wildcards).
- Preview anything destructive with -WhatIf first; add -ErrorAction Stop inside try { } catch { $_.Exception.Message }.
- Output for reading: | Select-Object Name,Length -First 20 | Format-Table -AutoSize | Out-String -Width 200.
- Files: write with Set-Content/Out-File -Encoding utf8; read with Get-Content -Raw (whole file) or -Tail 50.
- Variables: $env:PATH, $HOME, $PWD; strings "Hi $name" expand, 'Hi $name' don't; subexpressions "$($x.Count)".
- Comparisons: -eq -ne -gt -lt -like 'a*' -match 'regex' -contains; never == or >, which redirects to a file.
- Run an exe with spaces in its path: & 'C:\\Program Files\\App\\app.exe' --flag. Get help: Get-Help <cmdlet> -Examples.
"""

POWERSHELL_KNOWLEDGE: dict[str, list[str]] = {
    "files": [
        "List newest files: Get-ChildItem -LiteralPath $HOME\\Downloads -File | Sort-Object LastWriteTime -Descending | Select-Object -First 10 Name,Length,LastWriteTime",
        "Recursive by type: Get-ChildItem -Path D:\\work -Recurse -File -Filter *.log -ErrorAction SilentlyContinue",
        "Folder size: (Get-ChildItem -LiteralPath 'D:\\work' -Recurse -File | Measure-Object Length -Sum).Sum / 1MB",
        "Biggest files: Get-ChildItem C:\\Users -Recurse -File -ErrorAction SilentlyContinue | Sort-Object Length -Descending | Select-Object -First 20 FullName,@{n='MB';e={[math]::Round($_.Length/1MB,1)}}",
        "Copy/move/rename (preview first): Copy-Item -LiteralPath a.txt -Destination D:\\backup\\ -WhatIf; Move-Item; Rename-Item -LiteralPath old.txt -NewName new.txt",
        "Create: New-Item -ItemType Directory -Force -Path D:\\work\\new; New-Item -ItemType File -Path notes.txt",
        "Delete safely: Remove-Item -LiteralPath 'D:\\tmp\\old' -Recurse -WhatIf  (drop -WhatIf only after the user agrees)",
        "Exists?: Test-Path -LiteralPath 'D:\\work\\a.txt'; full path: Resolve-Path .\\a.txt",
        "Zip/unzip: Compress-Archive -Path .\\src\\* -DestinationPath out.zip -Force; Expand-Archive out.zip -DestinationPath .\\out",
        "Hash: Get-FileHash file.iso -Algorithm SHA256",
    ],
    "search": [
        "Text in files (grep): Select-String -Path .\\src\\*.py -Pattern 'TODO' | Select-Object Path,LineNumber,Line",
        "Recursive grep: Get-ChildItem -Recurse -Include *.ts,*.tsx -File | Select-String -Pattern 'useState' -SimpleMatch",
        "Find a file by name: Get-ChildItem -Path C:\\ -Recurse -Filter 'report*.xlsx' -ErrorAction SilentlyContinue | Select-Object -First 20 FullName",
        "Count matches: (Select-String -Path app.log -Pattern 'ERROR').Count",
        "Replace in a file: (Get-Content -Raw a.txt) -replace 'old','new' | Set-Content -Encoding utf8 a.txt",
    ],
    "processes": [
        "Top CPU/memory: Get-Process | Sort-Object WorkingSet64 -Descending | Select-Object -First 10 Name,Id,@{n='MB';e={[int]($_.WorkingSet64/1MB)}},CPU",
        "Find by name: Get-Process -Name chrome -ErrorAction SilentlyContinue",
        "Stop (asks first): Stop-Process -Name notepad -WhatIf; Stop-Process -Id 1234",
        "Start: Start-Process notepad 'C:\\a.txt'; as admin: Start-Process pwsh -Verb RunAs (always asks)",
        "Who uses a port: Get-NetTCPConnection -LocalPort 8000 -State Listen | Select-Object OwningProcess; Get-Process -Id <that id>",
    ],
    "services": [
        "List running: Get-Service | Where-Object Status -eq Running | Select-Object Name,DisplayName",
        "One service: Get-Service -Name Spooler | Select-Object Status,StartType",
        "Restart (asks, needs admin): Restart-Service -Name Spooler",
    ],
    "network": [
        "IP addresses: Get-NetIPAddress -AddressFamily IPv4 | Select-Object InterfaceAlias,IPAddress",
        "Is a host reachable: Test-NetConnection github.com -Port 443 | Select-Object ComputerName,TcpTestSucceeded",
        "DNS: Resolve-DnsName example.com",
        "Download (asks): Invoke-WebRequest -Uri https://x/y.zip -OutFile $HOME\\Downloads\\y.zip",
        "Call an API: Invoke-RestMethod -Uri https://api.github.com/repos/owner/repo | Select-Object stargazers_count",
        "Wi-Fi profiles: netsh wlan show profiles",
    ],
    "system": [
        "OS + hardware: Get-ComputerInfo -Property OsName,OsVersion,CsTotalPhysicalMemory",
        "Disk space: Get-PSDrive -PSProvider FileSystem | Select-Object Name,@{n='FreeGB';e={[int]($_.Free/1GB)}},@{n='UsedGB';e={[int]($_.Used/1GB)}}",
        "Uptime: (Get-Date) - (Get-CimInstance Win32_OperatingSystem).LastBootUpTime",
        "Installed apps: Get-ItemProperty HKLM:\\Software\\Microsoft\\Windows\\CurrentVersion\\Uninstall\\* | Select-Object DisplayName,DisplayVersion | Sort-Object DisplayName",
        "Battery: Get-CimInstance Win32_Battery | Select-Object EstimatedChargeRemaining",
        "Recent errors: Get-WinEvent -LogName System -MaxEvents 20 | Where-Object LevelDisplayName -eq Error",
        "PowerShell version: $PSVersionTable.PSVersion",
    ],
    "packages": [
        "Find/install apps: winget search vscode; winget install --id Microsoft.VisualStudioCode -e (asks first)",
        "Upgrades: winget upgrade; winget upgrade --all (asks first)",
        "Python: py -m pip install -r requirements.txt; py -m venv .venv; .venv\\Scripts\\Activate.ps1",
        "Node: npm install; npm run build; npm test; npx <tool>",
        "Is a command installed: Get-Command git -ErrorAction SilentlyContinue | Select-Object Source",
    ],
    "env": [
        "Read: $env:PATH -split ';'; [Environment]::GetEnvironmentVariable('JAVA_HOME','User')",
        "Set for this session: $env:DEBUG = '1'",
        "Set permanently for the user (asks): [Environment]::SetEnvironmentVariable('MY_VAR','value','User')",
    ],
    "data": [
        "CSV: Import-Csv data.csv | Where-Object Amount -gt 100 | Export-Csv out.csv -NoTypeInformation -Encoding utf8",
        "JSON: Get-Content -Raw config.json | ConvertFrom-Json; $obj | ConvertTo-Json -Depth 6 | Set-Content -Encoding utf8 out.json",
        "Group and count: Import-Csv sales.csv | Group-Object Region | Select-Object Name,Count",
        "Sum a column: (Import-Csv sales.csv | Measure-Object -Property Amount -Sum).Sum",
        "Dates: (Get-Date).AddDays(-7); Get-Date -Format 'yyyy-MM-dd HH:mm'",
    ],
    "scripting": [
        "Loop: Get-ChildItem *.txt | ForEach-Object { $_.Name.ToUpper() }; foreach ($f in $files) { ... }",
        "Filter: Where-Object { $_.Length -gt 1MB -and $_.Extension -eq '.log' }",
        "Errors: try { Get-Item x -ErrorAction Stop } catch { \"Failed: $($_.Exception.Message)\" }",
        "Functions: function Get-Big { param([string]$Path='.', [int]$Top=10) Get-ChildItem $Path -File | Sort-Object Length -Desc | Select-Object -First $Top }",
        "Run a script: powershell -ExecutionPolicy Bypass -File .\\build.ps1 (per run; never change the machine policy)",
        "Splatting: $p = @{Path='a.txt'; Encoding='utf8'}; Set-Content @p -Value 'hi'",
        "Here-string: $text = @'\nline one\nline two\n'@",
    ],
    "registry": [
        "Read: Get-ItemProperty 'HKCU:\\Software\\Microsoft\\Windows\\CurrentVersion\\Explorer\\Advanced' | Select-Object HideFileExt",
        "Write (always asks, back up first): reg export HKCU\\Software\\MyApp $HOME\\myapp-backup.reg; Set-ItemProperty -Path HKCU:\\Software\\MyApp -Name X -Value 1",
    ],
    "tasks": [
        "Scheduled tasks: Get-ScheduledTask | Where-Object State -eq Ready | Select-Object TaskName,TaskPath -First 20",
        "Startup apps: Get-CimInstance Win32_StartupCommand | Select-Object Name,Command,Location",
    ],
    "dev": [
        "Run tests in a project: run_powershell with working_folder set, e.g. command 'npm test' or 'py -m pytest -q'",
        "Long output: npm run build 2>&1 | Select-Object -Last 40",
        "Kill a stuck dev server on a port: Get-NetTCPConnection -LocalPort 3000 | ForEach-Object { Stop-Process -Id $_.OwningProcess -WhatIf }",
        "Open in VS Code: code . ; code -g src\\app.ts:42 (Zuvo: vscode_open)",
        "Git: use the git_* tools (status, diff, commit, branch, pull, push) rather than raw git in PowerShell; they ask before anything remote",
        "Line count: (Get-ChildItem -Recurse -Include *.py -File | Get-Content | Measure-Object -Line).Lines",
        "Tail a log live: Get-Content .\\app.log -Tail 30 -Wait (won't return; prefer -Tail 30 alone)",
    ],
}

_TOPIC_WORDS = {
    "files": "file folder copy move rename delete size zip unzip archive hash create exists path directory",
    "search": "search find grep text contains replace match pattern select-string",
    "processes": "process task kill stop running cpu memory ram port app program",
    "services": "service services spooler restart daemon",
    "network": "network ip wifi internet ping dns download api http web request port",
    "system": "system os windows version disk space drive uptime installed battery event log hardware",
    "packages": "install package winget pip npm python node upgrade update",
    "env": "environment variable env path setx",
    "data": "csv json excel data table date sum group sort",
    "scripting": "script loop function variable error try catch if foreach pipeline splat",
    "registry": "registry regedit hkcu hklm key",
    "tasks": "scheduled task startup boot login",
    "dev": "dev code test build git vscode project server npm pytest",
}


def powershell_help(topic: str = "") -> str:
    topic = (topic or "").strip().lower()
    if not topic:
        return POWERSHELL_RULES + "\nTopics: " + ", ".join(POWERSHELL_KNOWLEDGE) + " (ask powershell_help with one, or with a question)."
    if topic in POWERSHELL_KNOWLEDGE:
        picks = [topic]
    else:
        words = set(re.findall(r"[a-z\-]{3,}", topic))
        scores = {t: sum(1 for w in words if w in _TOPIC_WORDS[t].split() or w in t) for t in POWERSHELL_KNOWLEDGE}
        picks = [t for t, s in sorted(scores.items(), key=lambda kv: -kv[1]) if s][:2]
        lines = [ln for ls in POWERSHELL_KNOWLEDGE.values() for ln in ls if any(w in ln.lower() for w in words)]
        if not picks and lines:
            return POWERSHELL_RULES + "\nMatching idioms:\n" + "\n".join(f"- {ln}" for ln in lines[:12])
        if not picks:
            return POWERSHELL_RULES + "\nNo idiom matched; topics: " + ", ".join(POWERSHELL_KNOWLEDGE) + ". Get-Help <cmdlet> -Examples also works."
    out = [POWERSHELL_RULES]
    for t in picks:
        out.append(f"{t}:")
        out += [f"- {ln}" for ln in POWERSHELL_KNOWLEDGE[t]]
    return "\n".join(out)
