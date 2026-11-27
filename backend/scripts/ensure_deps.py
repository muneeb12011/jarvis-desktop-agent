"""Keep backend\\venv in step with requirements.txt. start-jarvis.bat runs this before the backend.

Features keep adding packages (the phone's push needs cryptography, documents use pypdf, proof of work uses
playwright), but setup-jarvis.bat only ran once, so the venv quietly fell behind and those features said
"not installed". This checks every requirement against what is installed and installs only what is missing or
too old. When requirements.txt hasn't changed since the last good check it returns at once (a hash stamp in the
venv), so a normal start costs a few milliseconds.

Never fatal: offline, pip failing or a package that won't build leaves a line in logs\\deps.log and Jarvis starts
anyway (each optional feature already explains itself when its package is missing).

    venv\\Scripts\\python.exe scripts\\ensure_deps.py            check, install what's missing
    venv\\Scripts\\python.exe scripts\\ensure_deps.py --check    only report (exit 1 if anything is missing)
    venv\\Scripts\\python.exe scripts\\ensure_deps.py --force    check even if the stamp matches
"""

from __future__ import annotations

import hashlib
import subprocess
import sys
import time
from importlib import metadata
from pathlib import Path

try:  # pip vendors packaging, so this works in a bare venv too
    from packaging.requirements import InvalidRequirement, Requirement
except ImportError:  # pragma: no cover
    from pip._vendor.packaging.requirements import InvalidRequirement, Requirement  # type: ignore[no-redef]

BACKEND = Path(__file__).resolve().parents[1]
REQ_FILES = ("requirements.txt",)
STAMP = Path(sys.prefix) / "jarvis-deps.stamp"
LOG = BACKEND / "logs" / "deps.log"
PIP_TIMEOUT = 15 * 60


def read_requirements(path: Path, seen: set[Path] | None = None) -> list[str]:
    """Requirement lines of a requirements file, following -r includes, without comments or options."""
    seen = seen if seen is not None else set()
    path = path.resolve()
    if path in seen or not path.is_file():
        return []
    seen.add(path)
    out: list[str] = []
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.split(" #", 1)[0].strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith(("-r ", "--requirement ")):
            out += read_requirements(path.parent / line.split(None, 1)[1].strip(), seen)
            continue
        if line.startswith("-"):
            continue  # --index-url and friends: pip's business
        out.append(line)
    return out


def missing(lines: list[str]) -> list[tuple[str, str]]:
    """(requirement line, why) for each requirement that applies to this machine and isn't satisfied."""
    bad: list[tuple[str, str]] = []
    for line in lines:
        try:
            req = Requirement(line)
        except InvalidRequirement:
            continue
        if req.marker is not None and not req.marker.evaluate():
            continue  # e.g. Windows-only packages on another OS, or a Python-version limit
        try:
            have = metadata.version(req.name)
        except metadata.PackageNotFoundError:
            bad.append((line, "not installed"))
            continue
        if req.specifier and not req.specifier.contains(have, prereleases=True):
            bad.append((line, f"have {have}"))
    return bad


def fingerprint() -> str:
    h = hashlib.sha256(sys.version.encode())
    for name in REQ_FILES:
        f = BACKEND / name
        if f.is_file():
            h.update(f.read_bytes())
    return h.hexdigest()


def _log(text: str) -> None:
    try:
        LOG.parent.mkdir(parents=True, exist_ok=True)
        with LOG.open("a", encoding="utf-8") as fh:
            fh.write(f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] {text}\n")
    except OSError:
        pass


def main(argv: list[str]) -> int:
    check_only = "--check" in argv
    stamp = fingerprint()
    if "--force" not in argv and not check_only:
        try:
            if STAMP.read_text(encoding="ascii").strip() == stamp:
                return 0
        except OSError:
            pass
    lines: list[str] = []
    for name in REQ_FILES:
        lines += read_requirements(BACKEND / name)
    todo = missing(lines)
    if check_only:
        for line, why in todo:
            print(f"MISSING {line}  ({why})")
        print("DEPS_OK" if not todo else f"DEPS_MISSING {len(todo)}")
        return 1 if todo else 0
    if todo:
        names = ", ".join(Requirement(line).name for line, _ in todo)
        print(f"Installing packages Jarvis needs since your last setup: {names}")
        _log(f"installing: {[f'{line} ({why})' for line, why in todo]}")
        cmd = [sys.executable, "-m", "pip", "install", "--disable-pip-version-check", "-q", *[line for line, _ in todo]]
        try:
            proc = subprocess.run(cmd, capture_output=True, text=True, timeout=PIP_TIMEOUT)
            _log(f"pip exit {proc.returncode}\n{(proc.stdout or '')[-2000:]}{(proc.stderr or '')[-3000:]}")
        except (OSError, subprocess.TimeoutExpired) as e:
            _log(f"pip did not finish: {e}")
        todo = missing(lines)
        if todo:
            print(f"Some packages could not be installed ({', '.join(Requirement(r).name for r, _ in todo)}). "
                  "Jarvis starts anyway; details in backend\\logs\\deps.log")
            return 0
    try:
        STAMP.write_text(stamp, encoding="ascii")
    except OSError:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
