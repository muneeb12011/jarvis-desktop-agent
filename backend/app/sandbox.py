"""
Rehearsal: try file changes on shadow copies first, so nothing real changes until the proof is approved.

While a rehearsal is bound to the current thread (see `bound`), every path the file tools resolve through
platform_utils.resolve_path is redirected into a shadow folder:

- a file the tool is about to change is copied into the shadow first (its hash is kept in the manifest);
- a folder the tool works on is mirrored into the shadow, up to a size budget;
- a new file or folder is simply created in the shadow.

At the end, `changes()` compares the shadow with the manifest and says exactly what would happen to the real
disk (create, modify, move, delete, new folder), with hashes. `commit()` then applies those changes to the real
files, but only if none of the originals changed since the rehearsal, never into a system location, and with an
undo journal entry. Deleted files go to the undo trash, never away for good.

Nothing here runs a model or the GUI. The shadow lives in the temp folder, outside Zuvo's data folder (which
the file tools refuse to touch).
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import logging
import os
import shutil
import tempfile
import threading
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path

logger = logging.getLogger(__name__)

# Tools whose every effect goes through resolve_path, so a shadow copy captures all of it.
REHEARSABLE = frozenset(
    {"write_file", "make_folder", "copy_path", "move_path", "rename_path", "organize_folder", "enter_rows", "check_data"}
)
# Look-ups that should see the rehearsal's world (so "list the folder" after a move shows the move).
READS = frozenset({"list_dir", "read_file", "find_files", "read_table", "read_document", "search_documents"})

MAX_FILES_PER_DIR = 3000
MAX_BYTES_PER_DIR = 400 * 1024 * 1024
MAX_BYTES_TOTAL = 1024 * 1024 * 1024
TEXT_EXT = {
    ".txt", ".md", ".csv", ".tsv", ".json", ".py", ".js", ".ts", ".tsx", ".html", ".css", ".xml", ".yml", ".yaml",
    ".ini", ".cfg", ".toml", ".log", ".bat", ".cmd", ".ps1", ".sql", ".rtf", ".env", ".java", ".c", ".cpp", ".h",
    ".cs", ".go", ".rs", ".rb", ".php", ".sh",
}


WIN_PATH_LIMIT = 259  # MAX_PATH less the terminating NUL; long-path support is off on most PCs


def root_dir() -> Path:
    return Path(os.environ.get("JARVIS_REHEARSAL_DIR") or (Path(tempfile.gettempdir()) / "jarvis-rehearsal"))


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _norm(p: Path) -> str:
    return os.path.normcase(os.path.normpath(str(p)))


def _abs(p: Path) -> Path:
    try:
        return Path(os.path.abspath(p))
    except (OSError, ValueError):
        return p


class RehearsalError(Exception):
    pass


@dataclass
class Rehearsal:
    id: str
    goal: str = ""
    root: Path = field(default_factory=Path)
    manifest: dict[str, dict] = field(default_factory=dict)  # real path key -> {path, sha, size, mtime}
    full_dirs: dict[str, str] = field(default_factory=dict)  # real dir key -> real path (mirrored completely)
    mirrored_dirs: dict[str, str] = field(default_factory=dict)  # every real dir that existed inside a full dir
    thin_dirs: dict[str, str] = field(default_factory=dict)  # real dir key -> real path (exists, not mirrored)
    too_big: set[str] = field(default_factory=set)
    bytes_copied: int = 0
    limits: list[str] = field(default_factory=list)  # where the size budget meant a folder wasn't mirrored
    tools: list[str] = field(default_factory=list)  # rehearsed tool calls, in order (for the proof)
    live: list[str] = field(default_factory=list)  # things done for real during the run (not rehearsed)
    created: float = field(default_factory=time.time)
    lock: threading.RLock = field(default_factory=threading.RLock, repr=False)

    @classmethod
    def start(cls, goal: str = "") -> Rehearsal:
        rid = time.strftime("%Y%m%d-%H%M%S-") + uuid.uuid4().hex[:6]
        r = cls(rid, goal, root_dir() / rid)
        (r.root / "fs").mkdir(parents=True, exist_ok=True)
        return r

    # ------------------------------------------------------------------ path mapping

    @property
    def fs(self) -> Path:
        return self.root / "fs"

    def shadow(self, real: Path) -> Path:
        real = _abs(real)
        drive = real.drive.rstrip(":").replace("\\", "_").replace("/", "_") or "_"
        rest = Path(str(real)[len(real.anchor):]) if real.anchor else real
        sp = self.fs / drive / rest
        if os.name == "nt" and len(str(sp)) >= WIN_PATH_LIMIT:
            # The shadow sits under %TEMP%\jarvis-rehearsal\<id>\fs, about 70 characters deeper than the real
            # file. Past Windows' 260-character limit the copy fails with a confusing "file not found", so say why.
            raise RehearsalError(
                f"{real.name} sits too deep in folders to rehearse on Windows (path too long). "
                "Ask me to do it for real instead, or move it to a shorter folder"
            )
        return sp

    def real_of(self, shadow: Path) -> Path | None:
        try:
            rel = _abs(shadow).relative_to(_abs(self.fs))
        except ValueError:
            return None
        parts = rel.parts
        if not parts:
            return None
        drive, rest = parts[0], parts[1:]
        if os.name == "nt" and drive != "_":
            base = Path(f"{drive}:\\")
        else:
            base = Path("/")
        return base.joinpath(*rest)

    def is_shadow(self, p: Path) -> bool:
        return self.real_of(p) is not None

    def unshadow_text(self, text: str) -> str:
        """Tool results mention shadow paths; show the person (and the model) the real ones."""
        if not text or not self.fs.is_dir():
            return text
        for d in self.fs.iterdir():
            real_base = "/" if d.name == "_" else (f"{d.name}:\\" if os.name == "nt" else "/")
            for prefix in {str(d) + os.sep, str(d).replace("\\", "/") + "/"}:
                text = text.replace(prefix, real_base)
            text = text.replace(str(d), real_base.rstrip("\\/") or "/")
        return text

    def _under_full(self, real: Path) -> bool:
        key = _norm(real)
        for d in self.full_dirs:
            if key == d or key.startswith(d.rstrip(os.sep) + os.sep):
                return True
        return False

    def _tracked(self, real: Path) -> bool:
        return _norm(real) in self.manifest or self._under_full(real) or self.shadow(real).exists()

    def map(self, real: Path, write: bool) -> Path:
        """Where a tool should look for (or put) `real` during the rehearsal."""
        with self.lock:
            if self.is_shadow(real):
                return real
            real = _abs(real)
            if str(real).startswith(("\\\\", "//")):
                raise RehearsalError("network folders can't be rehearsed in the sandbox")
            sp, key = self.shadow(real), _norm(real)
            if key in self.thin_dirs:
                if not write and key not in self.too_big:
                    self._mirror_dir(real)  # about to be listed or searched: mirror it so what it shows is true
                return sp
            if key in self.manifest or self._under_full(real) or sp.exists():
                return sp
            if not write:
                return real  # untouched so far: the real thing is what the rehearsal would see too
            if real.is_file():
                self._copy_file(real, sp)
            elif real.is_dir():
                self._mirror_dir(real)
            self._ensure_parents(real)
            return sp

    def _ensure_parents(self, real: Path) -> None:
        cur = real.parent
        chain = []
        while cur != cur.parent and not self.shadow(cur).exists():
            chain.append(cur)
            cur = cur.parent
        for d in reversed(chain):
            self.shadow(d).mkdir(parents=True, exist_ok=True)
            if d.is_dir() and _norm(d) not in self.full_dirs and not self._under_full(d):
                self.thin_dirs[_norm(d)] = str(d)

    def _copy_file(self, real: Path, sp: Path) -> None:
        st = real.stat()
        if self.bytes_copied + st.st_size > MAX_BYTES_TOTAL:
            raise RehearsalError(f"{real.name} is too big to rehearse in the sandbox")
        sp.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(real, sp)
        self.bytes_copied += st.st_size
        self.manifest[_norm(real)] = {"path": str(real), "sha": sha256(real), "size": st.st_size, "mtime": st.st_mtime}

    def _mirror_dir(self, real: Path) -> None:
        key = _norm(real)
        if key in self.full_dirs or self._under_full(real):
            return
        files, total, dirs = [], 0, [real]
        for base, dnames, fnames in os.walk(real):
            for d in dnames:
                dirs.append(Path(base) / d)
            for f in fnames:
                p = Path(base) / f
                if _norm(p) in self.manifest:
                    continue
                try:
                    total += p.stat().st_size
                except OSError:
                    continue
                files.append(p)
                if len(files) > MAX_FILES_PER_DIR or total > MAX_BYTES_PER_DIR:
                    break
            if len(files) > MAX_FILES_PER_DIR or total > MAX_BYTES_PER_DIR:
                break
        if len(files) > MAX_FILES_PER_DIR or total > MAX_BYTES_PER_DIR or self.bytes_copied + total > MAX_BYTES_TOTAL:
            self.shadow(real).mkdir(parents=True, exist_ok=True)
            self.thin_dirs[key] = str(real)
            self.too_big.add(key)
            note = f"{real} is too big to mirror ({len(files)}+ files), so only what was touched was copied"
            if note not in self.limits:
                self.limits.append(note)
            return
        for d in dirs:
            self.shadow(d).mkdir(parents=True, exist_ok=True)
            self.mirrored_dirs[_norm(d)] = str(d)
        for p in files:
            # Files changed by an earlier call keep their shadow version.
            sp = self.shadow(p)
            if sp.exists():
                continue
            self._copy_file(p, sp)
        # Anything the shadow already had (made earlier in this run) stays; the folder is now fully mirrored.
        self.full_dirs[key] = str(real)
        self.thin_dirs.pop(key, None)

    # ------------------------------------------------------------------ what changed

    def changes(self) -> list[dict]:
        """What committing would do to the real disk, from the shadow and the manifest alone."""
        with self.lock:
            return compute_changes(self.fs, self.manifest, self.mirrored_dirs, self.thin_dirs, self.real_of)

    def state(self) -> dict:
        """Everything an outside checker needs to recompute the changes on its own."""
        return {
            "id": self.id,
            "goal": self.goal,
            "fs": str(self.fs),
            "manifest": self.manifest,
            "mirrored_dirs": self.mirrored_dirs,
            "thin_dirs": self.thin_dirs,
            "limits": self.limits,
            "tools": self.tools,
            "live": self.live,
        }

    def save(self) -> Path:
        path = self.root / "rehearsal.json"
        path.write_text(json.dumps(self.state(), indent=1), encoding="utf-8")
        return path

    @classmethod
    def load(cls, root: Path) -> Rehearsal:
        data = json.loads((root / "rehearsal.json").read_text(encoding="utf-8"))
        r = cls(data["id"], data.get("goal", ""), root)
        r.manifest = data.get("manifest", {})
        r.mirrored_dirs = data.get("mirrored_dirs", {})
        r.thin_dirs = data.get("thin_dirs", {})
        r.limits = data.get("limits", [])
        r.tools = data.get("tools", [])
        r.live = data.get("live", [])
        return r

    def discard(self) -> None:
        shutil.rmtree(self.root, ignore_errors=True)


def real_of_fs(fs: Path, shadow: Path) -> Path | None:
    return Rehearsal("x", root=fs.parent).real_of(shadow)


def compute_changes(fs: Path, manifest: dict, mirrored_dirs: dict, thin_dirs: dict, real_of=None) -> list[dict]:
    """Shared by the agent and the independent checker (proof_judge runs this in its own process)."""
    real_of = real_of or (lambda p: real_of_fs(fs, p))
    out: list[dict] = []
    seen_shadow: set[str] = set()
    gone: dict[str, dict] = {}  # sha -> manifest entry of a file that disappeared (maybe moved)
    for m in manifest.values():
        real = Path(m["path"])
        sp = _shadow_for(fs, real)
        seen_shadow.add(_norm(sp))
        if not sp.exists():
            gone.setdefault(m["sha"], m)
            out.append({"op": "delete", "path": str(real), "sha": m["sha"], "size": m["size"]})
        elif sp.is_file():
            new_sha = sha256(sp)
            if new_sha != m["sha"]:
                out.append(
                    {"op": "modify", "path": str(real), "sha_before": m["sha"], "sha": new_sha, "size": sp.stat().st_size, "shadow": str(sp)}
                )
    created_dirs = []
    for base, dnames, fnames in os.walk(fs):
        for d in dnames:
            sp = Path(base) / d
            real = real_of(sp)
            if real is not None and not real.exists():
                created_dirs.append(str(real))
        for f in fnames:
            sp = Path(base) / f
            if _norm(sp) in seen_shadow:
                continue
            real = real_of(sp)
            if real is None:
                continue
            sha = sha256(sp)
            change = {"op": "create", "path": str(real), "sha": sha, "size": sp.stat().st_size, "shadow": str(sp)}
            if real.exists():
                change["conflict"] = True  # something is there that the rehearsal never saw: it lands beside it
            out.append(change)
    # A delete and a create of the same content is a move (cheaper, keeps dates, and reads better on the proof).
    moves = []
    for c in out:
        if c["op"] == "create" and c["sha"] in gone:
            src = gone.pop(c["sha"])
            moves.append((c, src))
    for c, src in moves:
        out = [x for x in out if not (x["op"] == "delete" and x["path"] == src["path"])]
        c["op"] = "move"
        c["from"] = src["path"]
    # Folders: new ones (only list those not implied by a new file inside), and mirrored ones now gone.
    file_paths = [c["path"] for c in out if c["op"] in ("create", "move", "modify")]
    for d in sorted(created_dirs):
        prefix = d.rstrip("\\/") + os.sep
        if not any(p.startswith(prefix) for p in file_paths) and not any(
            x != d and x.startswith(prefix) for x in created_dirs
        ):
            out.append({"op": "mkdir", "path": d})
    for d in mirrored_dirs.values():
        if not _shadow_for(fs, Path(d)).exists():
            out.append({"op": "rmdir", "path": d})
    for d in thin_dirs.values():
        if not _shadow_for(fs, Path(d)).exists():
            out.append({"op": "unsafe", "path": d, "detail": "a folder too big to mirror was moved or removed"})
    order = {"mkdir": 0, "move": 1, "create": 2, "modify": 3, "delete": 4, "rmdir": 5, "unsafe": 6}
    out.sort(key=lambda c: (order.get(c["op"], 9), c["path"]))
    return out


def _shadow_for(fs: Path, real: Path) -> Path:
    return Rehearsal("x", root=fs.parent).shadow(real)


# ---------------------------------------------------------------------- binding to the tool's thread

_local = threading.local()


def current() -> Rehearsal | None:
    return getattr(_local, "rehearsal", None)


@contextlib.contextmanager
def bound(rehearsal: Rehearsal | None, write: bool):
    """Redirect resolve_path into `rehearsal` on this thread while a tool runs."""
    if rehearsal is None:
        yield
        return
    prev = (getattr(_local, "rehearsal", None), getattr(_local, "write", False))
    _local.rehearsal, _local.write = rehearsal, write
    try:
        yield
    finally:
        _local.rehearsal, _local.write = prev


def redirect(p: Path) -> Path:
    """Called by resolve_path: the real path, or its shadow while a rehearsal is bound to this thread."""
    r = current()
    if r is None:
        return p
    try:
        return r.map(p, bool(getattr(_local, "write", False)))
    except RehearsalError:
        raise
    except Exception:
        logger.exception("rehearsal mapping failed for %s", p)
        raise RehearsalError(f"couldn't copy {p} into the sandbox") from None


def rehearsable(tool, args: dict) -> bool:
    if tool is None or tool.name not in REHEARSABLE or tool.source != "builtin":
        return False
    if tool.name == "organize_folder" and args.get("dry_run", True):
        return False  # a preview changes nothing
    if tool.name == "check_data" and not args.get("save_to"):
        return False
    return True


# ---------------------------------------------------------------------- commit

class CommitError(Exception):
    pass


def _blocked(real: Path) -> str | None:
    from .tools.filemgmt import _blocked as fm_blocked

    return fm_blocked(real)


def _unique(p: Path) -> Path:
    if not p.exists():
        return p
    for i in range(1, 1000):
        cand = p.with_name(f"{p.stem} ({i}){p.suffix}")
        if not cand.exists():
            return cand
    raise CommitError(f"Too many files called {p.name}")


def preflight(r: Rehearsal, changes: list[dict]) -> list[str]:
    """Reasons the commit must not go ahead. Empty means it's safe to apply."""
    problems = []
    for c in changes:
        if c["op"] == "unsafe":
            problems.append(f"{c['path']}: {c['detail']}")
            continue
        for key in ("path", "from"):
            if c.get(key):
                why = _blocked(Path(c[key]))
                if why:
                    problems.append(f"{c[key]} is {why}, which Zuvo never changes")
        src = c.get("from") if c["op"] == "move" else (c["path"] if c["op"] in ("modify", "delete") else None)
        if src:
            m = r.manifest.get(_norm(Path(src)))
            p = Path(src)
            if not m or not p.is_file():
                problems.append(f"{src} is no longer there")
            elif p.stat().st_size != m["size"] or (abs(p.stat().st_mtime - m["mtime"]) > 0.01 and sha256(p) != m["sha"]):
                problems.append(f"{src} changed after the rehearsal")
    return problems


