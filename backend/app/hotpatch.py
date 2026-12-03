"""Signed hot patches: fix Zuvo's backend without a new installer (LAUNCH.md, "Hot patches").

How a patch travels
  1. On your PC, `python tools/make_patch.py backend/app/x.py ...` builds patch.zip and patch.json (the patch
     number, the app version it is for, and the SHA-256 of the zip and of every file), and signs patch.json with
     your private Ed25519 key. The key never leaves your PC. Its public half ships inside the app
     (app/patch_pubkey.txt).
  2. You upload patch.json, patch.json.sig and patch.zip to the GitHub release tagged "hotpatches".
  3. Installed copies check every 6 hours. A patch is downloaded only when its signature verifies against the
     built-in public key, it is for exactly this app version, its number is newer than the last one applied,
     and every file is inside backend/app, backend/evals or (from 4.0.0-beta.2) the HUD's app/dist. Then the zip's hash is checked, and every file's
     hash is checked too. The patch is then staged, nothing is changed yet, and the user sees "Update ready,
     applies on the next restart".
  4. At the next backend start (runtime.ts runs `python -m app.hotpatch boot` first), the staged files are
     swapped in: each original is backed up, each new file is written next to its target and moved over it
     with os.replace (atomic on the same drive). The patch is now "on trial".
  5. The backend marks the patch good once it has been up for 20 seconds. If it never gets there in three
     starts in a row (it crashes at import, or straight after), the next boot restores the backups and puts
     the patch on a "bad" list so it isn't tried again.

Only installed copies patch themselves (ZUVO_PACKAGED=1, set by runtime.ts). A source checkout never changes
under you. A full installer update replaces the backend folder and starts a new version, so old patches
simply stop applying. requirements*.txt can't be patched: new packages need a full update.

JARVIS_HOTPATCH=off turns it off. JARVIS_PATCH_URL points at another folder holding the three files.
"""

from __future__ import annotations

import base64
import hashlib
import io
import json
import logging
import os
import re
import shutil
import sys
import threading
import time
import zipfile
from pathlib import Path

from . import config

logger = logging.getLogger(__name__)

BACKEND = Path(__file__).resolve().parents[1]  # .../backend
ROOT = BACKEND.parent  # paths in a patch are relative to this (backend/app/x.py)
PUBKEY_FILE = Path(__file__).with_name("patch_pubkey.txt")
DEFAULT_URL = "https://github.com/muneeb12011/zuvo/releases/download/hotpatches"
# Backend files, and (since 4.0.0-beta.2) the HUD's page files. In an installed copy the HUD lives in
# resources/app/dist, next to resources/backend, so its paths in a patch start with app/dist/. Files the Electron
# main process loads (main.js, preload.js, runtime.js, setup-page.js) still need an installer: they run before the
# patch step and a broken one could stop Zuvo from opening at all.
ALLOWED = re.compile(
    r"^(backend/(app|evals)/[\w./-]+\.(py|json|txt|js|css|html|svg|png|md)"
    r"|app/dist/(?!(main|preload|runtime|setup-page)\.js$)[\w./-]+\.(js|css|html|svg|png|woff2))$"
)
HUD_PREFIX = "app/dist/"
HUD_WAIT = 120.0  # seconds a patched HUD gets to connect before the patch counts as broken
MAX_ZIP = 20 * 1024 * 1024
HEALTHY_AFTER = 20.0  # seconds up before a patch on trial counts as good
CHECK_EVERY = 6 * 3600
_lock = threading.Lock()


def _dir() -> Path:
    d = config.DATA_DIR / "patches"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _state_file() -> Path:
    return _dir() / "state.json"


def state() -> dict:
    try:
        return json.loads(_state_file().read_text(encoding="utf-8"))
    except Exception:
        return {}


def _save(st: dict) -> None:
    tmp = _state_file().with_suffix(".tmp")
    tmp.write_text(json.dumps(st, indent=1), encoding="utf-8")
    os.replace(tmp, _state_file())


def app_version() -> str:
    return os.environ.get("ZUVO_VERSION", "").strip()


def available() -> bool:
    """This copy can take patches at all: installed, with the update key, not switched off in .env."""
    return (os.environ.get("JARVIS_HOTPATCH", "on").lower() != "off" and os.environ.get("ZUVO_PACKAGED") == "1"
            and bool(app_version()) and bool(public_key()))


