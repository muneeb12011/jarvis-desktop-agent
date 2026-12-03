"""Add macOS and Linux installers to Zuvo (experimental), next to the Windows one.

Run from the screen-agent folder:  python apply_crossplatform.py      (safe to run twice)

What it does:
- frontend/package.json: mac (.dmg for Apple Silicon and Intel) and linux (.AppImage) targets, the bash
  first-run setup shipped with every build, microphone/automation permission texts for macOS, and
  "dist:mac" / "dist:linux" scripts. The Windows target is unchanged.
- installer/bootstrap.sh and frontend/src/runtime.ts must already be copied in (this script checks).
- .github/workflows/release.yml must already be copied in: it builds all three installers on GitHub's
  Windows, macOS and Linux machines when you push a v* tag (or press "Run workflow"), and keeps them as
  downloadable build files. It never publishes a release.
"""

from __future__ import annotations

import json
import struct
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent


def main() -> int:
    for need in ("installer/bootstrap.sh", "frontend/src/runtime.ts", ".github/workflows/release.yml"):
        if not (ROOT / need).is_file():
            print(f"missing: {need} (copy it in first)")
            return 1
    if "bootstrap.sh" not in (ROOT / "frontend/src/runtime.ts").read_text("utf-8"):
        print("frontend/src/runtime.ts is the old Windows-only version: copy the new one in first")
        return 1

    pj = ROOT / "frontend" / "package.json"
    raw = pj.read_text("utf-8")
    pkg = json.loads(raw)
    b = pkg["build"]
    changed = []

    res = b.setdefault("extraResources", [])
    if not any(isinstance(r, dict) and r.get("to") == "bootstrap.sh" for r in res):
        res.append({"from": "../installer/bootstrap.sh", "to": "bootstrap.sh"})
        changed.append("bootstrap.sh shipped with every build")

    if not b.get("mac"):
        b["mac"] = {
            "target": [{"target": "dmg", "arch": ["arm64", "x64"]}],
            "category": "public.app-category.productivity",
            "icon": "../installer/icon.png",
            "identity": None,
            "hardenedRuntime": False,
            "extendInfo": {
                "NSMicrophoneUsageDescription": "Zuvo listens when you talk to it.",
                "NSAppleEventsUsageDescription": "Zuvo controls other apps when you ask it to.",
            },
        }
        b["dmg"] = {"artifactName": "Zuvo-${version}-mac-${arch}.dmg"}
        changed.append("mac target (.dmg, arm64 + x64, unsigned)")

    if not b.get("linux"):
        b["linux"] = {
            "target": [{"target": "AppImage", "arch": ["x64"]}],
            "category": "Utility",
            "icon": "../installer/icon.png",
            "synopsis": "Voice-first assistant that works on your computer",
        }
        b["appImage"] = {"artifactName": "Zuvo-${version}-linux-${arch}.AppImage"}
        changed.append("linux target (.AppImage, x64)")

    scripts = pkg.setdefault("scripts", {})
    for name, os_flag in (("dist:mac", "--mac"), ("dist:linux", "--linux")):
        if name not in scripts:
            scripts[name] = f"npm run build && electron-builder {os_flag} --publish never"
            changed.append(f"script {name}")

    if changed:
        pj.write_text(json.dumps(pkg, indent=2, ensure_ascii=False) + "\n", "utf-8")
        for c in changed:
            print(f"package.json: {c}")
    else:
        print("package.json: already set up")

    icon = ROOT / "installer" / "icon.png"
    try:
        with icon.open("rb") as f:
            head = f.read(24)
        w, h = struct.unpack(">II", head[16:24])
        print(f"installer/icon.png is {w}x{h}" + ("" if min(w, h) >= 512 else "  <- macOS needs at least 512x512"))
    except Exception as e:  # noqa: BLE001
        print(f"couldn't read installer/icon.png: {e}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
