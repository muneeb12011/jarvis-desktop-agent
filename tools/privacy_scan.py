"""Privacy gate: nothing that identifies the developer (or any user) may ship in the code, the installer or a patch.

Run it on the source tree, on a built app folder, on an installer .exe, or on a patch .zip:

    python tools/privacy_scan.py                      # the source tree (files git tracks, else every text file)
    python tools/privacy_scan.py --release frontend/release            # built app + installers
    python tools/privacy_scan.py --release release-patch/patch.zip --identity

It exits 1 when it finds something, so a build or a patch that fails it is not released. The installer build runs
it automatically (frontend/privacy-gate.js, electron-builder afterPack) and so does tools/make_patch.py.

What it looks for (no personal value is written in this file; it learns them on the machine that runs it):
- names and accounts: with --identity, this PC's login and computer name and the git user.name / user.email;
  plus any words in ZUVO_PRIVACY_TERMS (comma separated) or in ~/.zuvo/privacy-terms.txt (one per line, never in
  the repo)
- e-mail addresses that aren't clearly examples (example.com, .test, ...)
- someone's home folder (C:\\Users\\<name>, /home/<name>, /Users/<name>) other than placeholders (me, USER, ...)
- phone numbers that aren't obvious placeholders
- real-looking keys and private keys
- files that must never ship: .env, databases, logs, keys, caches, crash reports, memory and trace stores
- picture and video metadata: PNG text, EXIF author/GPS, MP4 tags
- in an .exe: the Windows version strings (CompanyName, LegalCopyright)

Known-safe hits (a fake key in a test, a placeholder phone number) go in .privacy-allow at the repo root:
one "glob<TAB>kind" or "glob<TAB>kind<TAB>text" per line.
"""

from __future__ import annotations

import argparse
import fnmatch
import getpass
import json
import os
import re
import shutil
import socket
import struct
import subprocess
import sys
import tempfile
import zipfile
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

TEXT_EXT = {".py", ".ts", ".js", ".mjs", ".cjs", ".json", ".md", ".txt", ".html", ".css", ".yml", ".yaml", ".toml",
            ".ini", ".cfg", ".bat", ".cmd", ".ps1", ".sh", ".nsh", ".nsi", ".xml", ".svg", ".example", ".env", ".csv",
            ".plist", ".spec", ".in", ".lock", ".map"}
SKIP_DIRS = {".git", "node_modules", "venv", ".venv", "__pycache__", ".pytest_cache", ".mypy_cache", "site-packages",
             "rust-audio-target", "target"}
# Never inside a release, whatever their content.
NEVER_SHIP = [
    (re.compile(r"(^|/)\.env(\.[^/]*)?$"), "env file"),
    (re.compile(r"\.(db|sqlite|sqlite3|db-wal|db-shm)$", re.I), "database"),
    (re.compile(r"\.log$", re.I), "log file"),
    (re.compile(r"\.(pem|key|pfx|p12)$", re.I), "key file"),
    (re.compile(r"\.pyc$", re.I), "compiled Python (holds the build machine's paths)"),
    (re.compile(r"(^|/)(logs|crashes|traces|data|recordings|screenmem|exports)/", re.I), "runtime data folder"),
    (re.compile(r"(^|/)(memory|procedures|vault|keystore|mobile|standing_prefs|emailed)\.json$", re.I), "user data file"),
]
NEVER_SHIP_OK = [re.compile(p) for p in (r"\.env\.example$", r"node_modules/", r"(^|/)locales/")]

EXAMPLE_DOMAINS = re.compile(
    r"@([a-z0-9-]+\.)*(example|test|invalid|localhost|local)(\.[a-z]+)?$|@example\.(com|org|net)$|"
    r"@(evil|acme|corp|company|shop|site|domain|mail|email|beta|startup|x|a|b|c|d|eps|kora|nimbus)\.[a-z.]+$", re.I)
EMAIL = re.compile(r"(?<![\w.+-])[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,}(?![\w-])")
HOME = re.compile(r"(?i)(?:[A-Z]:[\\/]+(?:\\\\)?Users[\\/]+(?:\\\\)?|/home/|/Users/)([A-Za-z0-9._ -]{1,40}?)(?=[\\/\"'\s]|$)")
HOME_OK = {"me", "user", "username", "you", "your-name", "yourname", "name", "public", "default", "shared", "x", "m",
           "<user>", "%username%", "runner", "admin", "owner", "someone", "bob", "alice", "sam", "test", "dev", "pc",
           "{user}", "$user", "<you>", "jane", "john"}