def auto() -> bool:
    """Settings > "Install small fixes automatically" (kept in patches/state.json, read before the backend starts)."""
    return bool(state().get("auto", True))


def set_auto(on: bool) -> bool:
    with _lock:
        st = state()
        st["auto"] = bool(on)
        _save(st)
    return auto()


def enabled() -> bool:
    return available() and auto()


def public_key() -> bytes:
    try:
        raw = PUBKEY_FILE.read_text(encoding="utf-8").strip()
        key = base64.b64decode(raw)
        return key if len(key) == 32 else b""
    except Exception:
        return b""


# ------------------------------------------------------------------ checks (pure)


def verify_signature(manifest: bytes, sig_b64: str, key: bytes | None = None) -> bool:
    from cryptography.exceptions import InvalidSignature
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

    try:
        Ed25519PublicKey.from_public_bytes(key or public_key()).verify(base64.b64decode(sig_b64.strip()), manifest)
        return True
    except (InvalidSignature, ValueError, TypeError):
        return False


def problems(man: dict, st: dict | None = None, version: str | None = None) -> list[str]:
    """Why this (already signature-checked) manifest must not be applied here. [] = fine."""
    st = state() if st is None else st
    version = app_version() if version is None else version
    out = []
    n = man.get("patch")
    if not isinstance(n, int) or n < 1:
        out.append("no patch number")
    if man.get("app_version") != version:
        out.append(f"made for {man.get('app_version')}, this is {version}")
    if isinstance(n, int) and n <= int(st.get("versions", {}).get(version, {}).get("applied", 0)):
        out.append(f"patch {n} or newer is already applied")
    if isinstance(n, int) and n in st.get("versions", {}).get(version, {}).get("bad", []):
        out.append(f"patch {n} failed here before")
    files = man.get("files")
    if not isinstance(files, list) or not files:
        out.append("no files")
        files = []
    for f in files:
        p = str((f or {}).get("path", ""))
        if not ALLOWED.match(p) or ".." in p.split("/") or "requirements" in p:
            out.append(f"not allowed to change {p or '(empty path)'}")
        if not re.fullmatch(r"[0-9a-f]{64}", str((f or {}).get("sha256", ""))):
            out.append(f"no hash for {p}")
    if not re.fullmatch(r"[0-9a-f]{64}", str(man.get("zip_sha256", ""))):
        out.append("no hash for the zip")
    return out


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


# ------------------------------------------------------------------ download + stage (backend, background)


def _get(url: str, limit: int) -> bytes:
    import requests

    r = requests.get(url, timeout=30, stream=True, headers={"User-Agent": "Zuvo-updater"})
    if r.status_code == 404:
        raise FileNotFoundError(url)
    r.raise_for_status()
    buf = io.BytesIO()
    for chunk in r.iter_content(65536):
        buf.write(chunk)
        if buf.tell() > limit:
            raise ValueError("download too big")
    return buf.getvalue()


def stage(manifest: bytes, sig: str, zip_bytes: bytes) -> dict:
    """Check everything and unpack into patches/staged/<version>-<n>. Nothing in the app changes here."""
    if not verify_signature(manifest, sig):
        raise ValueError("signature doesn't match Zuvo's update key")
    man = json.loads(manifest)
    bad = problems(man)
    if bad:
        raise ValueError("; ".join(bad))
    if _sha(zip_bytes) != man["zip_sha256"]:
        raise ValueError("the zip doesn't match its signed hash")
    want = {f["path"]: f["sha256"] for f in man["files"]}
    dest = _dir() / "staged" / f"{man['app_version']}-{man['patch']}"
    if dest.exists():
        shutil.rmtree(dest, ignore_errors=True)
    with zipfile.ZipFile(io.BytesIO(zip_bytes)) as z:
        names = [n for n in z.namelist() if not n.endswith("/")]
        if sorted(names) != sorted(want):
            raise ValueError("the zip holds different files than the signed list")
        for name in names:
            data = z.read(name)
            if _sha(data) != want[name]:
                raise ValueError(f"{name} doesn't match its signed hash")
            target = dest / "files" / name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(data)
    (dest / "manifest.json").write_bytes(manifest)
    with _lock:
        st = state()
        st["staged"] = {"dir": str(dest), "version": man["app_version"], "patch": man["patch"],
                        "notes": str(man.get("notes", ""))[:300]}
        _save(st)
    return man


