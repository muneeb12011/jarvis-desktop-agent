"""
Tamper-evident action log: every action Zuvo takes, approves, refuses or is blocked from, in order.

Each line of `audit_log.jsonl` (data folder) is one JSON record that carries the fingerprint of the line before it
and its own HMAC-SHA256 signature:

    {"seq": 41, "ts": ..., "kind": "action", "tool": "write_file", "ok": true, ..., "prev": "<mac of 40>", "mac": "..."}

So editing, deleting or reordering any line breaks the chain from that point on, and `verify()` says exactly
where. The signing key lives in `audit.key`, encrypted with Windows DPAPI (keystore.protect), so another program
or a copied folder can't re-sign an edited log. Arguments are redacted (no keys or passwords) and shortened; what
is typed into apps is never written. The file rolls over at 8 MB (the old one is kept as audit_log.1.jsonl and the
new file's first line links to it), so the log can't grow forever.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
import os
import secrets
import threading
import time
from pathlib import Path

from . import config, keystore, security

logger = logging.getLogger(__name__)

MAX_BYTES = 8 * 1024 * 1024
_NEVER_LOGGED_ARGS = {"text", "content", "new_text", "old_text", "password", "value", "body", "message"}
_lock = threading.RLock()
_state: dict = {"seq": None, "prev": None, "key": None}


def _dir() -> Path:
    return config.DATA_DIR


def log_path() -> Path:
    return _dir() / "audit_log.jsonl"


def _key() -> bytes:
    if _state["key"]:
        return _state["key"]
    kp = _dir() / "audit.key"
    key = b""
    if kp.exists():
        try:
            key = keystore.unprotect(kp.read_bytes())
        except Exception:
            logger.warning("The action log's signing key can't be unlocked on this account; starting a new chain.")
    if len(key) < 32:
        key = secrets.token_bytes(32)
        try:
            kp.write_bytes(keystore.protect(key))
            os.chmod(kp, 0o600)
        except OSError:
            logger.warning("Couldn't save the action log key", exc_info=True)
    _state["key"] = key
    return key


def _sign(record: dict) -> str:
    body = json.dumps({k: v for k, v in record.items() if k != "mac"}, sort_keys=True, separators=(",", ":"))
    return hmac.new(_key(), body.encode("utf-8"), hashlib.sha256).hexdigest()


def _last(path: Path) -> tuple[int, str]:
    """(seq, mac) of the last line of a log file, or (0, '') for none."""
    try:
        with path.open("rb") as f:
            f.seek(0, os.SEEK_END)
            size = f.tell()
            f.seek(max(0, size - 8192))
            tail = f.read().decode("utf-8", "replace").strip().splitlines()
        for line in reversed(tail):
            try:
                rec = json.loads(line)
                return int(rec.get("seq", 0)), str(rec.get("mac", ""))
            except ValueError:
                continue
    except OSError:
        pass
    return 0, ""


def _clean_args(args: dict | None) -> dict:
    out = {}
    for k, v in (args or {}).items():
        if k in _NEVER_LOGGED_ARGS:
            out[k] = f"[{len(str(v))} chars]"
            continue
        s = v if isinstance(v, int | float | bool) or v is None else security.redact(str(v))[:200]
        out[k] = s
    return out


def record(
    kind: str, tool: str = "", args: dict | None = None, ok: bool | None = None, detail: str = "", source: str = ""
) -> None:
    """Append one signed line. Never raises: the log must not break an action."""
    try:
        with _lock:
            path = log_path()
            if _state["seq"] is None:
                _state["seq"], _state["prev"] = _last(path)
            if path.exists() and path.stat().st_size > MAX_BYTES:
                old = path.with_name("audit_log.1.jsonl")
                os.replace(path, old)
            _state["seq"] += 1
            rec = {
                "seq": _state["seq"],
                "ts": round(time.time(), 3),
                "kind": kind,
                "tool": tool,
                "args": _clean_args(args),
                "ok": ok,
                "detail": security.redact(str(detail))[:300],
                "source": source[:60],
                "prev": _state["prev"] or "",
            }
            rec["mac"] = _sign(rec)
            with path.open("a", encoding="utf-8") as f:
                f.write(json.dumps(rec, separators=(",", ":")) + "\n")
            _state["prev"] = rec["mac"]
    except Exception:
        logger.debug("audit record failed", exc_info=True)


def verify(path: Path | None = None) -> dict:
    """Walk the chain. {"ok", "entries", "problem", "at_seq"}: `problem` names the first broken line."""
    path = path or log_path()
    if not path.exists():
        return {"ok": True, "entries": 0, "problem": "", "at_seq": None}
    prev = None
    n = 0
    with _lock, path.open(encoding="utf-8") as f:
        for lineno, line in enumerate(f, 1):
            line = line.strip()
            if not line:
                continue
            try:
                rec = json.loads(line)
            except ValueError:
                return {
                    "ok": False,
                    "entries": n,
                    "problem": f"line {lineno} is not valid JSON (edited?)",
                    "at_seq": None,
                }
            seq = rec.get("seq")
            if not hmac.compare_digest(str(rec.get("mac", "")), _sign(rec)):
                return {
                    "ok": False,
                    "entries": n,
                    "problem": f"entry {seq} was changed after it was written",
                    "at_seq": seq,
                }
            if prev is not None and rec.get("prev") != prev[1]:
                return {
                    "ok": False,
                    "entries": n,
                    "problem": f"an entry before {seq} was removed or reordered",
                    "at_seq": seq,
                }
            if prev is not None and seq != prev[0] + 1:
                return {
                    "ok": False,
                    "entries": n,
                    "problem": f"entries between {prev[0]} and {seq} are missing",
                    "at_seq": seq,
                }
            prev = (seq, rec.get("mac"))
            n += 1
    return {"ok": True, "entries": n, "problem": "", "at_seq": None}


def recent(limit: int = 50) -> list[dict]:
    path = log_path()
    try:
        lines = path.read_text(encoding="utf-8").strip().splitlines()[-max(1, min(limit, 500)) :]
    except OSError:
        return []
    out = []
    for line in lines:
        try:
            rec = json.loads(line)
            rec.pop("mac", None)
            rec.pop("prev", None)
            out.append(rec)
        except ValueError:
            continue
    return list(reversed(out))


def reset_for_tests() -> None:
    _state.update(seq=None, prev=None, key=None)
