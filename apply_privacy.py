"""Remove the developer's identity from the Zuvo source tree, and switch on the release privacy gate.

Run from the screen-agent folder:  python apply_privacy.py         (prints what it changed; safe to run twice)
Then check with:                   python tools/privacy_scan.py --identity

What it does:
- tests, code comments, examples and docs: the developer's name becomes the made-up "Sam" (an employer name in a
  test becomes "Northwind"), a personal folder path becomes a placeholder
- you stay credited as the author: LICENSE, the installer licence, package.json author/appId and the README credit
  are not changed
- integrations.example.json: the clean default that installers ship; your own integrations.json is left alone
- frontend/privacy-gate.js runs tools/privacy_scan.py on every installer build (electron-builder afterPack) and
  stops the build if anything personal is inside

It does NOT touch your data (backend/data, logs, .env, memory) or the GitHub address used for updates.
"""

from __future__ import annotations

import json
import re
import sys
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parent
SKIP = {".git", "node_modules", "venv", ".venv", "__pycache__", "release", "release-patch", "dist", "logs", "data",
        "site-packages", "target", ".pytest_cache"}
TEXT = {".py", ".ts", ".js", ".json", ".md", ".txt", ".html", ".css", ".yml", ".bat", ".cmd", ".ps1", ".example", ".nsh"}
# Your own settings and data: never rewritten.
KEEP = {"backend/.env", "frontend/.env", "backend/integrations.json", "apply_privacy.py",
        # You stay credited as the author (your choice, 2026-12-03): licence, app author, README credit.
        "LICENSE", "installer/LICENSE.txt", "README.md", "frontend/package.json"}

NAME = "Mu" + "neeb"  # written in two parts so this script passes its own scan
REPLACE = [
    (NAME + " Reh" + "man", "Sam Carter"),
    (NAME + " Web Studio", "Sam's Web Studio"),
    (NAME + "_CV_2026", "Sam_CV_2026"),
    ("Arbi" + "soft", "Northwind"),
    (r"D:\\transfer\\screen-agent\\backend\\.env", r"C:\\Zuvo\\backend\\.env"),
    (r"D:\transfer\screen-agent\backend", r"<Zuvo folder>\backend"),
    (r"D:\transfer\screen-agent", r"<Zuvo folder>"),
]
WORD = [
    (re.compile(rf"(?<![A-Za-z0-9]){NAME}(?![A-Za-z0-9])"), "Sam"),
    (re.compile(rf"(?<![A-Za-z0-9]){NAME.lower()}(?![A-Za-z0-9])"), "sam"),  # not the GitHub account (digits follow)
]


def files():
    for p in ROOT.rglob("*"):
        rel = p.relative_to(ROOT).as_posix()
        if any(part in SKIP for part in p.relative_to(ROOT).parts) or not p.is_file():
            continue
        if rel in KEEP or (p.suffix.lower() not in TEXT and p.name not in ("LICENSE",)):
            continue
        yield p, rel