PHONE = re.compile(r"(?<![\w.])\+?\d[\d \-().]{8,}\d(?!\w)(?!\.\d)")
PHONE_OK = re.compile(r"1234567|0000000|555\d{4}|123456|98765")
KEYS = [
    (re.compile(r"AIza[0-9A-Za-z_\-]{35}"), "Google API key"),
    (re.compile(r"gsk_[A-Za-z0-9]{40,}"), "Groq key"),
    (re.compile(r"sk-ant-[A-Za-z0-9_\-]{30,}"), "Anthropic key"),
    (re.compile(r"sk-(?:proj-)?[A-Za-z0-9]{40,}"), "OpenAI-style key"),
    (re.compile(r"gh[pousr]_[A-Za-z0-9]{36,}"), "GitHub token"),
    (re.compile(r"xox[abposr]-[A-Za-z0-9-]{24,}"), "Slack token"),
    (re.compile(r"-----BEGIN (?:RSA |EC |OPENSSH |ENCRYPTED )?PRIVATE KEY-----\s*\n[A-Za-z0-9+/=\n]{40,}"), "private key"),
    (re.compile(r"\b[0-9]{8,10}:[A-Za-z0-9_-]{35}\b"), "Telegram bot token"),
]
# Other people's files shipped as-is (licences, Electron/Chromium, NSIS plugins, packages): their authors' contact
# details are theirs to publish. Only the identity terms are checked in them.
THIRD_PARTY = re.compile(r"(?i)(^|/)(LICENSES?\.chromium\.html|LICENSE\.electron\.txt|node_modules/|\$PLUGINSDIR/|"
                         r"locales/|[^/]*\.(pak|dat)$|(d3dcompiler_47|ffmpeg|libEGL|libGLESv2|vk_swiftshader|vulkan-1|"
                         r"dxcompiler|dxil)\.dll$|elevate\.exe$|package-lock\.json$)")
TAILNET = re.compile(r"\b[a-z0-9-]+\.(tail[0-9a-f]{4,}|[a-z]+-[a-z]+)\.ts\.net\b")
TAILNET_OK = re.compile(r"my-pc\.tail1234\.ts\.net|your-pc|<")


UPDATE_OWNERS: set[str] = set()


@dataclass
class Finding:
    path: str
    line: int
    kind: str
    text: str

    def show(self) -> str:
        return f"{self.path}:{self.line}: {self.kind}: {self.text}"


# ------------------------------------------------------------------ terms that identify someone


def _git(*args: str) -> str:
    try:
        return subprocess.run(["git", *args], capture_output=True, text=True, timeout=10, cwd=ROOT).stdout.strip()
    except Exception:
        return ""


def identity_terms(auto: bool) -> list[str]:
    terms: set[str] = set()
    raw = os.environ.get("ZUVO_PRIVACY_TERMS", "")
    terms |= {t.strip() for t in raw.split(",") if t.strip()}
    f = Path.home() / ".zuvo" / "privacy-terms.txt"
    if f.is_file():
        terms |= {ln.strip() for ln in f.read_text("utf-8", "replace").splitlines() if ln.strip() and not ln.startswith("#")}
    if auto:
        for v in (getpass.getuser(), socket.gethostname(), os.environ.get("COMPUTERNAME", ""),
                  _git("config", "user.name"), _git("config", "user.email")):
            v = (v or "").strip()
            if v:
                terms.add(v)
                terms |= {p for p in re.split(r"[\s._@-]+", v) if len(p) >= 4}
    # The GitHub account that publishes updates is in the update address by design (public on GitHub anyway).
    # It is reported once as a note instead of failing every build; moving the repo to an organisation removes it.
    try:
        pkg = json.loads((ROOT / "frontend" / "package.json").read_text("utf-8"))
        owners = {str(p.get("owner", "")).lower() for p in (pkg.get("build", {}).get("publish") or []) if isinstance(p, dict)}
    except Exception:
        owners = set()
    UPDATE_OWNERS.update(o for o in owners if o)
    terms = {t for t in terms if t.lower() not in owners}
    generic = {"user", "admin", "root", "owner", "desktop", "localhost", "runner", "github", "gmail", "noreply",
               "users", "claude", "zuvo", "jarvis", "com", "local", "home", "build", "windows", "noted"}
    return sorted({t for t in terms if len(t) >= 3 and t.lower() not in generic}, key=len, reverse=True)


# ------------------------------------------------------------------ allow list


