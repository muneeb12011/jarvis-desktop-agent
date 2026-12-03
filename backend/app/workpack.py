"""
Workflow portability (WORKPACKS.md): turn what Zuvo learned into one file you can keep, copy to another PC, or give
to a colleague, and load it there.

A work pack (.zuvopack, a zip) holds any of:
  - skills          (taught with "show me once" / "save that as a skill": replayable steps, no AI needed)
  - entry programs  (a company program's form learned with teach_app / save_app_form, for enter_batch)
  - playbooks       (whole sales jobs: source -> entry -> report -> documents -> email drafts)
  - automations     (payroll rules, expense rules, autopilot settings) when asked for
plus manifest.json: what's inside, who made it, when, and a SHA-256 of every part.

Nothing personal travels: no passwords (skills keep only 'secret' placeholders), no customers, invoices, staff,
chats or keys; playbook email addresses are blanked unless keep_emails. Importing shows what's inside first; imported
skills and playbooks run with the same approvals as the user's own, and a playbook never arrives pre-approved.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import re
import zipfile
from pathlib import Path

from . import config

VERSION = 1
_KINDS = ("skills", "apps", "playbooks", "rules")


def _sha(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def _skills(names: list[str]) -> list[dict]:
    from . import skills

    out = []
    for s in skills.all_skills():
        if names and not any(n.lower() in s.name.lower() for n in names):
            continue
        steps = []
        for st in s.steps:
            st = dict(st)
            if st.get("kind") == "secret" or st.get("type") == "secret":
                st.pop("value", None)
            steps.append(st)
        out.append({"name": s.name, "description": s.description, "params": s.params, "steps": steps, "goal": s.goal})
    return out


def _apps(names: list[str]) -> list[dict]:
    from .sales import appdrive

    out = []
    for p in appdrive.all_profiles():
        if names and not any(n.lower() in p.get("name", "").lower() for n in names):
            continue
        out.append({k: v for k, v in p.items() if k not in ("created", "runs", "last_run", "history")})
    return out


def _playbooks(names: list[str], keep_emails: bool) -> list[dict]:
    from .sales import playbooks

    out = []
    for p in playbooks.public():
        full = playbooks.get(p["name"]) or {}
        if names and not any(n.lower() in full.get("name", "").lower() for n in names):
            continue
        spec = dict(full.get("spec") or {})
        if not keep_emails and spec.get("email_to"):
            spec["email_to"] = ""
        out.append({"name": full.get("name", p["name"]), "spec": spec})
    return out


def _rules() -> dict:
    out = {}
    for name in ("smallbiz/payroll_rules.json", "smallbiz/expense_rules.json", "smallbiz/autopilot.json"):
        p = Path(config.DATA_DIR) / name
        if p.is_file():
            try:
                out[name.split("/")[-1]] = json.loads(p.read_text(encoding="utf-8"))
            except ValueError:
                pass
    return out


def export(path: Path, what: list[str] | None = None, names: list[str] | None = None, title: str = "",
           keep_emails: bool = False, author: str = "") -> dict:
    """Write a work pack. what = any of skills, apps, playbooks, rules (default: the first three)."""
    what = [w for w in (what or ["skills", "apps", "playbooks"]) if w in _KINDS]
    names = [n for n in (names or []) if n.strip()]
    parts: dict[str, object] = {}
    errors = []
    for kind, fn in (("skills", lambda: _skills(names)), ("apps", lambda: _apps(names)),
                     ("playbooks", lambda: _playbooks(names, keep_emails)), ("rules", _rules)):
        if kind in what:
            try:
                parts[kind] = fn()
            except Exception as e:  # a store that doesn't exist yet on this PC
                errors.append(f"{kind}: {type(e).__name__}")
    count = {k: len(v) for k, v in parts.items()}
    if not any(count.values()):
        raise ValueError("Nothing to pack: no skills, programs or playbooks match." + (f" ({'; '.join(errors)})" if errors else ""))
    path = Path(path)
    if path.suffix.lower() != ".zuvopack":
        path = path.with_name(path.name + ".zuvopack")
    path.parent.mkdir(parents=True, exist_ok=True)
    blobs = {f"{k}.json": json.dumps(v, ensure_ascii=False, indent=1).encode("utf-8") for k, v in parts.items()}
    manifest = {"format": "zuvopack", "version": VERSION, "title": title or path.stem, "author": author,
                "made": dt.datetime.now().isoformat(timespec="seconds"), "count": count,
                "sha256": {k: _sha(b) for k, b in blobs.items()},
                "contents": {k: [x.get("name", "") for x in v] if isinstance(v, list) else list(v) for k, v in parts.items()}}
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("manifest.json", json.dumps(manifest, ensure_ascii=False, indent=1))
        for k, b in blobs.items():
            z.writestr(k, b)
    return {"path": str(path), "count": count, "errors": errors}


def read(path: Path) -> tuple[dict, dict]:
    """(manifest, parts) after checking the pack is whole. Raises ValueError for anything off."""
    path = Path(path)
    if not path.is_file():
        raise ValueError(f"No work pack at {path}.")
    try:
        with zipfile.ZipFile(path) as z:
            names = set(z.namelist())
            if "manifest.json" not in names:
                raise ValueError("That file isn't a Zuvo work pack (no manifest).")
            if any(n.startswith("/") or ".." in n for n in names) or len(names) > 10:
                raise ValueError("That work pack has unexpected files in it, so I won't load it.")
            man = json.loads(z.read("manifest.json"))
            parts = {}
            for kind in _KINDS:
                fn = f"{kind}.json"
                if fn in names:
                    raw = z.read(fn)
                    if len(raw) > 5_000_000:
                        raise ValueError(f"{fn} is too big for a work pack.")
                    if man.get("sha256", {}).get(fn) != _sha(raw):
                        raise ValueError(f"{fn} doesn't match its checksum: the pack was changed or damaged.")
                    parts[kind] = json.loads(raw)
    except zipfile.BadZipFile:
        raise ValueError("That file isn't a Zuvo work pack (not a zip).") from None
    if man.get("format") != "zuvopack" or int(man.get("version", 0)) > VERSION:
        raise ValueError("That work pack is from a newer Zuvo; update Zuvo first.")
    return man, parts


def describe(man: dict, parts: dict) -> str:
    lines = [f"Work pack '{man.get('title', '')}'" + (f" by {man['author']}" if man.get("author") else "")
             + f", made {man.get('made', '?')}:"]
    for s in parts.get("skills", []):
        tools = sorted({st.get("tool") or st.get("kind") or st.get("type", "") for st in s.get("steps", [])} - {""})
        lines.append(f"  skill '{s['name']}': {len(s.get('steps', []))} steps ({', '.join(tools[:6])})")
    for a in parts.get("apps", []):
        lines.append(f"  entry program '{a.get('name')}' ({a.get('app', '')}): {len(a.get('fields', a.get('mapping', {})) or [])} fields")
    for p in parts.get("playbooks", []):
        sp = p.get("spec", {})
        lines.append(f"  playbook '{p['name']}': from {sp.get('source', '?')}" + (f" into {sp['enter_into']}" if sp.get("enter_into") else ""))
    if parts.get("rules"):
        lines.append("  settings: " + ", ".join(parts["rules"]))
    return "\n".join(lines)


def install(path: Path, replace: bool = False) -> dict:
    from .sales import appdrive, playbooks

    man, parts = read(path)
    added, skipped = [], []
    if parts.get("skills"):
        from . import skills

        for s in parts["skills"]:
            exists = skills.find(s["name"]) is not None
            if exists and not replace:
                skipped.append(f"skill '{s['name']}' (you already have one with that name)")
                continue
            skills.save(s["name"], s.get("steps", []), s.get("description", ""), s.get("params", []), source="pack",
                        goal=s.get("goal", ""), replace=True)
            added.append(f"skill '{s['name']}'")
    for a in parts.get("apps", []):
        if appdrive.get(a.get("name", "")) and not replace:
            skipped.append(f"entry program '{a.get('name')}' (already learned here)")
            continue
        appdrive._store(dict(a))
        added.append(f"entry program '{a.get('name')}'")
    for p in parts.get("playbooks", []):
        if playbooks.get(p["name"]) and not replace:
            skipped.append(f"playbook '{p['name']}' (already exists)")
            continue
        playbooks.save(p["name"], p.get("spec", {}))  # never arrives pre-approved
        added.append(f"playbook '{p['name']}'")
    for fname, data in (parts.get("rules") or {}).items():
        if fname not in ("payroll_rules.json", "expense_rules.json", "autopilot.json") or not isinstance(data, dict):
            continue
        p = Path(config.DATA_DIR) / "smallbiz" / fname
        p.parent.mkdir(parents=True, exist_ok=True)
        cur = {}
        if p.is_file() and not replace:
            try:
                cur = json.loads(p.read_text(encoding="utf-8"))
            except ValueError:
                cur = {}
        merged = {**data, **cur} if not replace else data
        p.write_text(json.dumps(merged, ensure_ascii=False, indent=1), encoding="utf-8")
        added.append(f"settings {fname}")
    return {"title": man.get("title", ""), "added": added, "skipped": skipped}


def safe_name(s: str) -> str:
    return re.sub(r"[^\w .-]+", "", s or "").strip() or "Zuvo work pack"
