"""
Encrypted storage for API keys (Gemini, Claude, OpenAI, Groq...).

Before this, every key sat in plain text in the .env file, where any program, backup or synced folder could read
it. Now keys live in `keys.vault` in the data folder, each one encrypted with Windows DPAPI (CryptProtectData):
only your Windows account on this PC can decrypt it, so a copied file leaks nothing.

How it fits in without changing anything else:
- config.py calls `load_into_env()` right after reading .env, so every module still finds its key in
  os.environ / config exactly as before.
- onboarding.write_env() (the one place that saves settings) hands secret names to `put()` instead of writing
  them into .env.
- On the first start, keys still in .env are moved into the vault and their .env lines replaced by a comment.
  A key you paste into .env by hand later is moved the same way on the next start.

Off Windows (tests, Docker) there is no DPAPI, so nothing is moved and `scheme()` says "none": the self-test
reports that honestly instead of pretending. This module must not import config (config imports it).
"""

from __future__ import annotations

import base64
import ctypes
import json
import logging
import os
import re
import sys
import tempfile
import threading
from pathlib import Path

logger = logging.getLogger(__name__)

_ENTROPY = b"jarvis.keys.v1"
_lock = threading.RLock()
_dir: Path | None = None

# Names that hold a secret. The HUD's own token stays in .env: the HUD reads it from there to connect.
_SECRET_RE = re.compile(r"(_API_KEY|_SECRET|_PASSWORD|_ACCESS_TOKEN)$")
_KEEP_IN_ENV = {"JARVIS_AUTH_TOKEN"}


def is_secret(name: str) -> bool:
    return bool(name) and name not in _KEEP_IN_ENV and bool(_SECRET_RE.search(name))


if sys.platform == "win32":
    from ctypes import wintypes

    class _Blob(ctypes.Structure):
        _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]

    _crypt32 = ctypes.WinDLL("crypt32", use_last_error=True)
    _kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

    def _blob(data: bytes):
        buf = ctypes.create_string_buffer(data, len(data))
        return _Blob(len(data), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char))), buf

    def _call(fn, data: bytes, *desc) -> bytes:
        src, _k1 = _blob(data)
        ent, _k2 = _blob(_ENTROPY)
        out = _Blob()
        if not fn(ctypes.byref(src), *(desc or (None,)), ctypes.byref(ent), None, None, 0x1, ctypes.byref(out)):
            raise OSError(ctypes.get_last_error(), "DPAPI call failed")
        try:
            return ctypes.string_at(out.pbData, out.cbData)
        finally:
            _kernel32.LocalFree(out.pbData)

    def protect(data: bytes) -> bytes:
        return _call(_crypt32.CryptProtectData, data, "Zuvo API key")

    def unprotect(data: bytes) -> bytes:
        return _call(_crypt32.CryptUnprotectData, data)

    SCHEME = "dpapi"
else:

    def protect(data: bytes) -> bytes:
        return data

    def unprotect(data: bytes) -> bytes:
        return data

    SCHEME = "none"


def scheme() -> str:
    """ "dpapi" when keys are encrypted to your Windows account, "none" when this OS has no DPAPI."""
    return SCHEME


def _path() -> Path | None:
    return (_dir / "keys.vault") if _dir else None


def _read() -> dict[str, str]:
    p = _path()
    if not p or not p.exists():
        return {}
    try:
        raw = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        logger.warning("keys.vault unreadable (%s); keys need entering again in Settings", type(e).__name__)
        return {}
    out: dict[str, str] = {}
    stored = raw.get("scheme", SCHEME)
    for name, b64 in (raw.get("items") or {}).items():
        try:
            blob = base64.b64decode(b64)
            out[name] = (unprotect(blob) if stored == "dpapi" else blob).decode("utf-8")
        except Exception as e:  # a vault copied from another PC can't be opened: lose that key, not the rest
            logger.warning("Key %s could not be unlocked on this PC (%s)", name, type(e).__name__)
    return out


def _write(items: dict[str, str]) -> None:
    p = _path()
    if not p:
        return
    data = {
        "v": 1,
        "scheme": SCHEME,
        "items": {k: base64.b64encode(protect(v.encode("utf-8"))).decode("ascii") for k, v in items.items() if v},
    }
    p.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".keys-", dir=str(p.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f)
        try:
            os.chmod(tmp, 0o600)
        except OSError:
            pass
        os.replace(tmp, p)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def enabled() -> bool:
    """Keys go to the vault only where they can really be encrypted."""
    return SCHEME == "dpapi" and _dir is not None


def names() -> list[str]:
    with _lock:
        return sorted(_read())


def put(name: str, value: str) -> None:
    """Save (or, with an empty value, remove) one key."""
    with _lock:
        items = _read()
        if value:
            items[name] = value
        else:
            items.pop(name, None)
        _write(items)


def _strip_from_env(env_file: Path, moved: set[str]) -> None:
    lines = env_file.read_text(encoding="utf-8").splitlines()
    out = []
    for line in lines:
        m = re.match(r"\s*([A-Za-z0-9_]+)\s*=", line)
        if m and m.group(1) in moved:
            out.append(f"# {m.group(1)} is stored encrypted in keys.vault (change it in Settings)")
        else:
            out.append(line)
    env_file.write_text("\n".join(out) + "\n", encoding="utf-8")


def plaintext_in_env(env_file: Path) -> list[str]:
    """Secret names that still have a value in .env (what the security self-test warns about)."""
    try:
        text = env_file.read_text(encoding="utf-8")
    except OSError:
        return []
    found = []
    for line in text.splitlines():
        m = re.match(r"\s*([A-Za-z0-9_]+)\s*=\s*(\S+)", line)
        if m and is_secret(m.group(1)):
            found.append(m.group(1))
    return found


def migrate(env_file: Path) -> list[str]:
    """Move keys that are in plain text in .env into the vault. Returns the names moved."""
    if not enabled() or not env_file.exists():
        return []
    with _lock:
        plain = {}
        for line in env_file.read_text(encoding="utf-8").splitlines():
            m = re.match(r"\s*([A-Za-z0-9_]+)\s*=\s*(.*)$", line)
            if m and is_secret(m.group(1)):
                val = m.group(2).strip().strip('"').strip("'")
                if val:
                    plain[m.group(1)] = val
        if not plain:
            return []
        items = _read()
        items.update(plain)
        _write(items)
        # Only take them out of .env once the vault really holds them.
        back = _read()
        moved = {k for k, v in plain.items() if back.get(k) == v}
        if moved:
            _strip_from_env(env_file, moved)
            logger.info("Moved %d API key(s) from .env into the encrypted key vault.", len(moved))
        return sorted(moved)


def load_into_env(data_dir: Path, env_file: Path | None = None) -> int:
    """Called by config at import: decrypt keys into os.environ (a real environment variable still wins)."""
    global _dir
    _dir = data_dir
    if not enabled():
        return 0
    if env_file is not None and "pytest" not in sys.modules:
        try:
            migrate(env_file)
        except Exception:
            logger.warning("Couldn't move keys out of .env into the vault", exc_info=True)
    n = 0
    for name, value in _read().items():
        if value and not os.environ.get(name):
            os.environ[name] = value
            n += 1
    return n


def set_dir_for_tests(path: Path | None) -> None:
    global _dir
    _dir = path
