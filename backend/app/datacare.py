"""Your data, looked after the way big apps do it: automatic backups, restore, "download my data", "erase my data",
and a support report that is safe to share (DATA-CARE.md).

- What is backed up is an explicit list (`STORES`, `FILES`, `FOLDERS`): memories, diary, action log, job queue,
  knowledge, leads, skills, procedures, rules, business settings... Databases are copied with SQLite's own backup
  API, so a copy is consistent even while Zuvo is running.
- Never in a backup or an export: API keys and passwords (.env, the key vault, connections.vault), phone pairing
  tokens and keys, TLS keys, the browser profile. They stay on this computer only.
- Backups: DATA_DIR/backups/zuvo-backup-<time>.zip, one a day automatically (`auto_loop`), the newest KEEP kept.
- Restore and erase happen at the NEXT START, before anything opens the stores (a running Zuvo holds them open,
  and Windows can't replace an open file). A restore first backs up what is there now ("before-restore"), and only
  takes files from the list above (no other paths, no "..").
- Erase needs the exact words "ERASE MY DATA" and is only offered in Settings and the API, never as a tool the model
  can call.
- Support report: versions, platform, self-checks and the last part of the logs, all scrubbed (privacy.py), and no
  databases. It is a file for you to send, nothing is uploaded.
"""

from __future__ import annotations

import json
import logging
import os
import sqlite3
import time
import zipfile
from pathlib import Path

from . import config

logger = logging.getLogger(__name__)

STORES = ("memory.db", "agent_log.db", "events.db", "jobqueue.db", "knowledge.db", "leads.db", "skills.db",
          "screenmem.db", "compiler.db", "provenance.db")
FILES = ("active_rules.json", "appkit.json", "business.json", "calibration.json", "connections_state.json",
         "contacted.json", "continuity.json", "direction.json", "emailed.json", "experience.json", "intel_alerts.json",
         "procedures.json", "standing_prefs.json", "tool_policy.json", "sent_keys.json", "integrations.json",
         "screenmem.json", "meter.json", "pc_presence.json")
FOLDERS = ("smallbiz", "sales")
NEVER = (".env", "connections.vault", "mobile.json", "mobile_push_key.pem", "phone_tls", "browser-profile",
         "chrome-zuvo", "patch_signing_key.pem")
KEEP = 7
EVERY_S = 24 * 3600
ERASE_WORDS = "ERASE MY DATA"


def _dir() -> Path:
    return Path(config.DATA_DIR)


def backups_dir() -> Path:
    d = _dir() / "backups"
    d.mkdir(parents=True, exist_ok=True)
    return d


def exports_dir() -> Path:
    d = _dir() / "exports"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _allowed(name: str) -> bool:
    """A member name a backup may hold: one of the listed stores/files, or a file inside a listed folder."""
    n = name.replace("\\", "/")
    if n.startswith("/") or ".." in n.split("/") or ":" in n:
        return False
    if n in STORES or n in FILES or n == "MANIFEST.json":
        return True
    top = n.split("/", 1)[0]
    return top in FOLDERS and "/" in n and not any(p in NEVER for p in n.split("/"))


def _db_bytes(path: Path) -> bytes | None:
    """A consistent copy of a live SQLite store (the backup API), or None when it can't be read."""
    tmp = path.with_name(path.name + f".bk{os.getpid()}")
    try:
        src = sqlite3.connect(f"file:{path.as_posix()}?mode=ro", uri=True, timeout=10)
        dst = sqlite3.connect(tmp)
        try:
            src.backup(dst)
        finally:
            dst.close()
            src.close()
        return tmp.read_bytes()
    except sqlite3.Error:
        logger.warning("couldn't back up %s (damaged or locked); skipped", path.name, exc_info=True)
        return None
    finally:
        try:
            tmp.unlink()
        except OSError:
            pass


def _write(zf: zipfile.ZipFile) -> dict:
    root = _dir()
    manifest = {"made": time.time(), "version": _version(), "stores": [], "files": [], "skipped": []}
    for name in STORES:
        p = root / name
        if p.exists():
            data = _db_bytes(p)
            if data is None:
                manifest["skipped"].append(name)
            else:
                zf.writestr(name, data)
                manifest["stores"].append(name)
    for name in FILES:
        p = root / name
        if p.is_file():
            zf.write(p, name)
            manifest["files"].append(name)
    for folder in FOLDERS:
        base = root / folder
        if base.is_dir():
            for f in base.rglob("*"):
                rel = f.relative_to(root).as_posix()
                if f.is_file() and _allowed(rel) and f.stat().st_size < 200 * 2**20:
                    zf.write(f, rel)
                    manifest["files"].append(rel)
    zf.writestr("MANIFEST.json", json.dumps(manifest, indent=1))
    return manifest