def load_allow(root: Path) -> list[tuple[str, str, str]]:
    out = []
    for base in {root, ROOT}:
        f = base / ".privacy-allow"
        if f.is_file():
            for ln in f.read_text("utf-8").splitlines():
                if not ln.strip() or ln.startswith("#"):
                    continue
                parts = ln.split("\t")
                out.append((parts[0].strip(), parts[1].strip() if len(parts) > 1 else "*",
                            parts[2].strip() if len(parts) > 2 else ""))
    return out


def allowed(f: Finding, allow: list[tuple[str, str, str]]) -> bool:
    for glob, kind, text in allow:
        path = f.path.split("!/")[-1]
        hit = fnmatch.fnmatch(path, glob) or fnmatch.fnmatch(path, "*/" + glob)  # also inside a built app
        if hit and (kind in ("*", f.kind)) and (not text or text in f.text):
            return True
    return False


# ------------------------------------------------------------------ scanning text


def _mask(s: str) -> str:
    s = s.strip()
    return s if len(s) <= 6 else s[:3] + "…" + s[-2:]


def scan_text(rel: str, text: str, terms: list[str], tests_ok: bool = False) -> list[Finding]:
    out: list[Finding] = []
    term_res = [(t, re.compile(rf"(?i)(?<![A-Za-z0-9]){re.escape(t)}(?![A-Za-z0-9])")) for t in terms]
    for n, line in enumerate(text.splitlines(), 1):
        if len(line) > 20000:
            line = line[:20000]
        for t, rx in term_res:
            if rx.search(line):
                out.append(Finding(rel, n, "identity", f"{_mask(t)} in: {line.strip()[:120]}"))
        for m in EMAIL.finditer(line):
            e = m.group(0)
            if not EXAMPLE_DOMAINS.search(e) and not e.lower().endswith(("@users.noreply.github.com",)) or \
                    e.lower().endswith("@users.noreply.github.com"):
                if EXAMPLE_DOMAINS.search(e):
                    continue
                out.append(Finding(rel, n, "email", e))
        for m in HOME.finditer(line):
            who = m.group(1).strip().lower()
            if who and who not in HOME_OK and not who.startswith(("<", "%", "$", "{")):
                out.append(Finding(rel, n, "home folder", m.group(0)))
        for m in PHONE.finditer(line):
            p = m.group(0)
            digits = re.sub(r"\D", "", p)
            if 10 <= len(digits) <= 15 and not PHONE_OK.search(digits) and re.search(r"[+ \-()]", p) \
                    and not re.match(r"(19|20)\d{2}(0[1-9]|1[0-2])\d{2}", digits) \
                    and all(len(g) >= 3 for g in re.findall(r"\d+", p)[(1 if p.strip().startswith("+") else 0):]) \
                    and not re.fullmatch(r"\d{4}[- ]\d{2}[- ]\d{2}.*", p.strip()):
                out.append(Finding(rel, n, "phone", p))
        for rx, kind in KEYS:
            for m in rx.finditer(line):
                out.append(Finding(rel, n, kind, _mask(m.group(0))))
        for m in TAILNET.finditer(line):
            if not TAILNET_OK.search(m.group(0)):
                out.append(Finding(rel, n, "private network name", m.group(0)))
    return out


# ------------------------------------------------------------------ binary formats


def png_text(data: bytes) -> list[str]:
    out, i = [], 8
    while i + 8 <= len(data):
        ln, typ = struct.unpack(">I4s", data[i:i + 8])
        if typ in (b"tEXt", b"iTXt", b"zTXt", b"eXIf"):
            out.append(f"{typ.decode()}: {data[i + 8:i + 8 + min(ln, 200)]!r}")
        i += 12 + ln
        if typ == b"IEND":
            break
    return out


def jpeg_exif(data: bytes) -> list[str]:
    i = data.find(b"Exif\x00\x00")
    if i < 0:
        return []
    chunk = data[i:i + 4096]
    hits = [k for k in (b"Artist", b"Copyright", b"GPS", b"XPAuthor", b"OwnerName") if k in chunk]
    return [f"EXIF block ({', '.join(h.decode() for h in hits) or 'present'})"] if hits else []


def mp4_tags(path: Path) -> list[str]:
    exe = shutil.which("ffprobe")
    if not exe:
        return []
    try:
        r = subprocess.run([exe, "-v", "quiet", "-show_entries", "format_tags", "-of", "json", str(path)],
                           capture_output=True, text=True, timeout=30)
        tags = json.loads(r.stdout or "{}").get("format", {}).get("tags", {})
    except Exception:
        return []
    keep = {k: v for k, v in tags.items() if k.lower() not in ("major_brand", "minor_version", "compatible_brands",
                                                               "encoder", "handler_name", "vendor_id")}
    return [f"{k}={v}" for k, v in keep.items()]


