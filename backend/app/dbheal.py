"""Open a SQLite store, and survive one that is damaged.

A power cut, a full disk or a bad sector can leave memory.db, the action log or the job queue unreadable ("file is
not a database", "database disk image is malformed"). Before this, every read of that store raised, so Zuvo could
not start or answer. Now the damaged file is moved aside (never deleted: `<name>.corrupt-<time>`, with its -wal and
-shm), a fresh empty store takes its place, and a warning is logged and kept for Settings. Only definite damage does
this; "database is locked" and other temporary errors are raised as before.
"""

from __future__ import annotations

import logging
import sqlite3
import time
from pathlib import Path

logger = logging.getLogger(__name__)
_DAMAGE = ("file is not a database", "malformed", "disk image", "file is encrypted")
QUARANTINED: list[dict] = []  # what was moved aside this session (shown in Settings > Check everything)


def damaged(e: BaseException) -> bool:
    return isinstance(e, sqlite3.DatabaseError) and any(w in str(e).lower() for w in _DAMAGE)


def quarantine(path: str | Path) -> Path | None:
    p = Path(path)
    if not p.exists():
        return None
    dest = p.with_name(f"{p.name}.corrupt-{time.strftime('%Y%m%d-%H%M%S')}")
    for suffix in ("", "-wal", "-shm"):
        src = Path(str(p) + suffix)
        if src.exists():
            try:
                src.replace(Path(str(dest) + suffix))
            except OSError:
                logger.warning("couldn't move damaged %s aside", src, exc_info=True)
                return None
    logger.warning("%s was damaged; moved aside to %s and started a fresh one", p.name, dest.name)
    QUARANTINED.append({"store": p.name, "moved_to": str(dest), "at": time.time()})
    return dest


def connect(path: str | Path, **kw) -> sqlite3.Connection:
    """sqlite3.connect, plus: a damaged store is moved aside and replaced by an empty one (once)."""
    conn = sqlite3.connect(path, **kw)
    try:
        conn.execute("SELECT count(*) FROM sqlite_master").fetchone()
        return conn
    except sqlite3.DatabaseError as e:
        conn.close()
        if not damaged(e) or str(path) == ":memory:" or not quarantine(path):
            raise
    return sqlite3.connect(path, **kw)