def commit(r: Rehearsal, changes: list[dict] | None = None) -> dict:
    """Apply a rehearsal to the real disk. Returns {applied, undo, after} or raises CommitError."""
    from . import undo

    changes = r.changes() if changes is None else changes
    problems = preflight(r, changes)
    if problems:
        raise CommitError("; ".join(problems[:5]))
    stamp = uuid.uuid4().hex[:10]
    trash = undo.UNDO_DIR / "trash" / f"proof-{stamp}"
    backups = undo.UNDO_DIR / "files" / f"proof-{stamp}"
    record: dict = {"created": [], "moves": [], "restored": [], "trashed": [], "created_dirs": [], "removed_dirs": []}
    applied: list[dict] = []
    for c in changes:
        op, real = c["op"], Path(c["path"])
        if op == "mkdir":
            made = []
            cur = real
            while not cur.exists():
                made.append(str(cur))
                cur = cur.parent
            real.mkdir(parents=True, exist_ok=True)
            record["created_dirs"] += made
        elif op in ("create", "move"):
            made, cur = [], real.parent
            while not cur.exists():
                made.append(str(cur))
                cur = cur.parent
            real.parent.mkdir(parents=True, exist_ok=True)
            record["created_dirs"] += made
            target = _unique(real)
            if op == "move":
                shutil.move(c["from"], target)
                record["moves"].append({"from": c["from"], "to": str(target)})
            else:
                shutil.copy2(c["shadow"], target)
                record["created"].append(str(target))
            c = {**c, "path": str(target)}
        elif op == "modify":
            b = backups / uuid.uuid4().hex[:8] / real.name
            b.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(real, b)
            shutil.copy2(c["shadow"], real)
            record["restored"].append({"path": str(real), "backup": str(b)})
        elif op == "delete":
            t = trash / uuid.uuid4().hex[:8] / real.name
            t.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(real), t)
            record["trashed"].append({"path": str(real), "trash": str(t)})
        elif op == "rmdir":
            with contextlib.suppress(OSError):
                for sub in sorted(real.rglob("*"), key=lambda p: -len(p.parts)):
                    if sub.is_dir():
                        sub.rmdir()
                real.rmdir()
                record["removed_dirs"].append(str(real))
        applied.append(c)
    # Proof that the real disk now matches what was approved.
    after = []
    for c in applied:
        if c["op"] in ("create", "move", "modify"):
            p = Path(c["path"])
            ok = p.is_file() and sha256(p) == c["sha"]
            after.append({"path": str(p), "ok": ok})
    entry = None
    with contextlib.suppress(Exception):
        entry = undo.commit(undo.Pending("proof_commit", {}, undo.SPECS.get("proof_commit")), None, {"path": r.goal[:80]}, True, "", record)
    return {"applied": applied, "after": after, "undo_id": entry, "record": record}