def check_now() -> str:
    """Look for a newer patch; stage it if there is one. Returns what happened, in plain words."""
    if not available():
        return "This copy doesn't take updates this way (a source copy, no update key yet, or JARVIS_HOTPATCH=off)."
    base = os.environ.get("JARVIS_PATCH_URL", DEFAULT_URL).rstrip("/")
    try:
        manifest = _get(f"{base}/patch.json", 256 * 1024)
    except FileNotFoundError:
        return "No patches published."
    man = json.loads(manifest)
    if problems(man):
        return "No new patch for this version."
    sig = _get(f"{base}/patch.json.sig", 4096).decode("ascii", "replace")
    zip_bytes = _get(f"{base}/patch.zip", MAX_ZIP)
    man = stage(manifest, sig, zip_bytes)
    logger.info("Hot patch %s staged for %s", man["patch"], man["app_version"])
    return f"Update {man['patch']} is ready and applies on the next restart. {man.get('notes', '')}".strip()


def trial_touches_hud() -> bool:
    """The patch on trial changes HUD files, so the HUD has to connect before the patch counts as good."""
    tr = state().get("trial") or {}
    try:
        record = json.loads((Path(tr["backup"]) / "record.json").read_text(encoding="utf-8"))
    except Exception:
        return False
    return any(str(r.get("path", "")).startswith(HUD_PREFIX) for r in record)


async def loop(notify, hud_connected=None) -> None:
    """Started by main.py: mark a patch on trial good, say what changed, then check every 6 hours.

    hud_connected() says whether the HUD page is connected. A patch that changed HUD files is only marked good once
    it is; if the patched HUD never connects, the old files go back (the HUD picks them up when it reloads or on the
    next start)."""
    import asyncio

    if not enabled():
        return
    await asyncio.sleep(HEALTHY_AFTER)
    if hud_connected is not None and trial_touches_hud():
        waited = 0.0
        while not hud_connected() and waited < HUD_WAIT:
            await asyncio.sleep(2)
            waited += 2
        if not hud_connected():
            logger.warning("The patched HUD didn't connect in %.0fs; putting the old files back", HUD_WAIT)
            await asyncio.to_thread(rollback, ROOT, "the HUD didn't start")
    note = mark_healthy()
    if note:
        await notify({"type": "notice", "level": "info", "text": note})
    while True:
        try:
            msg = await asyncio.to_thread(check_now)
            if msg.startswith("Update "):
                await notify({"type": "notice", "level": "info", "text": msg})
        except Exception as e:
            logger.warning("Hot patch check failed: %s", e)
        await asyncio.sleep(CHECK_EVERY)


# ------------------------------------------------------------------ apply / trial / rollback (before the backend starts)


def _vstate(st: dict, version: str) -> dict:
    return st.setdefault("versions", {}).setdefault(version, {"applied": 0, "bad": []})


def apply_staged(root: Path = ROOT) -> str:
    st = state()
    sg = st.get("staged")
    if not sg:
        return ""
    version = app_version()
    src = Path(sg["dir"])
    if sg.get("version") != version or not (src / "manifest.json").exists():
        st.pop("staged", None)
        _save(st)
        return "dropped a staged patch for another version"
    man = json.loads((src / "manifest.json").read_bytes())
    backup = _dir() / "backup" / f"{version}-{man['patch']}"
    backup.mkdir(parents=True, exist_ok=True)
    record = []
    for f in man["files"]:
        rel = f["path"]
        new = (src / "files" / rel).read_bytes()
        if _sha(new) != f["sha256"]:  # changed on disk since it was staged
            raise ValueError(f"staged {rel} changed since it was checked")
        target = root / rel
        existed = target.exists()
        if existed:
            (backup / rel).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(target, backup / rel)
        record.append({"path": rel, "existed": existed})
    (backup / "record.json").write_text(json.dumps(record), encoding="utf-8")
    done = []
    try:
        for f in man["files"]:
            target = root / f["path"]
            target.parent.mkdir(parents=True, exist_ok=True)
            tmp = target.with_name(target.name + ".zuvo-new")
            shutil.copyfile(src / "files" / f["path"], tmp)
            os.replace(tmp, target)
            done.append(f["path"])
    except Exception:
        _restore(root, backup, [r for r in record if r["path"] in done])
        raise
    v = _vstate(st, version)
    st["trial"] = {"version": version, "patch": man["patch"], "backup": str(backup), "boots": 0,
                   "notes": str(man.get("notes", ""))[:300]}
    st.pop("staged", None)
    v["applied"] = man["patch"]
    _save(st)
    shutil.rmtree(src, ignore_errors=True)
    return f"applied patch {man['patch']}"