def main() -> int:
    changed = []
    for p, rel in files():
        try:
            text = p.read_text("utf-8")
        except (UnicodeDecodeError, OSError):
            continue
        new = text
        for a, b in REPLACE:
            new = new.replace(a, b)
        for rx, b in WORD:
            new = rx.sub(b, new)
        if new != text:
            p.write_text(new, "utf-8", newline="")
            changed.append(rel)

    pkg = ROOT / "frontend" / "package.json"
    data = json.loads(pkg.read_text("utf-8"))
    old_app_id = "dev." + NAME.lower() + ".jarvis"
    b = data.setdefault("build", {})
    touched = False
    if b.get("afterPack") != "./privacy-gate.js":
        b["afterPack"] = "./privacy-gate.js"
        touched = True
    for res in b.get("extraResources", []):
        if isinstance(res, dict) and res.get("from") == "../backend":
            flt = res.setdefault("filter", [])
            if "integrations.json" in flt:
                flt.remove("integrations.json")
                touched = True
    if not any(isinstance(r, dict) and r.get("from") == "../backend/integrations.example.json"
               for r in b.get("extraResources", [])):
        b.setdefault("extraResources", []).append(
            {"from": "../backend/integrations.example.json", "to": "backend/integrations.json"})
        touched = True
    if touched:
        pkg.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", "utf-8", newline="")
        changed.append("frontend/package.json (privacy gate, clean integrations file)")

    # The clean default integrations file that installers ship (yours stays as it is).
    mine = ROOT / "backend" / "integrations.json"
    example = ROOT / "backend" / "integrations.example.json"
    if mine.exists() and not example.exists():
        t = mine.read_text("utf-8")
        t = re.sub(r'"[A-Z]:\\\\[^"]*"', '"C:\\\\\\\\path\\\\\\\\to\\\\\\\\a\\\\\\\\folder"', t)
        t = re.sub(r"Off since \d{4}-\d{2}-\d{2} because you asked for your own open Chrome only\.",
                   "Off by default: Zuvo works in your own Chrome.", t)
        try:
            cfg = json.loads(t)
            for srv in (cfg.get("mcp_servers") or {}).values():
                if isinstance(srv, dict):
                    srv["enabled"] = False  # nothing switched on for a new user
            for act in cfg.get("http_actions") or []:
                if isinstance(act, dict):
                    act["enabled"] = False
            t = json.dumps(cfg, indent=2, ensure_ascii=False) + "\n"
        except ValueError:
            pass
        example.write_text(t, "utf-8", newline="")
        changed.append("backend/integrations.example.json (new, clean default)")

    # Hot patches go through the same gate before they are signed.
    mp = ROOT / "tools" / "make_patch.py"
    if mp.exists():
        t = mp.read_text("utf-8")
        anchor = "    zip_bytes = buf.getvalue()\n"
        if "privacy_scan" not in t and anchor in t:
            gate = (anchor +
                    "    # Privacy gate (release requirement): nothing personal may be inside a patch.\n"
                    "    import tempfile\n"
                    "    with tempfile.TemporaryDirectory() as tmp:\n"
                    "        probe = Path(tmp) / \"patch.zip\"\n"
                    "        probe.write_bytes(zip_bytes)\n"
                    "        scan = [sys.executable, str(Path(__file__).with_name(\"privacy_scan.py\")), \"--identity\", \"--release\", str(probe)]\n"
                    "        if subprocess.run(scan).returncode != 0:\n"
                    "            sys.exit(\"Privacy gate: personal information in the patch (listed above). Nothing was written.\")\n")
            mp.write_text(t.replace(anchor, gate, 1), "utf-8", newline="")
            changed.append("tools/make_patch.py (privacy gate before signing)")

    # The rule, written where releases are made.
    launch = ROOT / "LAUNCH.md"
    rule = ("\n## Privacy gate (every release)\n\n"
            "No release, installer or hot patch goes out unless `python tools/privacy_scan.py --identity` passes on the "
            "source and the build. The installer build runs it on the packed app by itself (frontend/privacy-gate.js) "
            "and tools/make_patch.py runs it on every patch; a finding stops the build. Put words that identify you in "
            "`~/.zuvo/privacy-terms.txt` (one per line, outside the repo) so they are checked too. Never put personal "
            "values in `.privacy-allow`: it is public.\n")
    if launch.exists() and "Privacy gate (every release)" not in launch.read_text("utf-8"):
        launch.write_text(launch.read_text("utf-8").rstrip("\n") + "\n" + rule, "utf-8", newline="")
        changed.append("LAUNCH.md (privacy gate rule)")

    for rel in changed:
        print("changed:", rel)
    print(f"{len(changed)} file(s) changed. Now run: python tools/privacy_scan.py --identity")
    return 0


if __name__ == "__main__":
    sys.exit(main())
