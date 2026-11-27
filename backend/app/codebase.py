"""
Understanding your own code projects.

Point Zuvo at a folder ("look at my project in D:/work/shop") and he builds a small, local index of it:
every source file with its language, size and line count, and the functions, classes and types it defines.
Nothing leaves the PC and no AI call is needed to build it. The index is cached per folder and refreshed
incrementally (only files whose size or time changed are read again), so asking about the same project later
is instant.

On top of the index:
- overview(): what the project is (README, manifests, entry points, tests, languages, layout).
- search(): fast text/regex search over the project's source, symbol names ranked first.
- find_symbol(): where a function/class is defined and where it is used.
- outline(): the definitions in one file, with line numbers.
- read_lines(): a numbered slice of a file, for exact edits.
- edit(): exact text replacement that keeps the file's line endings and returns a diff. The tool layer asks
  for approval and journals a backup so "undo that" puts the file back.

Projects you have indexed are remembered by name ("the jarvis project") in DATA_DIR/codebases/projects.json.
"""

from __future__ import annotations

import ast
import difflib
import fnmatch
import hashlib
import json
import os
import re
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path

from . import config

STORE = config.DATA_DIR / "codebases"
INDEX_VERSION = 2

SKIP_DIRS = {
    ".git", ".hg", ".svn", "node_modules", "venv", ".venv", "env", "__pycache__", "dist", "build", "out",
    ".next", ".nuxt", "target", ".idea", ".vscode", "coverage", ".mypy_cache", ".pytest_cache", ".ruff_cache",
    ".tox", "bin", "obj", "release", ".gradle", "Pods", "vendor", ".terraform", ".cache", "site-packages",
}

LANGS = {
    ".py": "Python", ".pyi": "Python", ".ts": "TypeScript", ".tsx": "TypeScript", ".js": "JavaScript",
    ".jsx": "JavaScript", ".mjs": "JavaScript", ".cjs": "JavaScript", ".go": "Go", ".rs": "Rust",
    ".java": "Java", ".kt": "Kotlin", ".kts": "Kotlin", ".cs": "C#", ".c": "C", ".h": "C/C++ header",
    ".cpp": "C++", ".cc": "C++", ".hpp": "C++", ".php": "PHP", ".rb": "Ruby", ".swift": "Swift",
    ".dart": "Dart", ".scala": "Scala", ".lua": "Lua", ".sh": "Shell", ".ps1": "PowerShell", ".bat": "Batch",
    ".cmd": "Batch", ".sql": "SQL", ".html": "HTML", ".css": "CSS", ".scss": "SCSS", ".vue": "Vue",
    ".svelte": "Svelte", ".json": "JSON", ".yaml": "YAML", ".yml": "YAML", ".toml": "TOML", ".md": "Markdown",
    ".ini": "INI", ".cfg": "INI", ".xml": "XML", ".gradle": "Gradle", ".r": "R", ".ex": "Elixir", ".exs": "Elixir",
    ".nsi": "NSIS", ".txt": "Text",
}
# Files without an extension that are still worth reading.
NAMED = {"Dockerfile": "Docker", "Makefile": "Make", "Procfile": "Text", "Gemfile": "Ruby", "Jenkinsfile": "Groovy"}

MARKERS = {
    "package.json": "Node/JavaScript project",
    "pyproject.toml": "Python project",
    "requirements.txt": "Python dependencies",
    "setup.py": "Python package",
    "Cargo.toml": "Rust crate",
    "go.mod": "Go module",
    "pom.xml": "Maven (Java) project",
    "build.gradle": "Gradle project",
    "composer.json": "PHP project",
    "Gemfile": "Ruby project",
    "Dockerfile": "Docker image",
    "docker-compose.yml": "Docker Compose services",
    "tsconfig.json": "TypeScript config",
    ".sln": "Visual Studio solution",
    "pubspec.yaml": "Flutter/Dart project",
}

MAX_FILES = 20_000
MAX_FILE_BYTES = 1_500_000  # bigger "source" files are usually generated or minified
MAX_EDIT_BYTES = 2_000_000

_lock = threading.Lock()


class CodeError(Exception):
    """A problem worth telling the person in plain words."""