def pe_strings(data: bytes) -> dict[str, str]:
    """Windows version strings from an .exe/.dll (CompanyName, LegalCopyright, ...), no extra packages."""
    out = {}
    for key in ("CompanyName", "LegalCopyright", "FileDescription", "ProductName", "OriginalFilename", "InternalName"):
        k = key.encode("utf-16-le")
        i = data.find(k)
        if i < 0:
            continue
        j = i + len(k)
        while j < len(data) - 1 and data[j:j + 2] == b"\x00\x00":
            j += 2
        end = data.find(b"\x00\x00\x00", j)
        if end < 0 or end - j > 400:
            continue
        val = data[j:end + 1].decode("utf-16-le", "replace").strip("\x00 ")
        if val:
            out[key] = val
    return out


def asar_files(path: Path):
    """(name, bytes) for every file inside an Electron app.asar, read directly (no npm package needed)."""
    with open(path, "rb") as f:
        head = f.read(16)
        header_size = struct.unpack("<I", head[4:8])[0]
        json_len = struct.unpack("<I", head[12:16])[0]
        header = json.loads(f.read(json_len).decode("utf-8"))
        base = 8 + header_size

        def walk(node, prefix):
            for name, entry in (node.get("files") or {}).items():
                p = f"{prefix}/{name}" if prefix else name
                if "files" in entry:
                    yield from walk(entry, p)
                elif not entry.get("unpacked"):
                    f.seek(base + int(entry["offset"]))
                    yield p, f.read(int(entry["size"]))

        yield from walk(header, "")


# ------------------------------------------------------------------ walking


def _is_text(name: str, data: bytes) -> bool:
    ext = os.path.splitext(name)[1].lower()
    if ext in TEXT_EXT or name.endswith((".env", "LICENSE", "README")) or "." not in os.path.basename(name):
        return b"\x00" not in data[:4000]
    return False


def scan_blob(rel: str, data: bytes, terms: list[str], release: bool) -> list[Finding]:
    out: list[Finding] = []
    low = rel.replace("\\", "/")
    if THIRD_PARTY.search(low):
        if not terms:
            return []
        text = data.decode("utf-8", "replace") if b"\x00" not in data[:4000] else ""
        for t in terms:
            if (text and re.search(rf"(?i)(?<![A-Za-z0-9]){re.escape(t)}(?![A-Za-z0-9])", text)) or \
                    (not text and (t.encode() in data or t.encode("utf-16-le") in data)):
                out.append(Finding(rel, 0, "identity", _mask(t)))
        return out
    if release and not any(ok.search(low) for ok in NEVER_SHIP_OK):
        for rx, kind in NEVER_SHIP:
            if rx.search(low):
                out.append(Finding(rel, 0, "must not ship", kind))
                break
    ext = os.path.splitext(low)[1].lower()
    if ext == ".png":
        out += [Finding(rel, 0, "picture metadata", t) for t in png_text(data)]
    elif ext in (".jpg", ".jpeg"):
        out += [Finding(rel, 0, "picture metadata", t) for t in jpeg_exif(data)]
    elif ext in (".exe", ".dll"):
        for k, v in pe_strings(data).items():
            for f in scan_text(rel, f"{k}={v}", terms):
                out.append(Finding(rel, 0, f"exe {k}", f.text))
    if _is_text(low, data):
        out += scan_text(rel, data.decode("utf-8", "replace"), terms)
    elif release and ext in (".exe", ".dll", ".node", ".pak", ".bin") and terms:
        # Build paths and names can hide in binaries (debug paths, version strings).
        for t in terms:
            for enc in ("utf-8", "utf-16-le"):
                if t.encode(enc) in data or t.lower().encode(enc) in data:
                    out.append(Finding(rel, 0, "identity in binary", _mask(t)))
                    break
    return out


def source_files(root: Path) -> list[Path]:
    listed = subprocess.run(["git", "ls-files", "-z"], capture_output=True, cwd=root, timeout=60) \
        if (root / ".git").exists() else None
    if listed is not None and listed.returncode == 0 and listed.stdout:
        return [root / p for p in listed.stdout.decode().split("\0") if p]
    out = []
    for dirpath, dirs, files in os.walk(root):
        dirs[:] = [d for d in dirs if d not in SKIP_DIRS and not d.startswith(".")]
        rel = Path(dirpath).relative_to(root).as_posix()
        if rel.split("/")[0] in ("logs", "data", "release", "release-patch", "dist") or "/logs" in rel:
            continue
        out += [Path(dirpath) / f for f in files]
    return out