def undo_commit(d: dict) -> str:
    """Reverse a committed rehearsal (registered in undo.SPECS as proof_commit)."""
    notes = []
    for path in d.get("created", []):
        p = Path(path)
        if p.exists():
            from . import undo

            t = undo.UNDO_DIR / "trash" / f"{int(time.time())}-{p.name}"
            t.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(p), t)
    if d.get("created"):
        notes.append(f"Removed {len(d['created'])} new file(s)")
    back = 0
    for mv in reversed(d.get("moves", [])):
        src, dst = Path(mv["from"]), Path(mv["to"])
        if dst.exists() and not src.exists():
            src.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(dst), str(src))
            back += 1
    if d.get("moves"):
        notes.append(f"Moved {back} of {len(d['moves'])} back")
    for r in d.get("restored", []):
        if Path(r["backup"]).exists():
            shutil.copy2(r["backup"], r["path"])
    if d.get("restored"):
        notes.append(f"Restored {len(d['restored'])} changed file(s)")
    for t in d.get("trashed", []):
        if Path(t["trash"]).exists() and not Path(t["path"]).exists():
            Path(t["path"]).parent.mkdir(parents=True, exist_ok=True)
            shutil.move(t["trash"], t["path"])
    if d.get("trashed"):
        notes.append(f"Brought back {len(d['trashed'])} removed file(s)")
    for folder in d.get("removed_dirs", []):
        Path(folder).mkdir(parents=True, exist_ok=True)
    for folder in sorted(d.get("created_dirs", []), key=len, reverse=True):
        with contextlib.suppress(OSError):
            Path(folder).rmdir()
    return ". ".join(notes) + "." if notes else "Nothing needed putting back."


def prune(days: int = 7) -> None:
    base = root_dir()
    if not base.is_dir():
        return
    cutoff = time.time() - days * 86400
    for d in base.iterdir():
        with contextlib.suppress(OSError):
            if d.is_dir() and d.stat().st_mtime < cutoff:
                shutil.rmtree(d, ignore_errors=True)
