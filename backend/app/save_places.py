"""
Where Zuvo saves the files he makes. Settings > Save locations (or "save my downloads to D:/Inbox").

One place per kind of file. Every part of Zuvo that creates files asks here instead of hard-coding a folder:

    files        notes, reports and documents he writes when you don't name a folder (write_file, background jobs)
    downloads    download_file when you don't say where
    screenshots  save_screenshot
    meetings     meeting notes (Markdown)
    exports      CSV exports, such as leads
    attachments  files your phone sends to the PC

Defaults match what Zuvo always did. Your choices live in memory.db (kv "save_places"), so they survive restarts
and updates. In any path, "jarvis/..." means the files folder, so "jarvis/report.md" lands where you chose.
"""

from __future__ import annotations

import json
import logging
import os
import uuid
from pathlib import Path

from . import config

logger = logging.getLogger(__name__)

KV_KEY = "save_places"

# id -> (label, what goes there)
PLACES: dict[str, tuple[str, str]] = {
    "files": ("Files he makes", "Notes, reports and documents he writes when you don't name a folder."),
    "downloads": ("Downloads", "Files he downloads from a link when you don't say where."),
    "screenshots": ("Screenshots", "Screenshots he saves for you."),
    "meetings": ("Meeting notes", "Summaries and transcripts of meetings he takes notes in."),
    "exports": ("Exports", "Spreadsheets (CSV) he exports, such as leads."),
    "attachments": ("Files from your phone", "Files you send from the phone app (kept for two weeks)."),
}

_BLOCKED_PARTS = {"windows", "program files", "program files (x86)", "programdata", "$recycle.bin", "system32"}


class PlaceError(Exception):
    pass


def default(kind: str) -> Path:
    from .platform_utils import resolve_path

    if kind == "files":
        return resolve_path("documents") / "Jarvis"  # folder kept from before the rename, so old and new files stay together
    if kind == "downloads":
        return resolve_path("downloads")
    if kind == "screenshots":
        return resolve_path("pictures") / "Jarvis"  # folder kept from before the rename, so old and new files stay together
    if kind == "meetings":
        from . import meeting

        return meeting.default_notes_dir()
    if kind == "exports":
        return config.DATA_DIR / "exports"
    if kind == "attachments":
        return config.DATA_DIR / "attachments"
    raise PlaceError(f"Unknown kind of file: {kind!r}. Use one of: {', '.join(PLACES)}.")


def _stored() -> dict[str, str]:
    from . import memory

    try:
        data = json.loads(memory.kv_get(KV_KEY, "{}") or "{}")
        return {k: v for k, v in data.items() if k in PLACES and isinstance(v, str) and v}
    except (ValueError, Exception):
        return {}


def override(kind: str) -> Path | None:
    """The folder you chose for this kind, or None when it's the default."""
    raw = _stored().get(kind)
    return Path(raw) if raw else None


def get(kind: str) -> Path:
    if kind not in PLACES:
        raise PlaceError(f"Unknown kind of file: {kind!r}. Use one of: {', '.join(PLACES)}.")
    return override(kind) or default(kind)


def listing() -> list[dict]:
    chosen = _stored()
    out = []
    for kind, (label, hint) in PLACES.items():
        d = str(default(kind))
        out.append({"id": kind, "label": label, "hint": hint, "path": chosen.get(kind) or d, "default": d, "custom": kind in chosen})
    return out


def _check(path: Path) -> Path:
    if not path.is_absolute():
        raise PlaceError("Give me a full folder path, like D:/Work/Jarvis.")
    low = {p.lower() for p in path.parts}
    if low & _BLOCKED_PARTS:
        raise PlaceError("I won't save into Windows or program folders. Pick a folder of your own.")
    if path.exists() and not path.is_dir():
        raise PlaceError(f"{path} is a file, not a folder.")
    try:
        path.mkdir(parents=True, exist_ok=True)
        probe = path / f".jarvis-write-test-{uuid.uuid4().hex[:6]}"
        probe.write_text("ok", encoding="utf-8")
        probe.unlink()
    except OSError as e:
        raise PlaceError(f"I can't write to {path}: {e.strerror or e}.") from e
    return path


def set_place(kind: str, folder: str) -> Path:
    """Choose a folder for a kind of file; an empty folder puts it back to the default. Returns the folder now used."""
    from . import memory
    from .platform_utils import resolve_path

    if kind not in PLACES:
        raise PlaceError(f"Unknown kind of file: {kind!r}. Use one of: {', '.join(PLACES)}.")
    data = _stored()
    folder = (folder or "").strip().strip('"')
    if not folder or folder.lower() == "default":
        data.pop(kind, None)
        memory.kv_set(KV_KEY, json.dumps(data))
        return default(kind)
    expanded = os.path.expanduser(os.path.expandvars(folder))
    first = expanded.replace("\\", "/").split("/", 1)[0].lower()
    from .platform_utils import _KNOWN_FOLDERS

    if not Path(expanded).is_absolute() and first not in _KNOWN_FOLDERS:
        raise PlaceError("Give me a full folder path, like D:/Work/Jarvis.")
    path = _check(resolve_path(expanded).resolve())
    if path == default(kind).resolve():
        data.pop(kind, None)
    else:
        data[kind] = str(path)
    memory.kv_set(KV_KEY, json.dumps(data))
    logger.info("Save location for %s is now %s", kind, path)
    return path


def restore(snapshot: dict[str, str]) -> None:
    from . import memory

    memory.kv_set(KV_KEY, json.dumps({k: v for k, v in snapshot.items() if k in PLACES}))


def snapshot() -> dict[str, str]:
    return dict(_stored())


def prompt_line() -> str:
    try:
        return (
            f"- When you create a file and the user didn't say where, save it in {get('files')} (you can write "
            f"'jarvis/<name>' as the path). Downloads go to {get('downloads')} unless asked otherwise. Say where you saved it."
        )
    except Exception:
        return ""