def _version() -> str:
    try:
        from . import crashlog

        return crashlog.version()
    except Exception:
        return "unknown"


def backup(label: str = "") -> dict:
    """Make a backup now. Returns {path, size, stores, files}."""
    stamp = time.strftime("%Y%m%d-%H%M%S")
    path = backups_dir() / f"zuvo-backup-{stamp}{('-' + label) if label else ''}.zip"
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as zf:
        m = _write(zf)
    _prune()
    return {"path": str(path), "name": path.name, "size": path.stat().st_size, "stores": len(m["stores"]),
            "files": len(m["files"]), "skipped": m["skipped"]}


def _prune() -> None:
    auto = sorted(p for p in backups_dir().glob("zuvo-backup-*.zip") if "before-restore" not in p.name)
    for p in auto[:-KEEP]:
        try:
            p.unlink()
        except OSError:
            pass


def list_backups() -> list[dict]:
    out = []
    for p in sorted(backups_dir().glob("zuvo-backup-*.zip"), reverse=True):
        st = p.stat()
        out.append({"name": p.name, "size": st.st_size, "made": st.st_mtime})
    return out


def last_backup_age() -> float:
    items = list_backups()
    return time.time() - items[0]["made"] if items else float("inf")


def check(path: Path) -> list[str]:
    """Why this zip can't be restored ([] = fine)."""
    try:
        with zipfile.ZipFile(path) as zf:
            names = zf.namelist()
            if "MANIFEST.json" not in names:
                return ["not a Zuvo backup (no MANIFEST.json)"]
            bad = [n for n in names if not _allowed(n)]
            if bad:
                return [f"has files a backup never holds: {', '.join(bad[:3])}"]
            if zf.testzip() is not None:
                return ["the zip is damaged"]
    except (zipfile.BadZipFile, OSError) as e:
        return [f"can't read it: {e}"]
    return []


def request_restore(name: str) -> str:
    p = backups_dir() / Path(name).name
    if not p.exists():
        return f"There's no backup called {name}."
    problems = check(p)
    if problems:
        return "Can't restore that backup: " + "; ".join(problems) + "."
    (_dir() / "restore-pending.json").write_text(json.dumps({"backup": p.name, "at": time.time()}), encoding="utf-8")
    return (f"Ready to restore {p.name}. It happens when Zuvo next starts (restart it now to do it). What is there now "
            "is backed up first, so this can be undone.")


def request_erase(words: str) -> str:
    if words.strip() != ERASE_WORDS:
        return f'Not erased. To erase your Zuvo data, type exactly "{ERASE_WORDS}".'
    (_dir() / "erase-pending.json").write_text(json.dumps({"at": time.time()}), encoding="utf-8")
    return ("Your Zuvo data will be erased when Zuvo next starts: memories, diary, history, jobs, skills, rules and "
            "backups. Keys and phone pairings are in Settings. Restart Zuvo to do it, or cancel before then.")


def cancel_pending() -> bool:
    hit = False
    for n in ("restore-pending.json", "erase-pending.json"):
        p = _dir() / n
        if p.exists():
            p.unlink()
            hit = True
    return hit


def apply_pending() -> str:
    """At start-up, before any store is opened: carry out a requested restore or erase. Never raises."""
    root = _dir()
    try:
        if (root / "erase-pending.json").exists():
            for name in (*STORES, *FILES):
                for suffix in ("", "-wal", "-shm"):
                    p = root / (name + suffix)
                    if p.exists():
                        p.unlink()
            for folder in FOLDERS:
                _rmtree(root / folder)
            _rmtree(root / "backups")
            (root / "erase-pending.json").unlink()
            logger.warning("Your Zuvo data was erased, as you asked.")
            return "erased"
        pend = root / "restore-pending.json"
        if pend.exists():
            name = json.loads(pend.read_text(encoding="utf-8")).get("backup", "")
            src = backups_dir() / Path(name).name
            pend.unlink()
            if check(src):
                logger.warning("restore of %s skipped: %s", name, check(src))
                return "restore-skipped"
            backup("before-restore")
            with zipfile.ZipFile(src) as zf:
                for member in zf.namelist():
                    if member == "MANIFEST.json" or not _allowed(member):
                        continue
                    dest = root / member
                    for suffix in ("-wal", "-shm"):
                        stale = Path(str(dest) + suffix)
                        if stale.exists():
                            stale.unlink()
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    with zf.open(member) as fsrc:
                        tmp = dest.with_name(dest.name + ".restoring")
                        tmp.write_bytes(fsrc.read())
                        tmp.replace(dest)
            logger.warning("Restored your Zuvo data from %s.", name)
            return "restored"
    except Exception:
        logger.exception("restore/erase at start-up failed; your data was left as it was")
        return "failed"
    return ""


