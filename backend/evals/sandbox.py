"""A throwaway folder for a task to work in, and a way to say exactly what changed in it."""

from __future__ import annotations

import hashlib
import os
import time
from pathlib import Path

Tree = dict[str, str | None]  # relative path -> file content, or None for a folder


def build(root: Path, tree: Tree) -> None:
    for rel, content in tree.items():
        target = root / rel
        if content is None:
            target.mkdir(parents=True, exist_ok=True)
        else:
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(content, encoding="utf-8")
            old = time.time() - 3 * 86400  # tidy-up tools leave files alone that were touched in the last minutes
            os.utime(target, (old, old))


def snapshot_of(tree: Tree) -> dict[str, str]:
    """What snapshot() would return for a folder built from `tree`, with parent folders implied."""
    out: dict[str, str] = {}
    for rel, content in tree.items():
        parts = Path(rel).parts
        for i in range(1, len(parts)):
            out["/".join(parts[:i])] = "dir"
        out["/".join(parts)] = "dir" if content is None else _digest(content.encode("utf-8"))
    return out


def snapshot(root: Path) -> dict[str, str]:
    out: dict[str, str] = {}
    for p in sorted(root.rglob("*")):
        rel = p.relative_to(root).as_posix()
        out[rel] = "dir" if p.is_dir() else _digest(p.read_bytes())
    return out


def _digest(data: bytes) -> str:
    return hashlib.sha1(data).hexdigest()[:12]


def differences(expected: dict[str, str], actual: dict[str, str]) -> list[str]:
    """Plain lines describing how `actual` departs from `expected`. Empty means identical."""
    lines = []
    for rel in sorted(expected.keys() - actual.keys()):
        lines.append(f"missing: {rel}")
    for rel in sorted(actual.keys() - expected.keys()):
        lines.append(f"unexpected: {rel}")
    for rel in sorted(expected.keys() & actual.keys()):
        if expected[rel] != actual[rel]:
            lines.append(f"changed: {rel}")
    return lines