@dataclass
class FileInfo:
    path: str  # relative, forward slashes
    lang: str
    size: int
    mtime: float
    lines: int = 0
    symbols: list[list] = field(default_factory=list)  # [kind, name, line]
    imports: list[str] = field(default_factory=list)


@dataclass
class Index:
    root: str
    name: str
    built: float
    files: dict[str, FileInfo]
    truncated: bool = False

    def lang_stats(self) -> list[tuple[str, int, int]]:
        stats: dict[str, list[int]] = {}
        for f in self.files.values():
            s = stats.setdefault(f.lang, [0, 0])
            s[0] += 1
            s[1] += f.lines
        return sorted(((k, v[0], v[1]) for k, v in stats.items()), key=lambda x: -x[2])


# ------------------------------------------------------------------ symbols

_SYMBOL_RES: dict[str, list[tuple[str, re.Pattern]]] = {
    "js": [
        ("function", re.compile(r"^\s*(?:export\s+)?(?:default\s+)?(?:async\s+)?function\s*\*?\s*([A-Za-z_$][\w$]*)")),
        ("class", re.compile(r"^\s*(?:export\s+)?(?:default\s+)?(?:abstract\s+)?class\s+([A-Za-z_$][\w$]*)")),
        ("interface", re.compile(r"^\s*(?:export\s+)?interface\s+([A-Za-z_$][\w$]*)")),
        ("type", re.compile(r"^\s*(?:export\s+)?type\s+([A-Za-z_$][\w$]*)\s*(?:<[^=]*>)?\s*=")),
        ("enum", re.compile(r"^\s*(?:export\s+)?(?:const\s+)?enum\s+([A-Za-z_$][\w$]*)")),
        (
            "function",
            re.compile(r"^\s*(?:export\s+)?(?:const|let|var)\s+([A-Za-z_$][\w$]*)\s*(?::[^=]+)?=\s*(?:async\s+)?(?:\([^)]*\)|[A-Za-z_$][\w$]*)\s*(?::[^=]+)?=>"),
        ),
        ("method", re.compile(r"^\s{2,}(?:public\s+|private\s+|protected\s+|static\s+|async\s+|readonly\s+)*([A-Za-z_$][\w$]*)\s*\([^)]*\)\s*(?::\s*[^{;]+)?\{\s*$")),
    ],
    "go": [
        ("function", re.compile(r"^func\s+(?:\([^)]*\)\s*)?([A-Za-z_]\w*)")),
        ("type", re.compile(r"^type\s+([A-Za-z_]\w*)")),
    ],
    "rust": [
        ("function", re.compile(r"^\s*(?:pub(?:\([^)]*\))?\s+)?(?:async\s+)?(?:unsafe\s+)?fn\s+([A-Za-z_]\w*)")),
        ("type", re.compile(r"^\s*(?:pub(?:\([^)]*\))?\s+)?(?:struct|enum|trait|type|union)\s+([A-Za-z_]\w*)")),
        ("impl", re.compile(r"^\s*impl(?:<[^>]*>)?\s+(?:[\w:<>]+\s+for\s+)?([A-Za-z_]\w*)")),
    ],
    "jvm": [
        ("class", re.compile(r"^\s*(?:public|private|protected|internal|abstract|final|sealed|static|data|open|partial|\s)*\s*(?:class|interface|enum|record|object|struct)\s+([A-Za-z_]\w*)")),
        ("method", re.compile(r"^\s+(?:public|private|protected|internal|static|final|override|async|virtual|abstract|suspend|\s)+[\w<>\[\],?\s]*?\s([A-Za-z_]\w*)\s*\([^;]*$")),
        ("function", re.compile(r"^\s*(?:private\s+|internal\s+|public\s+)?(?:suspend\s+)?fun\s+(?:<[^>]*>\s*)?(?:[\w.]+\.)?([A-Za-z_]\w*)")),
    ],
    "c": [
        ("function", re.compile(r"^[A-Za-z_][\w\s\*&:<>,]*?\b([A-Za-z_]\w*)\s*\([^;]*\)\s*(?:const\s*)?\{?\s*$")),
        ("type", re.compile(r"^\s*(?:typedef\s+)?(?:struct|class|enum|union)\s+([A-Za-z_]\w*)")),
    ],
    "php": [
        ("function", re.compile(r"^\s*(?:public|private|protected|static|final|abstract|\s)*function\s+&?([A-Za-z_]\w*)")),
        ("class", re.compile(r"^\s*(?:abstract\s+|final\s+)?(?:class|interface|trait|enum)\s+([A-Za-z_]\w*)")),
    ],
    "ruby": [
        ("function", re.compile(r"^\s*def\s+(?:self\.)?([A-Za-z_]\w*[?!=]?)")),
        ("class", re.compile(r"^\s*(?:class|module)\s+([A-Z]\w*)")),
    ],
    "shell": [("function", re.compile(r"^\s*(?:function\s+)?([A-Za-z_][\w-]*)\s*\(\)\s*\{"))],
    "powershell": [("function", re.compile(r"^\s*function\s+([A-Za-z_][\w-]*)", re.I))],
}
_FAMILY = {
    "TypeScript": "js", "JavaScript": "js", "Vue": "js", "Svelte": "js", "Go": "go", "Rust": "rust",
    "Java": "jvm", "Kotlin": "jvm", "C#": "jvm", "Scala": "jvm", "Swift": "jvm", "Dart": "jvm",
    "C": "c", "C++": "c", "C/C++ header": "c", "PHP": "php", "Ruby": "ruby", "Shell": "shell",
    "PowerShell": "powershell",
}
_NOT_NAMES = {"if", "for", "while", "switch", "catch", "return", "function", "else", "do", "try", "new", "sizeof", "with"}