def _restore(root: Path, backup: Path, record: list) -> None:
    for r in record:
        target = root / r["path"]
        if r["existed"]:
            tmp = target.with_name(target.name + ".zuvo-old")
            shutil.copyfile(backup / r["path"], tmp)
            os.replace(tmp, target)
        else:
            try:
                target.unlink()
            except FileNotFoundError:
                pass


def rollback(root: Path = ROOT, why: str = "") -> str:
    st = state()
    tr = st.get("trial")
    if not tr:
        return ""
    backup = Path(tr["backup"])
    record = json.loads((backup / "record.json").read_text(encoding="utf-8"))
    _restore(root, backup, record)
    v = _vstate(st, tr["version"])
    v["bad"] = sorted(set(v.get("bad", [])) | {tr["patch"]})
    v["applied"] = max([0] + [n for n in range(tr["patch"]) if n not in v["bad"]]) if v.get("applied") == tr["patch"] else v["applied"]
    st.pop("trial", None)
    st["last_rollback"] = {"patch": tr["patch"], "why": why, "at": time.time()}
    _save(st)
    return f"rolled back patch {tr['patch']}"


def boot(root: Path = ROOT) -> str:
    """Run before every backend start. Never raises: a broken patch must not keep Zuvo from starting."""
    if not enabled():
        return "off"
    try:
        st = state()
        tr = st.get("trial")
        if tr and tr.get("version") == app_version():
            if tr.get("boots", 0) >= 3:  # started three times on this patch and never got healthy
                return rollback(root, "the backend didn't stay up")
            tr["boots"] = tr.get("boots", 0) + 1
            _save(st)
            return "patch on trial"
        if tr:  # a full update replaced the app: the trial is over
            st.pop("trial", None)
            _save(st)
        return apply_staged(root) or "nothing to do"
    except Exception as e:
        logger.warning("hot patch boot step failed: %s", e)
        try:
            return rollback(root, f"apply failed: {e}") or f"failed: {e}"
        except Exception:
            return f"failed: {e}"


def mark_healthy() -> str:
    """The backend has been up long enough: the patch on trial is good. Returns a note for the user, or ''."""
    st = state()
    tr = st.get("trial")
    note = ""
    if tr and tr.get("version") == app_version():
        st.pop("trial", None)
        note = f"Zuvo updated itself (patch {tr['patch']}). {tr.get('notes', '')}".strip()
    rb = st.pop("last_rollback", None)
    if rb:
        note = f"An update (patch {rb['patch']}) didn't work on this PC, so Zuvo put the old version back."
    if tr or rb:
        _save(st)
    return note


def summary() -> str:
    """One line for Settings."""
    if not available():
        return "Not available on this copy (source copy, or the installer has no update key yet)."
    st = status()
    bits = [f"Zuvo {st['version']}", f"patch {st['applied']}" if st["applied"] else "no patches yet"]
    if st["staged"]:
        bits.append("an update is ready for the next restart")
    if st["trial"]:
        bits.append("new update on trial")
    return ", ".join(bits) + "."


def status() -> dict:
    st = state()
    v = st.get("versions", {}).get(app_version(), {})
    return {"enabled": enabled(), "available": available(), "auto": auto(), "version": app_version(), "applied": v.get("applied", 0), "bad": v.get("bad", []),
            "staged": bool(st.get("staged")), "trial": bool(st.get("trial"))}


if __name__ == "__main__":  # python -m app.hotpatch boot | check | status
    cmd = sys.argv[1] if len(sys.argv) > 1 else "status"
    if cmd == "boot":
        print(boot())
    elif cmd == "check":
        print(check_now())
    else:
        print(json.dumps(status(), indent=1))
