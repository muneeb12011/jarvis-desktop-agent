"""Make a signed hot patch for installed copies of Zuvo (LAUNCH.md, "Hot patches").

    python tools\\make_patch.py --notes "Fixes the Gmail tomorrow filter"            (every backend file changed
                                                                                    since the last release tag)
    python tools\\make_patch.py --notes "..." backend\\app\\mailsense.py ...           (just these files)

The first run makes your update key:
  - private key: %USERPROFILE%\\.zuvo\\patch_signing_key.pem. Keep it secret and back it up. Anyone with it can
    update every installed Zuvo, and without it you can't publish patches.
  - public key: backend\\app\\patch_pubkey.txt. It must be inside an installer you build and release, because
    only copies that have it accept patches.

Output (release-patch\\): patch.json, patch.json.sig, patch.zip. Upload all three to the GitHub release tagged
"hotpatches", replacing the old ones:
    gh release upload hotpatches release-patch\\patch.json release-patch\\patch.json.sig release-patch\\patch.zip --clobber
(The first time: gh release create hotpatches --title "Hot patches" --notes "Small fixes between installers" --prerelease)

Patches are cumulative: each one carries every backend file changed since the installer's release, so a PC
that missed patch 2 still gets everything from patch 3.
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import io
import json
import re
import subprocess
import sys
import time
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
KEY = Path.home() / ".zuvo" / "patch_signing_key.pem"
PUB = ROOT / "backend" / "app" / "patch_pubkey.txt"
OUT = ROOT / "release-patch"
ALLOWED = re.compile(r"^backend/(app|evals)/[\w./-]+\.(py|json|txt|js|css|html|svg|png|md)$")
# HUD page files (from 4.0.0-beta.2): built into frontend/dist here, installed at resources/app/dist, so they go
# into the patch as app/dist/<name>. The Electron main process files need an installer.
HUD_ALLOWED = re.compile(r"^frontend/dist/(?!(main|preload|runtime|setup-page)\.js$)[\w./-]+\.(js|css|html|svg|png|woff2)$")
HUD_FROM = "4.0.0-beta.2"  # the first installer whose hot patch step accepts HUD files


def patch_path(f: str) -> str:
    """Where a file sits in an installed copy, relative to resources/ (what the patch records)."""
    return "app/dist/" + f[len("frontend/dist/"):] if f.startswith("frontend/dist/") else f


def hud_dist_for(src: str) -> str | None:
    """frontend/src/x.ts -> frontend/dist/x.js; index.html and style.css are copied as they are."""
    if not src.startswith("frontend/src/"):
        return None
    name = src[len("frontend/src/"):]
    if name.endswith(".ts"):
        name = name[:-3] + ".js"
    return "frontend/dist/" + name


def _semver_key(v: str) -> tuple:
    main, _, pre = v.partition("-")
    nums = tuple(int(x) for x in re.findall(r"\d+", main)[:3])
    pre_key = (1,) if not pre else (0, *[int(x) if x.isdigit() else x for x in re.split(r"[.]", pre)])
    return nums + pre_key


def load_or_make_key():
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    if KEY.exists():
        key = serialization.load_pem_private_key(KEY.read_bytes(), password=None)
    else:
        key = Ed25519PrivateKey.generate()
        KEY.parent.mkdir(parents=True, exist_ok=True)
        KEY.write_bytes(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                          serialization.NoEncryption()))
        print(f"Made a new update key: {KEY}\n  KEEP IT SECRET AND BACK IT UP.")
    pub = key.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    want = base64.b64encode(pub).decode()
    if not PUB.exists() or PUB.read_text(encoding="utf-8").strip() != want:
        PUB.write_text(want + "\n", encoding="utf-8")
        print(f"Wrote the public key to {PUB}.\n"
              "  Build and release an installer with it (build-installer.cmd): only those copies accept patches.")
    return key


def changed_since_tag() -> list[str]:
    tag = subprocess.run(["git", "describe", "--tags", "--abbrev=0", "--match", "v*"], cwd=ROOT,
                         capture_output=True, text=True).stdout.strip()
    if not tag:
        sys.exit("No release tag (v4.0.0-beta.1 ...) found. Tag the installer's commit, or list the files.")
    out = subprocess.run(["git", "diff", "--name-only", tag, "--", "backend/app", "backend/evals"], cwd=ROOT,
                         capture_output=True, text=True).stdout.split()
    out += subprocess.run(["git", "ls-files", "--others", "--exclude-standard", "backend/app", "backend/evals"],
                          cwd=ROOT, capture_output=True, text=True).stdout.split()
    hud = subprocess.run(["git", "diff", "--name-only", tag, "--", "frontend/src"], cwd=ROOT,
                         capture_output=True, text=True).stdout.split()
    hud += subprocess.run(["git", "ls-files", "--others", "--exclude-standard", "frontend/src"],
                          cwd=ROOT, capture_output=True, text=True).stdout.split()
    for src in hud:
        dist = hud_dist_for(src)
        if dist:
            out.append(dist)
    print(f"Files changed since {tag}: {len(out)}")
    return out


def released(version: str) -> bool:
    """The installer for this version was tagged (v<version>), so people can have it and a patch has a target."""
    out = subprocess.run(["git", "tag", "-l", f"v{version}"], cwd=ROOT, capture_output=True, text=True).stdout
    return bool(out.strip())


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("files", nargs="*")
    ap.add_argument("--notes", default="", help="one line shown to users when the patch applies")
    ap.add_argument("--number", type=int, help="patch number (default: one more than the last one made)")
    a = ap.parse_args()

    version = json.loads((ROOT / "frontend" / "package.json").read_text(encoding="utf-8"))["version"]
    if not released(version):
        sys.exit(f"Zuvo {version} isn't released yet (no git tag v{version}), so nobody has it to patch. "
                 "Release the installer first; changes made before that just go in the installer.")
    key = load_or_make_key()
    files = [Path(f).as_posix() for f in (a.files or changed_since_tag())]
    files = sorted({str(Path(f).resolve().relative_to(ROOT).as_posix()) if Path(f).is_absolute() else f for f in files})
    files = [f for f in files if (ROOT / f).is_file() and not f.endswith(".pyc") and "__pycache__" not in f]
    hud_files = [f for f in files if HUD_ALLOWED.match(f)]
    if hud_files and _semver_key(version) < _semver_key(HUD_FROM):
        sys.exit(f"Zuvo {version} can't take HUD changes in a hot patch (that arrives with {HUD_FROM}). "
                 "Leave these out, or ship them in an installer: " + ", ".join(hud_files))
    stale = [f for f in hud_files if (ROOT / f.replace("frontend/dist/", "frontend/src/").replace(".js", ".ts")).exists()
             and (ROOT / f).stat().st_mtime < (ROOT / f.replace("frontend/dist/", "frontend/src/").replace(".js", ".ts")).stat().st_mtime]
    if stale:
        sys.exit("Build the HUD first (cd frontend && npm run build); these are older than their source: " + ", ".join(stale))
    bad = [f for f in files if not (ALLOWED.match(f) or HUD_ALLOWED.match(f)) or "requirements" in f]
    if bad:
        sys.exit("These can't go in a hot patch (they need a full installer): " + ", ".join(bad))
    if not files:
        sys.exit("Nothing to patch.")
    for f in files:
        if f.endswith(".py"):
            compile((ROOT / f).read_text(encoding="utf-8"), f, "exec")  # never ship a file that doesn't even parse

    last_file = OUT / "last.json"
    last = json.loads(last_file.read_text()) if last_file.exists() else {}
    number = a.number or (last.get("patch", 0) + 1 if last.get("app_version") == version else 1)

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for f in files:
            z.writestr(patch_path(f), (ROOT / f).read_bytes())
    zip_bytes = buf.getvalue()
    # Privacy gate (release requirement): nothing personal may be inside a patch.
    import tempfile
    with tempfile.TemporaryDirectory() as tmp:
        probe = Path(tmp) / "patch.zip"
        probe.write_bytes(zip_bytes)
        scan = [sys.executable, str(Path(__file__).with_name("privacy_scan.py")), "--identity", "--release", str(probe)]
        if subprocess.run(scan).returncode != 0:
            sys.exit("Privacy gate: personal information in the patch (listed above). Nothing was written.")
    manifest = {
        "app_version": version, "patch": number, "notes": a.notes[:300], "created": int(time.time()),
        "zip_sha256": hashlib.sha256(zip_bytes).hexdigest(),
        "files": [{"path": patch_path(f), "sha256": hashlib.sha256((ROOT / f).read_bytes()).hexdigest()} for f in files],
    }
    raw = json.dumps(manifest, indent=1).encode()
    OUT.mkdir(exist_ok=True)
    (OUT / "patch.json").write_bytes(raw)
    (OUT / "patch.json.sig").write_text(base64.b64encode(key.sign(raw)).decode() + "\n")
    (OUT / "patch.zip").write_bytes(zip_bytes)
    last_file.write_text(json.dumps({"app_version": version, "patch": number}))
    print(f"Patch {number} for Zuvo {version}: {len(files)} file(s) -> {OUT.relative_to(ROOT)}\\")
    print("Upload: gh release upload hotpatches release-patch\\patch.json release-patch\\patch.json.sig "
          "release-patch\\patch.zip --clobber")


if __name__ == "__main__":
    main()