_IMPORT_RES = {
    "js": re.compile(r"""(?:^|\s)(?:import\s[^'"]*?from\s*|import\s*\(?\s*|require\s*\(\s*)['"]([^'"]+)['"]"""),
    "go": re.compile(r'^\s*(?:import\s+)?"([^"]+)"'),
    "rust": re.compile(r"^\s*use\s+([\w:]+)"),
    "jvm": re.compile(r"^\s*(?:import|using)\s+([\w.]+)"),
    "c": re.compile(r'^\s*#include\s*[<"]([^>"]+)'),
    "php": re.compile(r"^\s*(?:use|require(?:_once)?|include(?:_once)?)\s*\(?\s*['\"]?([\w\\/.]+)"),
    "ruby": re.compile(r"""^\s*require(?:_relative)?\s+['"]([^'"]+)"""),
}


def _python_symbols(text: str) -> tuple[list[list], list[str]]:
    try:
        tree = ast.parse(text)
    except (SyntaxError, ValueError):
        return _regex_symbols(text, "ruby_py"), []
    syms: list[list] = []
    imports: list[str] = []
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            syms.append(["function", node.name, node.lineno])
        elif isinstance(node, ast.ClassDef):
            syms.append(["class", node.name, node.lineno])
            for sub in node.body:
                if isinstance(sub, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    syms.append(["method", f"{node.name}.{sub.name}", sub.lineno])
        elif isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
            name = node.targets[0].id
            if name.isupper() and len(name) > 1:
                syms.append(["constant", name, node.lineno])
        if isinstance(node, ast.Import):
            imports += [a.name for a in node.names]
        elif isinstance(node, ast.ImportFrom):
            imports.append("." * node.level + (node.module or ""))
    return syms, imports


_PY_FALLBACK = [
    ("function", re.compile(r"^\s*(?:async\s+)?def\s+([A-Za-z_]\w*)")),
    ("class", re.compile(r"^\s*class\s+([A-Za-z_]\w*)")),
]


def _regex_symbols(text: str, family: str) -> list[list]:
    pats = _PY_FALLBACK if family == "ruby_py" else _SYMBOL_RES.get(family, [])
    out: list[list] = []
    for n, line in enumerate(text.splitlines(), 1):
        if len(line) > 400:
            continue
        for kind, pat in pats:
            m = pat.match(line)
            if m and m.group(1) not in _NOT_NAMES:
                out.append([kind, m.group(1), n])
                break
        if len(out) >= 400:
            break
    return out


def _imports(text: str, family: str) -> list[str]:
    pat = _IMPORT_RES.get(family)
    if not pat:
        return []
    found: list[str] = []
    for line in text.splitlines()[:400]:
        m = pat.search(line)
        if m:
            found.append(m.group(1))
    return found[:60]


def lang_of(path: Path) -> str | None:
    if path.name in NAMED:
        return NAMED[path.name]
    return LANGS.get(path.suffix.lower())


def _scan_file(root: Path, p: Path, st: os.stat_result) -> FileInfo:
    rel = p.relative_to(root).as_posix()
    lang = lang_of(p) or "Text"
    info = FileInfo(rel, lang, st.st_size, st.st_mtime)
    try:
        raw = p.read_bytes()
    except OSError:
        return info
    if b"\x00" in raw[:4096]:
        info.lang = "binary"
        return info
    text = raw.decode("utf-8", errors="replace")
    info.lines = text.count("\n") + (0 if text.endswith("\n") or not text else 1)
    if lang == "Python":
        info.symbols, info.imports = _python_symbols(text)
    elif lang in _FAMILY:
        fam = _FAMILY[lang]
        info.symbols = _regex_symbols(text, fam)
        info.imports = _imports(text, fam)
    return info


# ------------------------------------------------------------------ projects and cache


def _key(root: Path) -> str:
    return hashlib.sha1(str(root).lower().encode()).hexdigest()[:16]


def _projects_file() -> Path:
    return STORE / "projects.json"


def projects() -> dict[str, dict]:
    try:
        data = json.loads(_projects_file().read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _remember_project(idx: Index) -> None:
    data = projects()
    data[idx.root] = {"name": idx.name, "files": len(idx.files), "indexed": idx.built}
    STORE.mkdir(parents=True, exist_ok=True)
    _projects_file().write_text(json.dumps(data, indent=1), encoding="utf-8")


def forget_project(root: str) -> bool:
    data = projects()
    hit = next((k for k in data if k.lower() == str(root).lower()), None)
    if not hit:
        return False
    data.pop(hit)
    _projects_file().write_text(json.dumps(data, indent=1), encoding="utf-8")
    try:
        (STORE / f"{_key(Path(hit))}.json").unlink()
    except OSError:
        pass
    return True


def resolve_root(where: str) -> Path:
    """A folder path, or the name of a project indexed before ("jarvis", "the shop app")."""
    from .platform_utils import resolve_path

    where = (where or "").strip().strip('"')
    if not where:
        known = sorted(projects().items(), key=lambda kv: -kv[1].get("indexed", 0))
        if known:
            return Path(known[0][0])
        raise CodeError("Which project? Give me its folder, e.g. D:/work/shop.")
    p = resolve_path(where)
    if p.is_dir():
        return p
    if p.is_file():
        return find_project_root(p)
    low = re.sub(r"\b(the|my|project|repo|codebase|app)\b", "", where.lower()).strip()
    for root, meta in projects().items():
        name = str(meta.get("name", "")).lower()
        if low and (low == name or low in name or name in low):
            return Path(root)
    raise CodeError(f"I couldn't find a folder or a known project called {where!r}.")


def find_project_root(path: Path) -> Path:
    """The nearest parent with a .git folder or a project manifest, else the file's own folder."""
    start = path if path.is_dir() else path.parent
    for d in [start, *start.parents][:8]:
        if (d / ".git").exists() or any((d / m).exists() for m in MARKERS if not m.startswith(".")):
            return d
    return start


def looks_like_code(folder: Path) -> bool:
    if (folder / ".git").exists() or any((folder / m).exists() for m in MARKERS if not m.startswith(".")):
        return True
    n = code = 0
    try:
        for child in folder.iterdir():
            n += 1
            if child.is_file() and child.suffix.lower() in LANGS and child.suffix.lower() not in (".md", ".txt", ".json"):
                code += 1
            if n > 200:
                break
    except OSError:
        return False
    return code >= 2


def _load_cached(root: Path) -> Index | None:
    try:
        data = json.loads((STORE / f"{_key(root)}.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if data.get("version") != INDEX_VERSION:
        return None
    files = {k: FileInfo(**v) for k, v in data.get("files", {}).items()}
    return Index(data["root"], data["name"], data["built"], files, data.get("truncated", False))


def _save(idx: Index) -> None:
    STORE.mkdir(parents=True, exist_ok=True)
    data = {
        "version": INDEX_VERSION,
        "root": idx.root,
        "name": idx.name,
        "built": idx.built,
        "truncated": idx.truncated,
        "files": {k: vars(v) for k, v in idx.files.items()},
    }
    tmp = STORE / f"{_key(Path(idx.root))}.tmp"
    tmp.write_text(json.dumps(data), encoding="utf-8")
    os.replace(tmp, STORE / f"{_key(Path(idx.root))}.json")


def _walk(root: Path):
    """Source files under root, skipping dependency/build folders and anything .gitignore'd at the top."""
    ignore = _top_gitignore(root)
    count = 0
    for dirpath, dirnames, filenames in os.walk(root):
        rel_dir = Path(dirpath).relative_to(root).as_posix()
        dirnames[:] = sorted(
            d for d in dirnames
            if d not in SKIP_DIRS and not d.startswith(".") and not _ignored(f"{rel_dir}/{d}".lstrip("./"), ignore, True)
        )
        for fn in sorted(filenames):
            p = Path(dirpath) / fn
            if not lang_of(p):
                continue
            rel = p.relative_to(root).as_posix()
            if _ignored(rel, ignore, False) or fn.endswith((".min.js", ".min.css", ".map", "-lock.json", ".lock")):
                continue
            count += 1
            if count > MAX_FILES:
                return
            yield p


def _top_gitignore(root: Path) -> list[str]:
    try:
        lines = (root / ".gitignore").read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return []
    return [ln.strip().rstrip("/") for ln in lines if ln.strip() and not ln.startswith(("#", "!"))][:200]


def _ignored(rel: str, patterns: list[str], is_dir: bool) -> bool:
    name = rel.rsplit("/", 1)[-1]
    for pat in patterns:
        p = pat.lstrip("/")
        if fnmatch.fnmatch(name, p) or fnmatch.fnmatch(rel, p) or rel.startswith(p + "/"):
            return True
    return False


def index(where: str | Path, refresh: bool = False) -> Index:
    root = resolve_root(str(where)) if not isinstance(where, Path) else where
    root = root.resolve()
    if not root.is_dir():
        raise CodeError(f"{root} isn't a folder.")
    if root == Path(root.anchor) or root == Path.home():
        raise CodeError("That's a whole drive or your home folder. Point me at one project folder instead.")
    with _lock:
        old = None if refresh else _load_cached(root)
        files: dict[str, FileInfo] = {}
        truncated = False
        for n, p in enumerate(_walk(root)):
            if n >= MAX_FILES - 1:
                truncated = True
                break
            try:
                st = p.stat()
            except OSError:
                continue
            rel = p.relative_to(root).as_posix()
            prev = old.files.get(rel) if old else None
            if prev and prev.size == st.st_size and abs(prev.mtime - st.st_mtime) < 1e-3:
                files[rel] = prev
            elif st.st_size > MAX_FILE_BYTES:
                files[rel] = FileInfo(rel, lang_of(p) or "Text", st.st_size, st.st_mtime)
            else:
                files[rel] = _scan_file(root, p, st)
        idx = Index(str(root), root.name, time.time(), files, truncated)
        _save(idx)
        _remember_project(idx)
        return idx


def cached_or_build(where: str | Path) -> Index:
    """Search and lookups use the cache when it is fresh (under 10 minutes), else refresh incrementally."""
    root = (resolve_root(str(where)) if not isinstance(where, Path) else where).resolve()
    idx = _load_cached(root)
    if idx and time.time() - idx.built < 600:
        return idx
    return index(root)


# ------------------------------------------------------------------ overview


def _read_head(p: Path, chars: int) -> str:
    try:
        return p.read_text(encoding="utf-8", errors="replace")[:chars]
    except OSError:
        return ""


def _git_info(root: Path) -> str:
    head = _read_head(root / ".git" / "HEAD", 200).strip()
    if not head:
        return ""
    branch = head.rsplit("/", 1)[-1] if head.startswith("ref:") else head[:10]
    return f"git repository, branch {branch}"


def overview(where: str | Path, refresh: bool = False) -> str:
    idx = index(where, refresh=refresh)
    root = Path(idx.root)
    out = [f"Project {idx.name} at {idx.root}"]
    total_lines = sum(f.lines for f in idx.files.values())
    out.append(f"{len(idx.files)} source files, about {total_lines:,} lines" + (" (stopped at the file limit)" if idx.truncated else ""))
    git = _git_info(root)
    if git:
        out.append(git.capitalize())
    kinds = [desc for m, desc in MARKERS.items() if not m.startswith(".") and (root / m).exists()]
    if kinds:
        out.append("Looks like: " + ", ".join(kinds))
    langs = [f"{lang} {files} files/{lines:,} lines" for lang, files, lines in idx.lang_stats() if lang not in ("binary",)][:8]
    out.append("Languages: " + "; ".join(langs))

    pkg = root / "package.json"
    if pkg.exists():
        try:
            data = json.loads(_read_head(pkg, 200_000))
            scripts = data.get("scripts") or {}
            deps = list((data.get("dependencies") or {}).keys())[:15]
            if scripts:
                out.append("npm scripts: " + ", ".join(f"{k} = {v}"[:90] for k, v in list(scripts.items())[:10]))
            if deps:
                out.append("Main dependencies: " + ", ".join(deps))
        except ValueError:
            pass
    for manifest in ("pyproject.toml", "requirements.txt", "Cargo.toml", "go.mod"):
        if (root / manifest).exists():
            out.append(f"{manifest}:\n" + _indent(_read_head(root / manifest, 900)))
            break

    out.append("Layout:\n" + _indent(_tree(idx)))
    tests = sorted({f.split("/")[0] if "/" in f else f for f in idx.files if re.search(r"(^|/)(tests?|__tests__|spec)(/|$)|(_test|\.test|\.spec|test_)", f)})
    if tests:
        out.append("Tests live in: " + ", ".join(tests[:6]))
    entries = [f for f in idx.files if re.search(r"(^|/)(main|app|index|server|cli|__main__|manage|program)\.(py|ts|tsx|js|go|rs|java|cs|kt)$", f, re.I)]
    if entries:
        out.append("Likely entry points: " + ", ".join(sorted(entries, key=len)[:8]))
    biggest = sorted(idx.files.values(), key=lambda f: -len(f.symbols))[:8]
    if biggest and biggest[0].symbols:
        out.append("Files with the most definitions: " + ", ".join(f"{f.path} ({len(f.symbols)})" for f in biggest if f.symbols))
    for readme in ("README.md", "README.rst", "README.txt", "readme.md"):
        if (root / readme).exists():
            out.append(f"{readme} (start):\n" + _indent(_read_head(root / readme, 1500)))
            break
    out.append("Use code_search, code_symbol, code_outline and code_read to dig in; code_edit to change a file.")
    return "\n".join(out)


def _indent(text: str) -> str:
    return "\n".join("  " + ln for ln in text.strip().splitlines())


def _tree(idx: Index, max_lines: int = 40) -> str:
    counts: dict[str, int] = {}
    for rel in idx.files:
        parts = rel.split("/")
        top = parts[0] + ("/" if len(parts) > 1 else "")
        counts[top] = counts.get(top, 0) + 1
        if len(parts) > 2:
            sub = "/".join(parts[:2]) + "/"
            counts[sub] = counts.get(sub, 0) + 1
    lines = []
    for key in sorted(counts, key=lambda k: (k.rstrip("/").split("/")[0], k.count("/"), k)):
        depth = key.rstrip("/").count("/")
        label = key.rsplit("/", 2)[-2] + "/" if depth and key.endswith("/") else key
        lines.append("  " * depth + (f"{label} ({counts[key]} files)" if key.endswith("/") else label))
        if len(lines) >= max_lines:
            lines.append("...")
            break
    return "\n".join(lines)


# ------------------------------------------------------------------ search


@dataclass
class Hit:
    path: str
    line: int
    text: str


def _text_files(idx: Index, glob: str = "") -> list[FileInfo]:
    files = [f for f in idx.files.values() if f.lang != "binary" and f.size <= MAX_FILE_BYTES]
    if glob:
        pats = [g.strip() for g in glob.split(",") if g.strip()]
        files = [f for f in files if any(fnmatch.fnmatch(f.path, g) or fnmatch.fnmatch(f.path.rsplit("/", 1)[-1], g) for g in pats)]
    return files


def search(where: str | Path, query: str, regex: bool = False, glob: str = "", limit: int = 40, budget_s: float = 8.0) -> tuple[list[Hit], list[list], bool]:
    """(line hits, matching symbol definitions [path, kind, name, line], complete)."""
    if not query.strip():
        raise CodeError("What should I search for?")
    idx = cached_or_build(where)
    root = Path(idx.root)
    try:
        pat = re.compile(query if regex else re.escape(query), re.I)
    except re.error as e:
        raise CodeError(f"That search pattern isn't valid: {e}") from e
    low = query.lower()
    syms = [
        [f.path, s[0], s[1], s[2]]
        for f in idx.files.values()
        for s in f.symbols
        if (pat.search(s[1]) if regex else low in s[1].lower())
    ]
    syms.sort(key=lambda s: (s[2].lower().split(".")[-1] != low, len(s[2])))
    hits: list[Hit] = []
    deadline = time.monotonic() + budget_s
    complete = True
    for f in sorted(_text_files(idx, glob), key=lambda f: (f.path.count("/"), f.path)):
        if time.monotonic() > deadline:
            complete = False
            break
        try:
            text = (root / f.path).read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        if not pat.search(text):
            continue
        for n, line in enumerate(text.splitlines(), 1):
            if pat.search(line):
                hits.append(Hit(f.path, n, line.strip()[:220]))
                if len(hits) >= limit:
                    return hits, syms[:20], complete
    return hits, syms[:20], complete


def find_symbol(where: str | Path, name: str, limit: int = 30) -> tuple[list[list], list[Hit]]:
    """(definitions [path, kind, name, line], references)."""
    name = name.strip()
    if not name:
        raise CodeError("Which function or class?")
    idx = cached_or_build(where)
    short = name.split(".")[-1]
    defs = [
        [f.path, s[0], s[1], s[2]]
        for f in idx.files.values()
        for s in f.symbols
        if s[1] == name or s[1].split(".")[-1] == short
    ]
    pat = re.compile(rf"(?<![\w$]){re.escape(short)}(?![\w$])")
    refs: list[Hit] = []
    def_lines = {(d[0], d[3]) for d in defs}
    root = Path(idx.root)
    deadline = time.monotonic() + 8.0
    for f in _text_files(idx):
        if time.monotonic() > deadline or len(refs) >= limit:
            break
        try:
            text = (root / f.path).read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        if short not in text:
            continue
        for n, line in enumerate(text.splitlines(), 1):
            if (f.path, n) not in def_lines and pat.search(line):
                refs.append(Hit(f.path, n, line.strip()[:200]))
                if len(refs) >= limit:
                    break
    return defs, refs


def file_in_project(path: str, where: str = "") -> tuple[Path, Path]:
    """(absolute file, project root). A relative path is taken inside the project."""
    from .platform_utils import resolve_path

    p = Path(path)
    if not p.is_absolute() and where:
        root = resolve_root(where)
        cand = root / path
        if cand.exists():
            return cand.resolve(), root
    p = resolve_path(path)
    if not p.exists():
        if not where:
            for root in projects():
                cand = Path(root) / path
                if cand.exists():
                    return cand.resolve(), Path(root)
        raise CodeError(f"No such file: {path}")
    return p.resolve(), find_project_root(p.resolve())


def outline(path: str, where: str = "") -> str:
    p, _root = file_in_project(path, where)
    if p.is_dir():
        raise CodeError(f"{p} is a folder; use code_overview for a folder.")
    st = p.stat()
    info = _scan_file(p.parent, p, st)
    if not info.symbols:
        return f"{p} ({info.lang}, {info.lines} lines): I found no functions or classes in it."
    lines = [f"{p} ({info.lang}, {info.lines} lines)"]
    for kind, name, line in info.symbols[:200]:
        lines.append(f"  {line:>5}  {kind:<9} {name}")
    if info.imports:
        lines.append("Imports: " + ", ".join(info.imports[:25]))
    return "\n".join(lines)


def read_lines(path: str, start: int = 1, end: int = 0, where: str = "") -> str:
    p, _root = file_in_project(path, where)
    if p.is_dir():
        raise CodeError(f"{p} is a folder.")
    if p.stat().st_size > MAX_EDIT_BYTES * 2:
        raise CodeError(f"{p.name} is too big to read line by line.")
    raw = p.read_bytes()
    if b"\x00" in raw[:4096]:
        raise CodeError(f"{p.name} is a binary file.")
    rows = raw.decode("utf-8", errors="replace").splitlines()
    start = max(1, int(start or 1))
    end = int(end or 0)
    if end <= 0 or end < start:
        end = start + 199
    end = min(end, len(rows), start + 399)
    body = "\n".join(f"{n:>5}| {rows[n - 1]}" for n in range(start, end + 1))
    more = f"\n... ({len(rows) - end} more lines; read again with start={end + 1})" if end < len(rows) else ""
    return f"{p} lines {start}-{end} of {len(rows)}:\n{body}{more}"


# ------------------------------------------------------------------ editing


@dataclass
class EditPlan:
    path: Path
    before: str
    after: str
    count: int

    def diff(self, max_chars: int = 4000) -> str:
        rel = self.path.name
        d = "".join(
            difflib.unified_diff(
                self.before.splitlines(keepends=True),
                self.after.splitlines(keepends=True),
                fromfile=f"a/{rel}",
                tofile=f"b/{rel}",
                n=2,
            )
        )
        return d if len(d) <= max_chars else d[:max_chars] + "\n... (diff cut short)"


def _check_editable(p: Path) -> None:
    parts = {x.lower() for x in p.parts}
    if ".git" in parts:
        raise CodeError("I won't edit files inside .git.")
    if not p.is_file():
        raise CodeError(f"No such file: {p}. Use write_file to create a new one.")
    if p.stat().st_size > MAX_EDIT_BYTES:
        raise CodeError(f"{p.name} is too big for a safe exact edit.")


def plan_edit(path: str, old: str, new: str, replace_all: bool = False, where: str = "") -> EditPlan:
    p, _root = file_in_project(path, where)
    _check_editable(p)
    raw = p.read_bytes()
    if b"\x00" in raw[:4096]:
        raise CodeError(f"{p.name} is a binary file.")
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError as e:
        raise CodeError(f"{p.name} isn't UTF-8 text, so an exact edit could damage it.") from e
    if old == new:
        raise CodeError("The new text is the same as the old text.")
    if not old:
        raise CodeError("Give me the exact text to replace (copy it from code_read).")
    crlf = "\r\n" in text
    if crlf and "\r\n" not in old:
        old, new = old.replace("\n", "\r\n"), new.replace("\r\n", "\n").replace("\n", "\r\n")
    count = text.count(old)
    if count == 0:
        stripped = [ln.strip() for ln in old.splitlines() if ln.strip()]
        hint = ""
        if stripped:
            first = stripped[0]
            near = [n for n, ln in enumerate(text.splitlines(), 1) if first in ln][:3]
            if near:
                hint = f" Its first line appears near line {', '.join(map(str, near))}; read those lines and copy the text exactly, spaces included."
        raise CodeError(f"I couldn't find that exact text in {p.name}.{hint}")
    if count > 1 and not replace_all:
        raise CodeError(f"That text appears {count} times in {p.name}. Include more surrounding lines so it's unique, or set replace_all.")
    after = text.replace(old, new) if replace_all else text.replace(old, new, 1)
    return EditPlan(p, text, after, count if replace_all else 1)


def apply_edit(plan: EditPlan) -> str:
    current = plan.path.read_bytes().decode("utf-8", errors="replace")  # plan_edit already checked it is UTF-8
    if current != plan.before:
        raise CodeError(f"{plan.path.name} changed while I was editing it. Read it again and retry.")
    tmp = plan.path.with_name(plan.path.name + ".jarvis-tmp")
    tmp.write_bytes(plan.after.encode("utf-8"))
    os.replace(tmp, plan.path)
    return plan.diff()