def scan_path(target: Path, terms: list[str], release: bool, root: Path) -> list[Finding]:
    out: list[Finding] = []
    if target.is_file():
        files = [target]
        base = target.parent
    else:
        files = source_files(target) if not release else [
            Path(d) / f for d, ds, fs in os.walk(target) for f in fs]
        base = target
    for p in files:
        rel = p.relative_to(base).as_posix() if p.is_relative_to(base) else str(p)
        try:
            size = p.stat().st_size
        except OSError:
            continue
        low = p.name.lower()
        if low.endswith(".asar"):
            try:
                for name, data in asar_files(p):
                    if "node_modules/" in name:
                        continue
                    out += scan_blob(f"{rel}!/{name}", data, terms, release)
            except Exception as e:
                out.append(Finding(rel, 0, "unreadable", f"asar: {e}"))
            continue
        if low.endswith(".zip") and release:
            try:
                with zipfile.ZipFile(p) as z:
                    for name in z.namelist():
                        out += scan_blob(f"{rel}!/{name}", z.read(name), terms, release)
            except Exception as e:
                out.append(Finding(rel, 0, "unreadable", f"zip: {e}"))
            continue
        if low.endswith(".exe") and release and size > 5_000_000:
            out += scan_blob(rel, p.read_bytes(), terms, release)  # its own version strings and embedded names
            listing = subprocess.run(["7z", "l", str(p)], capture_output=True, text=True, timeout=120).stdout \
                if shutil.which("7z") else ""
            if "$PLUGINSDIR" not in listing:
                continue  # a program, not an installer
            # An installer: unpack it (and the app archive inside) and scan what would be installed.
            with tempfile.TemporaryDirectory() as tmp:
                subprocess.run(["7z", "x", "-y", f"-o{tmp}/i", str(p)], capture_output=True, timeout=600)
                for inner in Path(tmp, "i").rglob("*.7z"):
                    subprocess.run(["7z", "x", "-y", f"-o{tmp}/a", str(inner)], capture_output=True, timeout=600)
                for sub in (Path(tmp, "i"), Path(tmp, "a")):
                    if sub.exists():
                        out += [Finding(f"{rel}!/{f.path}", f.line, f.kind, f.text)
                                for f in scan_path(sub, terms, release, root)]
            continue
        if size > 60_000_000:
            continue
        if p.suffix.lower() in (".mp4", ".mov", ".m4a"):
            out += [Finding(rel, 0, "video metadata", t) for t in mp4_tags(p)]
            continue
        if not release and p.suffix.lower() in (".exe", ".dll", ".zip", ".7z", ".gif", ".ico", ".woff", ".woff2",
                                                 ".ttf", ".wav", ".mp3", ".onnx", ".bin"):
            continue
        try:
            data = p.read_bytes()
        except OSError:
            continue
        out += scan_blob(rel, data, terms, release)
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("paths", nargs="*", help="what to scan (default: the source tree)")
    ap.add_argument("--release", nargs="+", default=[], help="built app folders, installers or patch zips")
    ap.add_argument("--identity", action="store_true",
                    help="also look for this PC's login and computer name and your git name and email")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    terms = identity_terms(a.identity)
    allow = load_allow(ROOT)
    found: list[Finding] = []
    targets = [(Path(p), False) for p in (a.paths or ([] if a.release else [str(ROOT)]))]
    targets += [(Path(p), True) for p in a.release]
    for t, rel in targets:
        if not t.exists():
            print(f"privacy scan: {t} doesn't exist", file=sys.stderr)
            return 2
        found += scan_path(t.resolve(), terms, rel, ROOT)
    bad = [f for f in found if not allowed(f, allow)]
    if a.json:
        print(json.dumps({"ok": not bad, "findings": [f.__dict__ for f in bad], "allowed": len(found) - len(bad),
                          "terms_checked": len(terms)}, indent=1))
    else:
        for f in bad:
            print(f.show())
        if UPDATE_OWNERS:
            print(f"note: the update address names the GitHub account {', '.join(sorted(UPDATE_OWNERS))} "
                  "(public by design; moving the repository to an organisation removes it).")
        print(f"privacy scan: {len(bad)} finding(s), {len(found) - len(bad)} allowed, "
              f"{len(terms)} identity term(s) checked.")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