def _rmtree(p: Path) -> None:
    if not p.exists():
        return
    for f in sorted(p.rglob("*"), reverse=True):
        try:
            f.unlink() if f.is_file() or f.is_symlink() else f.rmdir()
        except OSError:
            pass
    try:
        p.rmdir()
    except OSError:
        pass


def export_data() -> dict:
    """"Download my data": the same contents as a backup, in exports/, with a README saying what is in it."""
    stamp = time.strftime("%Y-%m-%d")
    path = exports_dir() / f"Zuvo-my-data-{stamp}.zip"
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as zf:
        m = _write(zf)
        zf.writestr("README.txt", (
            "Everything Zuvo keeps about you on this computer, as of " + time.strftime("%Y-%m-%d %H:%M") + ".\n\n"
            "*.db files are SQLite databases (open them with any SQLite viewer, e.g. DB Browser for SQLite):\n"
            "  memory.db = memories, notes, reminders, diary; agent_log.db = what Zuvo did; events.db = alerts;\n"
            "  knowledge.db = saved research and feeds; leads.db = leads; skills.db = saved skills;\n"
            "  jobqueue.db = background tasks; screenmem.db = screen recall text.\n"
            "*.json files are settings, rules and learned preferences, readable in any text editor.\n\n"
            "Not included, on purpose: API keys and passwords, phone pairing keys, the browser profile.\n"))
    return {"path": str(path), "size": path.stat().st_size, "stores": len(m["stores"]), "files": len(m["files"])}


def support_report() -> dict:
    """A zip that is safe to send when asking for help: no databases, no keys, every text scrubbed."""
    from . import privacy

    stamp = time.strftime("%Y%m%d-%H%M%S")
    path = exports_dir() / f"Zuvo-support-{stamp}.zip"
    info: dict = {"version": _version(), "made": stamp}
    try:
        from . import platforms

        info["platform"] = platforms.report()
    except Exception as e:
        info["platform"] = f"unavailable: {type(e).__name__}"
    try:
        from . import dbheal

        info["damaged_stores_moved_aside"] = dbheal.QUARANTINED
    except Exception:
        pass
    info["backups"] = len(list_backups())
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("info.json", json.dumps(privacy.scrub_obj(json.loads(json.dumps(info, default=str))), indent=1))
        logs = _dir() / "logs"
        for f in sorted(logs.glob("*.log*")) if logs.is_dir() else []:
            if "pytest" in f.name or f.suffix in (".tgz", ".zip"):
                continue
            data = f.read_bytes()[-512 * 1024:].decode("utf-8", "replace")
            zf.writestr(f"logs/{f.name}.txt", privacy.scrub(data))
        crashes = _dir() / "crashes"
        for f in sorted(crashes.glob("*"))[-10:] if crashes.is_dir() else []:
            if f.is_file():
                zf.writestr(f"crashes/{f.name}", privacy.scrub(f.read_text("utf-8", "replace")[-200_000:]))
    return {"path": str(path), "size": path.stat().st_size}


async def auto_loop() -> None:
    """One backup a day while Zuvo runs (checked every hour). JARVIS_AUTO_BACKUP=off turns it off."""
    import asyncio

    if os.environ.get("JARVIS_AUTO_BACKUP", "on").strip().lower() in ("off", "0", "false", "no"):
        return
    await asyncio.sleep(120)  # let start-up finish first
    while True:
        try:
            if last_backup_age() >= EVERY_S:
                res = await asyncio.to_thread(backup)
                logger.info("Daily backup made: %s (%d stores)", res["name"], res["stores"])
        except Exception:
            logger.warning("daily backup failed", exc_info=True)
        await asyncio.sleep(3600)
