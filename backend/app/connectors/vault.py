"""
The secret store for Connections (Gmail, Slack, Notion, GitHub...).

Keys and OAuth refresh tokens never go into .env, integrations.json or memory.db. They live in one file,
`connections.vault` in the data folder, and on Windows every entry is encrypted with DPAPI
(CryptProtectData): only your Windows account on this PC can decrypt it, so a copied file, a backup or a
synced folder leaks nothing. Off Windows (tests, the Docker build) entries are stored base64-encoded in a
file only the owner can read, and `scheme()` says so.

Nothing here ever returns a secret to the HUD: `hint()` gives "••••1a2b" for display.
"""

from __future__ import annotations

import base64
import ctypes
import json
import logging
import os
import sys
import tempfile
import threading
from pathlib import Path

from .. import config

logger = logging.getLogger(__name__)

_ENTROPY = b"jarvis.connections.v1"
_lock = threading.RLock()
_cache: dict[str, dict] | None = None


def _path() -> Path:
    return config.DATA_DIR / "connections.vault"


# ---------------------------------------------------------------- DPAPI


if sys.platform == "win32":
    from ctypes import wintypes

    class _Blob(ctypes.Structure):
        _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]

    _crypt32 = ctypes.WinDLL("crypt32", use_last_error=True)
    _kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    _UI_FORBIDDEN = 0x1

    def _blob(data: bytes) -> tuple[_Blob, ctypes.Array]:
        buf = ctypes.create_string_buffer(data, len(data))
        return _Blob(len(data), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char))), buf

    def _call(fn, data: bytes, *desc) -> bytes:
        src, _keep = _blob(data)
        ent, _keep2 = _blob(_ENTROPY)
        out = _Blob()
        if not fn(
            ctypes.byref(src), *(desc or (None,)), ctypes.byref(ent), None, None, _UI_FORBIDDEN, ctypes.byref(out)
        ):
            raise OSError(ctypes.get_last_error(), "DPAPI call failed")
        try:
            return ctypes.string_at(out.pbData, out.cbData)
        finally:
            _kernel32.LocalFree(out.pbData)  # DPAPI allocates the output; free it so nothing leaks

    def _protect(data: bytes) -> bytes:
        return _call(_crypt32.CryptProtectData, data, "Zuvo connection")

    def _unprotect(data: bytes) -> bytes:
        return _call(_crypt32.CryptUnprotectData, data)

    SCHEME = "dpapi"
else:

    def _protect(data: bytes) -> bytes:
        return data

    def _unprotect(data: bytes) -> bytes:
        return data

    SCHEME = "plain"


def scheme() -> str:
    """ "dpapi" (encrypted to your Windows account) or "plain" (owner-only file, non-Windows)."""
    return SCHEME


# ---------------------------------------------------------------- file


def _load() -> dict[str, dict]:
    global _cache
    if _cache is not None:
        return _cache
    items: dict[str, dict] = {}
    p = _path()
    if p.exists():
        try:
            raw = json.loads(p.read_text(encoding="utf-8"))
            stored_scheme = raw.get("scheme", SCHEME)
            for cid, b64 in (raw.get("items") or {}).items():
                try:
                    blob = base64.b64decode(b64)
                    plain = _unprotect(blob) if stored_scheme == "dpapi" else blob
                    items[cid] = json.loads(plain.decode("utf-8"))
                except Exception as e:  # one bad entry (e.g. vault copied from another PC) must not lose the rest
                    logger.warning(
                        "Connection %s could not be unlocked (%s); it needs reconnecting", cid, type(e).__name__
                    )
        except (OSError, ValueError) as e:
            logger.warning("connections.vault unreadable: %s", e)
    _cache = items
    return items


def _save(items: dict[str, dict]) -> None:
    out = {
        "v": 1,
        "scheme": SCHEME,
        "items": {
            cid: base64.b64encode(_protect(json.dumps(val, separators=(",", ":")).encode("utf-8"))).decode("ascii")
            for cid, val in items.items()
        },
    }
    p = _path()
    p.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".vault-", dir=str(p.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(out, f)
        if SCHEME == "plain":
            os.chmod(tmp, 0o600)
        os.replace(tmp, p)  # atomic: a crash mid-write never leaves a half-written vault
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


# ---------------------------------------------------------------- API


def get(cid: str) -> dict:
    with _lock:
        return dict(_load().get(cid) or {})


def put(cid: str, values: dict) -> None:
    with _lock:
        items = dict(_load())
        items[cid] = dict(values)
        _save(items)
        _load()[cid] = dict(values)


def remove(cid: str) -> bool:
    with _lock:
        items = dict(_load())
        if cid not in items:
            return False
        items.pop(cid)
        _save(items)
        _load().pop(cid, None)
        return True


def ids() -> list[str]:
    with _lock:
        return list(_load())


def hint(value: str) -> str:
    if not value:
        return ""
    return "••••" + value[-4:] if len(value) > 8 else "••••"


def reset_cache() -> None:
    """Tests: forget what was read so the next call reads the file again."""
    global _cache
    with _lock:
        _cache = None
