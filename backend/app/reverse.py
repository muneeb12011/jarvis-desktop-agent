"""Reverse engineering: see how a program, app folder, file or website works inside (REVERSE.md).

Everything here only reads. Nothing is patched, cracked or sent anywhere. It is meant for the user's own
software and the software they use for their business: get their own data out, learn how an old program stores
it, automate or connect it, check what a program does before trusting it.

- inspect(path): a program (.exe/.dll), an app folder, or any file. What it is built with, what it can do
  (from the Windows functions it imports), version and signer, .NET class/method names and its hidden text,
  installers and bundled apps (PyInstaller, Electron), where its data lives.
- strings(path): readable text inside any file, sorted into web addresses, SQL, paths, registry keys,
  connection strings and messages. Passwords and keys are hidden.
- data(path, table): open an app's database or settings file read-only: SQLite, dBase/FoxPro .dbf, Access
  (when the Access driver is installed), JSON, XML, INI.
- unpack(path): take apart Electron apps (app.asar), PyInstaller programs, zip-based files and archives into
  DATA_DIR/reverse/unpacked/<name>/, plus 7-Zip or ILSpy when the PC has them.
- api_start/api_stop/api_maps: watch Zuvo's own Chrome tab while the user works in a site, then write a map of
  the site's hidden API (endpoints, parameters, the shape of answers, how it signs in) with secrets hidden.
"""

from __future__ import annotations

import contextlib
import json
import logging
import math
import os
import re
import shutil
import sqlite3
import struct
import subprocess
import tarfile
import threading
import time
import zipfile
import zlib
from collections import Counter
from pathlib import Path

from . import config

logger = logging.getLogger(__name__)

MAX_READ = 256 * 1024 * 1024  # never read more than this of one file
STRINGS_WINDOW = 64 * 1024 * 1024
UNPACK_CAP = 1024 * 1024 * 1024
RUN = subprocess.run  # tests swap this


def home() -> Path:
    p = Path(config.DATA_DIR) / "reverse"
    p.mkdir(parents=True, exist_ok=True)
    return p


def _p(path: str) -> Path:
    s = os.path.expandvars(os.path.expanduser(str(path or "").strip().strip('"')))
    if not s:
        raise ValueError("Give me the path of a program, folder or file.")
    p = Path(s)
    if not p.exists():
        raise FileNotFoundError(f"I can't find {s}.")
    return p


def _size(n: int) -> str:
    for unit in ("bytes", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n:.0f} {unit}" if unit == "bytes" else f"{n:.1f} {unit}"
        n /= 1024
    return str(n)


def entropy(b: bytes) -> float:
    if not b:
        return 0.0
    c = Counter(b)
    n = len(b)
    return -sum(v / n * math.log2(v / n) for v in c.values())


# ------------------------------------------------------------------ secrets stay hidden

_SECRET_KV = re.compile(
    r"((?:password|passwd|pwd|pass|secret|api[_-]?key|apikey|access[_-]?key|client[_-]?secret|token|auth|"
    r"private[_-]?key|account[_-]?key|sharedaccesskey)\s*[=:]\s*[\"']?)([^;\"'\s&,}<]{3,})", re.I)
_SECRET_RAW = re.compile(
    r"\b(AKIA[0-9A-Z]{16}|sk-[A-Za-z0-9_\-]{20,}|gh[pousr]_[A-Za-z0-9]{30,}|xox[abpr]-[A-Za-z0-9\-]{10,}|"
    r"AIza[0-9A-Za-z_\-]{35}|eyJ[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{5,}|"
    r"-----BEGIN [A-Z ]*PRIVATE KEY-----)")
_BEARER = re.compile(r"\b(bearer|basic)\s+[A-Za-z0-9._~+/=\-]{8,}", re.I)


def hide_secrets(s: str) -> tuple[str, int]:
    n = 0

    def kv(m):
        nonlocal n
        n += 1
        return m.group(1) + "•••(hidden)"

    def raw(m):
        nonlocal n
        n += 1
        return "•••(hidden key)"

    s = _SECRET_KV.sub(kv, s)
    s = _SECRET_RAW.sub(raw, s)
    s = _BEARER.sub(lambda m: (raw(m) and m.group(1) + " •••(hidden)"), s)
    return s, n


_SECRET_NAME = re.compile(r"(pass|pwd|secret|token|api.?key|pin\b|pincode|hash|salt|otp|cvv|card.?no|private)", re.I)


# ------------------------------------------------------------------ readable text inside any file

_ASCII = re.compile(rb"[\x20-\x7e\t]{6,}")
_UTF16 = re.compile(rb"(?:[\x20-\x7e]\x00){6,}")
_KINDS: list[tuple[str, re.Pattern]] = [
    ("connection strings", re.compile(r"(data source=|server=|initial catalog=|provider=|driver=\{|dsn=|"
                                      r"jdbc:|mongodb(\+srv)?://|postgres(ql)?://|mysql://|redis://|"
                                      r"database=|uid=|user id=)", re.I)),
    ("web addresses", re.compile(r"\b(https?|wss?|ftp)://[^\s\"'<>]{4,}", re.I)),
    ("API paths", re.compile(r"^/?(api|v\d|rest|graphql|odata|services?)/[\w\-/{}.:]+$", re.I)),
    ("SQL", re.compile(r"\b(select\s+.+\s+from|insert\s+into|update\s+\w+\s+set|delete\s+from|create\s+table|"
                       r"alter\s+table|exec(ute)?\s+\w+|create\s+procedure)\b", re.I)),
    ("registry keys", re.compile(r"\b(HKEY_[A-Z_]+|HKLM|HKCU|SOFTWARE\\)[\\\w .\-{}]*", re.I)),
    ("file paths", re.compile(r"([A-Za-z]:\\|\\\\[\w.\-]+\\|%\w+%\\|/(usr|etc|var|home|opt)/)[^\s\"'<>|]*")),
    ("email addresses", re.compile(r"\b[\w.+\-]+@[\w\-]+\.[\w.\-]+\b")),
    ("IP addresses", re.compile(r"\b(?:\d{1,3}\.){3}\d{1,3}(?::\d{2,5})?\b")),
    ("file names", re.compile(r"^[\w\-. ]+\.(dll|exe|db|sqlite|mdb|accdb|dbf|ini|xml|json|config|cfg|dat|log|"
                              r"csv|xlsx?|pdf|rpt|frx|frm)$", re.I)),
    ("messages", re.compile(r"^[A-Z][a-z]+( [a-zA-Z',]+){2,}[.!?:]?$")),
]


def _raw_strings(data: bytes, limit: int = 40000) -> list[str]:
    out: list[str] = []
    seen: set[str] = set()
    for rx, enc in ((_ASCII, "ascii"), (_UTF16, "utf-16-le")):
        for m in rx.finditer(data):
            try:
                s = m.group().decode(enc, "ignore").strip()
            except Exception:
                continue
            if len(s) < 6 or s in seen or _junk(s):
                continue
            seen.add(s)
            out.append(s)
            if len(out) >= limit:
                return out
    return out


def _junk(s: str) -> bool:
    letters = sum(ch.isalpha() for ch in s)
    if letters < len(s) * 0.45 and "://" not in s and "\\" not in s and "=" not in s:
        return True
    return bool(re.fullmatch(r"(.)\1{4,}.*", s)) or bool(re.fullmatch(r"[A-Za-z0-9+/=]{6,12}", s) and not s.isalpha())


def _read_window(p: Path) -> bytes:
    size = p.stat().st_size
    with open(p, "rb") as f:
        if size <= STRINGS_WINDOW + 8 * 1024 * 1024:
            return f.read()
        head = f.read(STRINGS_WINDOW)
        f.seek(size - 8 * 1024 * 1024)
        return head + f.read()


def sort_strings(items: list[str]) -> tuple[dict[str, list[str]], int]:
    kinds: dict[str, list[str]] = {}
    hidden = 0
    for s in items:
        for name, rx in _KINDS:
            if rx.search(s):
                clean, n = hide_secrets(s[:400])
                hidden += n
                kinds.setdefault(name, []).append(clean)
                break
    return kinds, hidden


def strings(path: str, search: str = "", kind: str = "", limit: int = 120) -> str:
    p = _p(path)
    if p.is_dir():
        return "That's a folder. Give me one file inside it (inspect the folder first to pick one)."
    items = _raw_strings(_read_window(p))
    if search:
        words = [w.lower() for w in search.split()]
        items = [s for s in items if all(w in s.lower() for w in words)]
        clean = []
        hidden = 0
        for s in items[:limit]:
            c, n = hide_secrets(s[:400])
            hidden += n
            clean.append(c)
        head = f"{len(items)} pieces of text in {p.name} contain '{search}'"
        tail = f"\n({hidden} passwords/keys hidden.)" if hidden else ""
        return head + (":\n" + "\n".join("- " + c for c in clean) if clean else ".") + tail
    kinds, hidden = sort_strings(items)
    if kind:
        k = next((k for k in kinds if kind.lower().rstrip("s") in k), "")
        if not k:
            return f"No {kind} found in {p.name}. Found: " + ", ".join(f"{k} ({len(v)})" for k, v in kinds.items())
        kinds = {k: kinds[k]}
    lines = [f"Text inside {p.name} ({len(items)} readable pieces):"]
    per = max(8, limit // max(1, len(kinds)))
    for k, v in kinds.items():
        lines.append(f"\n{k} ({len(v)}):")
        lines += ["- " + s for s in v[:per]]
        if len(v) > per:
            lines.append(f"  ...and {len(v) - per} more (ask for kind='{k}')")
    if hidden:
        lines.append(f"\n{hidden} passwords/keys were found and hidden. Open the file yourself to see them.")
    return "\n".join(lines)


# ------------------------------------------------------------------ Windows programs (PE)

_MACHINE = {0x14C: "32-bit x86", 0x8664: "64-bit x64", 0xAA64: "64-bit ARM", 0x1C0: "ARM", 0x200: "Itanium"}
_SUBSYS = {1: "driver", 2: "window app", 3: "console app", 9: "Windows CE", 10: "EFI", 14: "Xbox"}
_CAPS: list[tuple[str, re.Pattern]] = [
    ("talks to the internet", re.compile(r"^(ws2_32|wsock32|wininet|winhttp|urlmon|iphlpapi|dnsapi|httpapi|libcurl)", re.I)),
    ("uses a database", re.compile(r"^(odbc32|sqlite3?|libmysql|libpq|oci|sqlncli|msodbcsql|fbclient|gds32|dbxint|sqlsrv|msado)", re.I)),
    ("encrypts or checks signatures", re.compile(r"^(bcrypt|ncrypt|crypt32|libcrypto|libssl|ssleay|libeay|cryptsp|rsaenh)", re.I)),
    ("reads/writes the registry", re.compile(r"^Reg(Open|Create|Set|Query|Delete)", re.I)),
    ("starts other programs", re.compile(r"^(CreateProcess|ShellExecute|WinExec)", re.I)),
    ("watches the keyboard/mouse", re.compile(r"^(SetWindowsHookEx|GetAsyncKeyState|RegisterRawInputDevices|GetKeyState)$", re.I)),
    ("reads other programs' memory", re.compile(r"^(ReadProcessMemory|WriteProcessMemory|VirtualAllocEx|CreateRemoteThread|OpenProcess)$", re.I)),
    ("takes screenshots", re.compile(r"^(BitBlt|PrintWindow|GetDC|CreateCompatibleBitmap)$", re.I)),
    ("prints", re.compile(r"^(winspool|StartDoc|OpenPrinter)", re.I)),
    ("uses the clipboard", re.compile(r"^(OpenClipboard|SetClipboardData|GetClipboardData)$", re.I)),
    ("uses serial/USB devices", re.compile(r"^(CreateFile.*COM|SetupDi\w+|WinUsb_\w+|hid\.dll|setupapi|winusb)", re.I)),
    ("runs as a Windows service", re.compile(r"^(StartServiceCtrlDispatcher|RegisterServiceCtrlHandler)", re.I)),
    ("loads code at run time", re.compile(r"^(LoadLibrary|GetProcAddress)", re.I)),
    ("sends email", re.compile(r"^(mapi32|MAPISendMail)", re.I)),
    ("uses COM/ActiveX (Office, scripting)", re.compile(r"^(ole32|oleaut32|CoCreateInstance)$", re.I)),
]
_STACK_DLLS: list[tuple[str, re.Pattern]] = [
    (".NET Framework / .NET", re.compile(r"^mscoree\.dll$", re.I)),
    ("Visual Basic 6", re.compile(r"^msvbvm[56]0\.dll$", re.I)),
    ("Qt", re.compile(r"^qt[456](core|gui|widgets)", re.I)),
    ("MFC (C++)", re.compile(r"^mfc\d+u?d?\.dll$", re.I)),
    ("Delphi / C++Builder", re.compile(r"^(borlndmm|rtl\d+|vcl\d+|cc32\d+mt)\.", re.I)),
    ("Python", re.compile(r"^python\d+\.dll$", re.I)),
    ("Java", re.compile(r"^jvm\.dll$", re.I)),
    ("Chromium Embedded (CEF)", re.compile(r"^libcef\.dll$", re.I)),
    ("WebView2 (web page inside a window)", re.compile(r"^webview2loader\.dll$", re.I)),
    ("Flutter", re.compile(r"^flutter_windows\.dll$", re.I)),
    ("Crystal Reports", re.compile(r"^(crpe32|craxdrt|crystaldecisions)", re.I)),
]
_INSTALLERS = [(b"Nullsoft", "NSIS installer"), (b"Inno Setup", "Inno Setup installer"),
               (b"InstallShield", "InstallShield installer"), (b"7z\xbc\xaf\x27\x1c", "7-Zip self-extracting archive"),
               (b"WixBundle", "WiX installer"), (b"Advanced Installer", "Advanced Installer setup"),
               (b"Squirrel", "Squirrel (Electron) installer")]
_PYI_MAGIC = b"MEI\x0c\x0b\x0a\x0b\x0e"
_VERSION_KEYS = ("CompanyName", "FileDescription", "FileVersion", "ProductName", "ProductVersion",
                 "OriginalFilename", "InternalName", "LegalCopyright")


class PE:
    def __init__(self, data: bytes):
        self.d = data
        if data[:2] != b"MZ" or len(data) < 0x40:
            raise ValueError("not a Windows program")
        off = struct.unpack_from("<I", data, 0x3C)[0]
        if data[off:off + 4] != b"PE\0\0":
            raise ValueError("not a Windows program (old DOS file)")
        (self.machine, nsec, self.stamp, _, _, opt_size, self.chars) = struct.unpack_from("<HHIIIHH", data, off + 4)
        opt = off + 24
        self.magic = struct.unpack_from("<H", data, opt)[0]
        self.pe64 = self.magic == 0x20B
        self.subsystem = struct.unpack_from("<H", data, opt + 68)[0]
        nd_off = opt + (108 if self.pe64 else 92)
        nd = min(16, struct.unpack_from("<I", data, nd_off)[0])
        self.dirs = [struct.unpack_from("<II", data, nd_off + 4 + 8 * i) for i in range(nd)]
        self.sections = []
        st = opt + opt_size
        for i in range(min(nsec, 96)):
            name, vsize, va, rsize, rptr = struct.unpack_from("<8sIIII", data, st + 40 * i)
            self.sections.append({"name": name.rstrip(b"\0").decode("latin-1"), "vsize": vsize, "va": va,
                                  "rsize": rsize, "rptr": rptr})

    def dir(self, i: int) -> tuple[int, int]:
        return self.dirs[i] if i < len(self.dirs) else (0, 0)

    def off(self, rva: int) -> int:
        for s in self.sections:
            if s["va"] <= rva < s["va"] + max(s["vsize"], s["rsize"]):
                return rva - s["va"] + s["rptr"]
        return rva if rva < len(self.d) else -1

    def cstr(self, off: int, limit: int = 512) -> str:
        if off < 0:
            return ""
        end = self.d.find(b"\0", off, off + limit)
        return self.d[off:end if end >= 0 else off + limit].decode("latin-1", "ignore")

    def imports(self) -> dict[str, list[str]]:
        rva, size = self.dir(1)
        out: dict[str, list[str]] = {}
        if not rva:
            return out
        o = self.off(rva)
        step = 8 if self.pe64 else 4
        for _ in range(4096):
            if o < 0 or o + 20 > len(self.d):
                break
            oft, _, _, name, ft = struct.unpack_from("<IIIII", self.d, o)
            if not (oft or name or ft):
                break
            dll = self.cstr(self.off(name)).lower()
            funcs: list[str] = []
            t = self.off(oft or ft)
            for _ in range(8192):
                if t < 0 or t + step > len(self.d):
                    break
                v = struct.unpack_from("<Q" if self.pe64 else "<I", self.d, t)[0]
                if not v:
                    break
                if v >> (63 if self.pe64 else 31):
                    funcs.append(f"#{v & 0xFFFF}")
                else:
                    funcs.append(self.cstr(self.off(v & 0x7FFFFFFF) + 2, 256))
                t += step
            if dll:
                out.setdefault(dll, []).extend(f for f in funcs if f)
            o += 20
        return out

    def exports(self) -> list[str]:
        rva, _ = self.dir(0)
        if not rva:
            return []
        o = self.off(rva)
        if o < 0 or o + 40 > len(self.d):
            return []
        n, names = struct.unpack_from("<I", self.d, o + 24)[0], struct.unpack_from("<I", self.d, o + 32)[0]
        no = self.off(names)
        out = []
        for i in range(min(n, 5000)):
            if no < 0 or no + 4 * i + 4 > len(self.d):
                break
            out.append(self.cstr(self.off(struct.unpack_from("<I", self.d, no + 4 * i)[0]), 256))
        return out

    def overlay(self) -> int:
        end = max((s["rptr"] + s["rsize"] for s in self.sections), default=len(self.d))
        sec_rva, sec_size = self.dir(4)  # the signature sits at the end and is not an overlay
        if sec_rva and sec_rva + sec_size >= len(self.d) - 8:
            return max(0, sec_rva - end)
        return max(0, len(self.d) - end)

    def version(self) -> dict[str, str]:
        out: dict[str, str] = {}
        rsrc = next((s for s in self.sections if s["name"] == ".rsrc"), None)
        blob = self.d[rsrc["rptr"]:rsrc["rptr"] + rsrc["rsize"]] if rsrc else self.d[-2 * 1024 * 1024:]
        for key in _VERSION_KEYS:
            k = key.encode("utf-16-le") + b"\0\0"
            i = blob.find(k)
            if i < 0:
                continue
            j = i + len(k)
            while j < len(blob) - 1 and blob[j:j + 2] == b"\0\0":
                j += 2
            end = j
            while end < len(blob) - 1 and blob[end:end + 2] != b"\0\0":
                end += 2
            v = blob[j:end].decode("utf-16-le", "ignore").strip()
            if v and len(v) < 200:
                out[key] = v
        return out

    def signer(self) -> str:
        rva, size = self.dir(4)  # file offset for the certificate table
        if not rva or not size or rva + size > len(self.d):
            return ""
        blob = self.d[rva + 8:rva + size]
        try:
            from cryptography.hazmat.primitives.serialization import pkcs7
            from cryptography.x509.oid import NameOID

            import warnings

            with warnings.catch_warnings():
                warnings.simplefilter("ignore")
                certs = pkcs7.load_der_pkcs7_certificates(blob)
            for c in certs:
                bc = None
                with contextlib.suppress(Exception):
                    from cryptography import x509

                    bc = c.extensions.get_extension_for_class(x509.BasicConstraints).value.ca
                if bc:
                    continue
                cn = c.subject.get_attributes_for_oid(NameOID.COMMON_NAME)
                if cn:
                    return cn[0].value
            return "signed (signer name not readable)"
        except Exception:
            return "signed (signer name not readable)"

    def dotnet(self) -> dict | None:
        rva, _ = self.dir(14)
        if not rva:
            return None
        o = self.off(rva)
        if o < 0:
            return {"runtime": "?"}
        md_rva = struct.unpack_from("<I", self.d, o + 8)[0]
        flags = struct.unpack_from("<I", self.d, o + 16)[0]
        m = self.off(md_rva)
        info: dict = {"il_only": bool(flags & 1)}
        if m < 0 or self.d[m:m + 4] != b"BSJB":
            return info
        vlen = struct.unpack_from("<I", self.d, m + 12)[0]
        info["runtime"] = self.d[m + 16:m + 16 + vlen].rstrip(b"\0").decode("latin-1")
        p = m + 16 + vlen + 2
        nstreams = struct.unpack_from("<H", self.d, p)[0]
        p += 2
        streams = {}
        for _ in range(min(nstreams, 8)):
            so, ss = struct.unpack_from("<II", self.d, p)
            p += 8
            end = self.d.find(b"\0", p)
            name = self.d[p:end].decode("latin-1")
            p = end + 1
            p = (p + 3) & ~3
            streams[name] = (m + so, ss)
        if "#Strings" in streams:
            so, ss = streams["#Strings"]
            names = [x.decode("utf-8", "ignore") for x in self.d[so:so + ss].split(b"\0") if x]
            info["names"] = names
        if "#US" in streams:
            so, ss = streams["#US"]
            info["user_strings"] = _us_heap(self.d[so:so + ss])
        return info


def _us_heap(b: bytes) -> list[str]:
    out = []
    i = 1
    while i < len(b):
        x = b[i]
        if x & 0x80 == 0:
            n, i = x, i + 1
        elif x & 0xC0 == 0x80 and i + 1 < len(b):
            n, i = ((x & 0x3F) << 8) | b[i + 1], i + 2
        elif i + 3 < len(b):
            n, i = ((x & 0x1F) << 24) | (b[i + 1] << 16) | (b[i + 2] << 8) | b[i + 3], i + 4
        else:
            break
        if n == 0:
            continue
        s = b[i:i + n - 1].decode("utf-16-le", "ignore")
        i += n
        if len(s.strip()) >= 3:
            out.append(s)
    return out


def _dotnet_summary(info: dict) -> list[str]:
    lines = [f"Built with .NET (runtime {info.get('runtime', '?')}). Its code can be turned back into C# with ILSpy "
             "(free); unpack does that when ILSpy's command line (ilspycmd) is installed."]
    names = info.get("names") or []
    if names:
        namespaces = Counter(n for n in names if re.fullmatch(r"[A-Z]\w*(\.[A-Z]\w*)+", n)
                             and not n.startswith(("System", "Microsoft")) and not n.endswith((".dll", ".exe"))
                             and not any(re.fullmatch(r"I[A-Z]\w*", seg) for seg in n.split(".")))
        forms = [n for n in names if re.search(r"(Form|Window|Dialog|Page|View)\d*$", n) and n[0].isupper()][:40]
        data = [n for n in names if re.search(r"(Repository|Service|Dal|DAO|DbContext|Manager|Controller|Api|Client|"
                                              r"Invoice|Customer|Product|Order|Ledger|Voucher|Account|Payment|Stock|"
                                              r"Sale|Purchase|Employee|Salary)s?$", n) and n[0].isupper() and "." not in n][:40]
        methods = [n for n in names if re.fullmatch(r"(Get|Load|Save|Insert|Update|Delete|Post|Print|Export|Import|"
                                                     r"Calc|Compute|Login|Validate|Sync|Send|Upload)[A-Z]\w{2,40}", n)][:30]
        if namespaces:
            lines.append("Code areas: " + ", ".join(n for n, _ in namespaces.most_common(12)))
        if forms:
            lines.append("Screens: " + ", ".join(forms))
        if data:
            lines.append("Business classes: " + ", ".join(data))
        if methods:
            lines.append("Actions it has: " + ", ".join(methods))
    us = info.get("user_strings") or []
    if us:
        kinds, hidden = sort_strings(us)
        for k in ("connection strings", "SQL", "web addresses", "API paths"):
            if kinds.get(k):
                lines.append(f"{k.capitalize()} in its code: " + " | ".join(s[:160] for s in kinds[k][:8]))
        if hidden:
            lines.append(f"({hidden} passwords/keys in its code were hidden.)")
    return lines


def _pe_report(p: Path, data: bytes) -> list[str]:
    pe = PE(data)
    lines = []
    ver = pe.version()
    kind = "library (.dll)" if pe.chars & 0x2000 else _SUBSYS.get(pe.subsystem, "program")
    title = ver.get("ProductName") or ver.get("FileDescription") or p.stem
    lines.append(f"{p.name}: {title}, a {_MACHINE.get(pe.machine, hex(pe.machine))} Windows {kind}, {_size(len(data))}.")
    if ver:
        bits = [f"{k}: {v}" for k, v in ver.items() if k in ("CompanyName", "FileVersion", "ProductVersion", "LegalCopyright")]
        if bits:
            lines.append("Version info: " + "; ".join(bits))
    if 631152000 < pe.stamp < time.time() + 86400 * 365:
        lines.append("Built on " + time.strftime("%d %b %Y", time.gmtime(pe.stamp)) + " (from its header; can be faked).")
    sig = pe.signer()
    lines.append(f"Digital signature: {sig}." if sig else "Not digitally signed.")
    imps = pe.imports()
    stack = [name for name, rx in _STACK_DLLS if any(rx.search(d) for d in imps)]
    blob = data[:STRINGS_WINDOW]
    if b"Go build ID:" in blob or b"runtime.gopanic" in blob:
        stack.append("Go")
    if b"/rustc/" in blob or b"rust_panic" in blob:
        stack.append("Rust")
    if b"Embarcadero" in blob or b"Borland" in blob or b"TPF0" in blob:
        stack.append("Delphi / C++Builder") if "Delphi / C++Builder" not in stack else None
    if b"Electron" in blob and b"chrome_elf" in blob:
        stack.append("Electron")
    if b"nuitka" in blob.lower():
        stack.append("Python (Nuitka)")
    net = pe.dotnet()
    if net is not None and ".NET Framework / .NET" not in stack:
        stack.insert(0, ".NET Framework / .NET")
    tail = data[-4096:] if len(data) > 4096 else data
    if _PYI_MAGIC in data[-1024 * 1024:]:
        stack.append("Python (PyInstaller bundle; unpack can take it apart)")
    ov = pe.overlay()
    inst = [label for marker, label in _INSTALLERS if marker in blob or marker in tail]
    if stack:
        lines.append("Built with: " + ", ".join(dict.fromkeys(stack)) + ".")
    if inst:
        lines.append("Looks like: " + ", ".join(inst) + (" (7-Zip can usually open it; unpack uses 7-Zip when installed)." if ov else "."))
    if ov > 64 * 1024:
        lines.append(f"It carries {_size(ov)} of extra data after the program (an installer or bundled files).")
    secs = [s for s in pe.sections if s["rsize"]]
    hi = []
    for s in secs:
        e = entropy(data[s["rptr"]:s["rptr"] + min(s["rsize"], 4 * 1024 * 1024)])
        if e > 7.3 and s["rsize"] > 32 * 1024:
            hi.append(f"{s['name'] or '?'} {e:.1f}")
    names = {s["name"] for s in pe.sections}
    packers = [n for n in ("UPX0", "UPX1", ".aspack", ".themida", ".vmp0", ".enigma1", "MPRESS1", ".petite") if n in names]
    if packers or hi:
        lines.append("Packed or encrypted parts: " + ", ".join(packers + hi) +
                     ". Its inside can't be read as is" + (" (UPX can unpack: upx -d)." if any("UPX" in x for x in packers) else "."))
    caps = []
    for label, rx in _CAPS:
        if any(rx.search(d) for d in imps) or any(rx.search(f) for fs in imps.values() for f in fs):
            caps.append(label)
    if caps:
        lines.append("What it can do (from the Windows functions it uses): " + ", ".join(caps) + ".")
    if imps:
        top = sorted(imps.items(), key=lambda kv: -len(kv[1]))[:14]
        lines.append("Uses: " + ", ".join(f"{d} ({len(f)})" for d, f in top) + (f" and {len(imps) - 14} more" if len(imps) > 14 else ""))
    exps = pe.exports()
    if exps:
        lines.append(f"Offers {len(exps)} functions to other programs: " + ", ".join(exps[:30]) + (" ..." if len(exps) > 30 else ""))
    if net is not None:
        lines += _dotnet_summary(net)
    if b"TPF0" in blob:
        forms = _delphi_forms(blob)
        if forms:
            lines.append("Delphi screens inside: " + ", ".join(forms[:30]))
    return lines


def _delphi_forms(blob: bytes) -> list[str]:
    out = []
    for m in re.finditer(rb"TPF0", blob):
        i = m.end()
        try:
            n = blob[i]
            cls = blob[i + 1:i + 1 + n].decode("latin-1")
            j = i + 1 + n
            k = blob[j]
            name = blob[j + 1:j + 1 + k].decode("latin-1")
        except Exception:
            continue
        if re.fullmatch(r"T\w{1,60}", cls):
            out.append(f"{name or '?'} ({cls})")
    return list(dict.fromkeys(out))


# ------------------------------------------------------------------ other file kinds

_MAGIC: list[tuple[bytes, int, str]] = [
    (b"SQLite format 3\0", 0, "SQLite database"),
    (b"PK\x03\x04", 0, "zip-based file"),
    (b"%PDF", 0, "PDF"),
    (b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1", 0, "old Office / MSI file (OLE)"),
    (b"\x00\x01\x00\x00Standard Jet DB", 0, "Access database (.mdb)"),
    (b"\x00\x01\x00\x00Standard ACE DB", 0, "Access database (.accdb)"),
    (b"\x1f\x8b", 0, "gzip archive"),
    (b"7z\xbc\xaf\x27\x1c", 0, "7-Zip archive"),
    (b"Rar!", 0, "RAR archive"),
    (b"\x7fELF", 0, "Linux program"),
    (b"\xcf\xfa\xed\xfe", 0, "Mac program"),
    (b"\xca\xfe\xba\xbe", 0, "Java class or Mac universal program"),
    (b"\x89PNG", 0, "PNG image"),
    (b"\xff\xd8\xff", 0, "JPEG image"),
    (b"MSCF", 0, "Windows cabinet"),
    (b"ITSF", 0, "Windows help (.chm)"),
    (b"{\\rtf", 0, "RTF document"),
    (b"<?xml", 0, "XML"),
    (b"\x04\x00\x00\x00", 0, "maybe Electron app.asar"),
    (b"ustar", 257, "tar archive"),
    (b"\x01\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00", 0, ""),
]
_DBF_VERSIONS = {0x02, 0x03, 0x30, 0x31, 0x32, 0x43, 0x63, 0x83, 0x8B, 0xCB, 0xF5, 0xFB}
_EMBED = [(b"PK\x03\x04", "zip"), (b"SQLite format 3\0", "SQLite database"), (b"\x89PNG\r\n", "PNG image"),
          (b"\xff\xd8\xff\xe0", "JPEG image"), (b"%PDF-", "PDF"), (b"\x1f\x8b\x08", "gzip"), (b"MZ\x90\x00", "Windows program"),
          (b"<?xml", "XML"), (b"7z\xbc\xaf\x27\x1c", "7-Zip")]


def file_kind(p: Path, head: bytes) -> str:
    if head[:2] == b"MZ":
        return "Windows program"
    for magic, at, label in _MAGIC:
        if label and head[at:at + len(magic)] == magic:
            if label.startswith("maybe Electron") and not _is_asar(head):
                continue
            if label == "zip-based file":
                return _zip_kind(p)
            return label
    if len(head) > 32 and head[0] in _DBF_VERSIONS and p.suffix.lower() in (".dbf", ".dbt", "") and _dbf_header(head):
        return "dBase/FoxPro table (.dbf)"
    if p.suffix.lower() == ".dbf" and _dbf_header(head):
        return "dBase/FoxPro table (.dbf)"
    if p.suffix.lower() == ".asar" and _is_asar(head):
        return "Electron app archive (app.asar)"
    if head.lstrip()[:1] in (b"{", b"["):
        return "JSON"
    if head.lstrip()[:1] == b"<":
        return "XML/HTML"
    if re.match(rb"\s*(;|#|\[[^\]\r\n]{1,80}\]\s*[\r\n])", head):
        return "settings file (INI)"
    if head and sum(32 <= b < 127 or b in (9, 10, 13) for b in head[:4096]) > 0.95 * min(len(head), 4096):
        return "text"
    return "unknown binary"


def _zip_kind(p: Path) -> str:
    try:
        with zipfile.ZipFile(p) as z:
            names = set(z.namelist()[:4000])
    except Exception:
        return "zip-based file"
    if "AndroidManifest.xml" in names:
        return "Android app (.apk)"
    if "META-INF/MANIFEST.MF" in names:
        return "Java app (.jar)"
    if "AppxManifest.xml" in names:
        return "Windows Store app package (.msix/.appx)"
    if any(n.endswith(".nuspec") for n in names):
        return "NuGet package"
    if "[Content_Types].xml" in names:
        return {"word/document.xml": "Word document", "xl/workbook.xml": "Excel workbook",
                "ppt/presentation.xml": "PowerPoint"}.get(next((n for n in ("word/document.xml", "xl/workbook.xml",
                                                                             "ppt/presentation.xml") if n in names), ""), "Office file")
    if any(n.endswith(".nuspec") for n in names):
        return "NuGet package"
    if any(n.endswith(".dist-info/METADATA") for n in names):
        return "Python wheel"
    return "zip archive"


def _is_asar(head: bytes) -> bool:
    if len(head) < 16:
        return False
    a, b, c, d = struct.unpack_from("<IIII", head)
    return a == 4 and 0 < d < 64 * 1024 * 1024 and head[16:18] == b'{"'


def _dbf_header(head: bytes) -> dict | None:
    try:
        ver, yy, mm, dd, nrec, hlen, rlen = struct.unpack_from("<BBBBIHH", head)
    except struct.error:
        return None
    if not (1 <= mm <= 12 and 1 <= dd <= 31 and 33 <= hlen < 65536 and 1 <= rlen < 65536):
        return None
    fields = []
    o = 32
    while o + 32 <= min(len(head), hlen) and head[o] != 0x0D:
        name = head[o:o + 11].split(b"\0")[0].decode("latin-1").strip()
        ftype = chr(head[o + 11])
        flen, dec = head[o + 16], head[o + 17]
        if not name or ftype not in "CNFDLMBGIYTO@+0VW":
            return None
        fields.append({"name": name, "type": ftype, "len": flen, "dec": dec})
        o += 32
    if not fields:
        return None
    return {"version": ver, "updated": f"{1900 + yy if yy > 0 else 2000}-{mm:02d}-{dd:02d}", "records": nrec,
            "header": hlen, "reclen": rlen, "fields": fields}


def _file_report(p: Path) -> list[str]:
    size = p.stat().st_size
    with open(p, "rb") as f:
        head = f.read(64 * 1024)
    kind = file_kind(p, head)
    if kind == "Windows program":
        with open(p, "rb") as f:
            data = f.read(MAX_READ)
        try:
            return _pe_report(p, data)
        except Exception as e:
            return [f"{p.name}: looks like a Windows program but its header is damaged or unusual ({e})."]
    lines = [f"{p.name}: {kind}, {_size(size)}."]
    if kind in ("SQLite database", "dBase/FoxPro table (.dbf)") or kind.startswith("Access database") or \
            kind in ("JSON", "settings file (INI)", "XML", "XML/HTML"):
        lines.append("Use re_data on it to see its tables/settings.")
        try:
            lines.append(data(str(p), limit=3))
        except Exception as e:
            lines.append(f"(Couldn't open it: {e})")
        return lines
    if kind in ("Electron app archive (app.asar)", "Android app (.apk)", "Java app (.jar)", "zip archive", "Python wheel",
                "NuGet package", "Windows Store app package (.msix/.appx)", "gzip archive", "tar archive", "7-Zip archive"):
        lines.append("re_unpack can take it apart into a folder you can read.")
        if kind.endswith("(.apk)") or kind.endswith("(.jar)") or "zip" in kind or kind.endswith(".appx)"):
            with contextlib.suppress(Exception), zipfile.ZipFile(p) as z:
                names = z.namelist()
                lines.append(f"{len(names)} files inside, e.g. " + ", ".join(names[:15]))
        return lines
    if kind in ("unknown binary", "text", "old Office / MSI file (OLE)"):
        lines += _format_probe(p, size)
    return lines


def _format_probe(p: Path, size: int) -> list[str]:
    with open(p, "rb") as f:
        b = f.read(min(size, 16 * 1024 * 1024))
    lines = []
    e = entropy(b[:1024 * 1024])
    lines.append(f"Randomness {e:.2f} of 8: " + ("looks compressed or encrypted." if e > 7.5 else
                                                  "plain structured data or text." if e < 6 else "mixed data."))
    hits = []
    for sig, label in _EMBED:
        for m in re.finditer(re.escape(sig), b[1:]):
            hits.append((m.start() + 1, label))
            if len(hits) > 40:
                break
    if hits:
        c = Counter(label for _, label in hits)
        lines.append("Things packed inside: " + ", ".join(f"{label} x{n} (first at byte {next(o for o, x in hits if x == label)})"
                                                         for label, n in c.most_common(6)))
    rec = _record_size(b[:256 * 1024])
    if rec:
        lines.append(f"It looks like fixed-size records of {rec} bytes ({size // rec} records) — typical of old "
                     "accounting/billing programs. re_strings shows the text fields.")
    return lines


def _record_size(b: bytes) -> int:
    if len(b) < 4096:
        return 0
    best, score = 0, 0.0
    sample = b[:65536]
    for k in range(16, 1025):
        same = sum(1 for i in range(0, len(sample) - k, 7) if sample[i] == sample[i + k])
        total = len(range(0, len(sample) - k, 7))
        s = same / total if total else 0
        if s > score + 0.02:
            best, score = k, s
    return best if score > 0.55 else 0


# ------------------------------------------------------------------ app folders

_DB_EXT = {".db", ".sqlite", ".sqlite3", ".db3", ".mdb", ".accdb", ".sdf", ".fdb", ".gdb", ".mdf", ".ldf", ".dbf",
           ".realm", ".ndf", ".myd", ".ibd", ".frm", ".dat"}
_CFG_EXT = {".config", ".ini", ".xml", ".json", ".yaml", ".yml", ".properties", ".cfg", ".conf", ".env", ".udl", ".dsn"}
_FOLDER_STACK: list[tuple[str, re.Pattern]] = [
    ("Electron (web app in a window; unpack app.asar to read its code)", re.compile(r"(^|/)resources/app\.asar$|(^|/)app\.asar$", re.I)),
    (".NET Core / .NET 5+", re.compile(r"\.(deps|runtimeconfig)\.json$", re.I)),
    ("Java", re.compile(r"(\.jar$|(^|/)jre/|(^|/)jvm\.dll$)", re.I)),
    ("Python", re.compile(r"(python\d+\.dll$|base_library\.zip$|\.pyd$)", re.I)),
    ("Qt", re.compile(r"qt[456]core\w*\.dll$", re.I)),
    ("Visual Basic 6", re.compile(r"(msvbvm60\.dll$|\.ocx$)", re.I)),
    ("Delphi", re.compile(r"(borlndmm\.dll$|\.bpl$)", re.I)),
    ("Microsoft Access front end", re.compile(r"\.(mde|accde|accdr)$", re.I)),
    ("Visual FoxPro", re.compile(r"(vfp\d+r\.dll$|\.(fxp|app|scx|frx)$)", re.I)),
    ("Crystal Reports", re.compile(r"(\.rpt$|crystaldecisions)", re.I)),
    ("Chromium Embedded (CEF)", re.compile(r"libcef\.dll$", re.I)),
    ("NW.js", re.compile(r"(^|/)nw\.dll$", re.I)),
    ("Flutter", re.compile(r"flutter_windows\.dll$", re.I)),
    ("Unity", re.compile(r"unityplayer\.dll$", re.I)),
    ("WebView2", re.compile(r"webview2loader\.dll$", re.I)),
    ("SQL Server LocalDB / Express", re.compile(r"\.(mdf|ldf)$", re.I)),
    ("Firebird database", re.compile(r"(fbclient\.dll$|gds32\.dll$|\.fdb$)", re.I)),
]


def _folder_report(root: Path) -> list[str]:
    files: list[Path] = []
    for dirpath, dirnames, filenames in os.walk(root):
        depth = len(Path(dirpath).relative_to(root).parts)
        dirnames[:] = [d for d in dirnames if depth < 6 and d not in ("node_modules", ".git", "__pycache__")]
        for fn in filenames:
            files.append(Path(dirpath) / fn)
            if len(files) >= 20000:
                break
        if len(files) >= 20000:
            break
    total = sum(_safe_size(f) for f in files)
    rel = [f.relative_to(root).as_posix() for f in files]
    lines = [f"{root.name}: folder with {len(files)} files, {_size(total)}."]
    stack = [label for label, rx in _FOLDER_STACK if any(rx.search(r) for r in rel)]
    exes = sorted((f for f in files if f.suffix.lower() == ".exe"), key=lambda f: -_safe_size(f))
    if stack:
        lines.append("Built with: " + "; ".join(stack) + ".")
    if exes:
        lines.append("Programs: " + ", ".join(f"{e.relative_to(root).as_posix()} ({_size(_safe_size(e))})" for e in exes[:8]))
        main = exes[0]
        with contextlib.suppress(Exception):
            with open(main, "rb") as f:
                data = f.read(MAX_READ)
            pe_lines = _pe_report(main, data)
            lines.append("Main program — " + " ".join(pe_lines[:1] + [x for x in pe_lines[1:] if x.startswith(("Built with", "Version", "Digital", "What it can"))]))
    dbs = [f for f in files if f.suffix.lower() in _DB_EXT and _safe_size(f) > 0]
    dbs = [f for f in dbs if f.suffix.lower() != ".dat" or _looks_db(f)]
    if dbs:
        lines.append("Data files (re_data opens them read-only): " + ", ".join(
            f"{f.relative_to(root).as_posix()} ({_size(_safe_size(f))})" for f in sorted(dbs, key=lambda f: -_safe_size(f))[:15]))
    cfgs = [f for f in files if (f.suffix.lower() in _CFG_EXT or f.name.lower().endswith(".exe.config")) and _safe_size(f) < 2 * 1024 * 1024]
    conns, hidden = _scan_configs(cfgs[:300], root)
    if conns:
        lines.append("Where it connects (from its settings files): " + " | ".join(conns[:10]))
    if hidden:
        lines.append(f"({hidden} passwords/keys in its settings were hidden.)")
    if cfgs:
        lines.append("Settings files: " + ", ".join(f.relative_to(root).as_posix() for f in cfgs[:12]) + (" ..." if len(cfgs) > 12 else ""))
    places = data_places(root.name, extra=_product_names(exes[:1]))
    if places:
        lines.append("It may also keep data in: " + "; ".join(places))
    return lines


def _safe_size(f: Path) -> int:
    try:
        return f.stat().st_size
    except OSError:
        return 0


def _looks_db(f: Path) -> bool:
    try:
        with open(f, "rb") as fh:
            head = fh.read(64)
        return head.startswith(b"SQLite format 3") or bool(_dbf_header(head + b"\0" * 64))
    except OSError:
        return False


_CONN = re.compile(r"(connectionString\s*=\s*\"[^\"]{6,}\"|(data source|server|host)\s*=\s*[^;\"<\n]{2,}(;[^\"<\n]{0,300})?|"
                   r"(jdbc|mongodb(\+srv)?|postgres(ql)?|mysql|redis|amqp)://[^\s\"'<]{4,}|"
                   r"\b(https?)://[^\s\"'<]{6,}/(api|service|services|ws|rest|odata)[^\s\"'<]*)", re.I)


def _scan_configs(cfgs: list[Path], root: Path) -> tuple[list[str], int]:
    out: list[str] = []
    hidden = 0
    for f in cfgs:
        try:
            text = f.read_text("utf-8", "ignore")[:400000]
        except OSError:
            continue
        for m in _CONN.finditer(text):
            s, n = hide_secrets(m.group(0)[:300])
            hidden += n
            item = f"{f.relative_to(root).as_posix()}: {s}"
            if item not in out:
                out.append(item)
    return out, hidden


def _product_names(exes: list[Path]) -> list[str]:
    out = []
    for e in exes:
        with contextlib.suppress(Exception):
            with open(e, "rb") as f:
                v = PE(f.read(MAX_READ)).version()
            out += [v.get("ProductName", ""), v.get("CompanyName", "")]
    return [x for x in out if x and len(x) > 2]


def data_places(name: str, extra: list[str] | None = None) -> list[str]:
    """Folders and registry keys that may hold an app's data, found by its name."""
    names = {n.lower() for n in [name, *(extra or [])] if n and len(n) > 2}
    names = {re.sub(r"\s+(inc|ltd|pvt|limited|corporation|corp)\.?$", "", n) for n in names}
    roots = [os.environ.get(v) for v in ("APPDATA", "LOCALAPPDATA", "PROGRAMDATA", "USERPROFILE")]
    roots = [Path(r) for r in roots if r]
    if os.environ.get("USERPROFILE"):
        roots.append(Path(os.environ["USERPROFILE"]) / "Documents")
    out: list[str] = []
    for r in roots:
        with contextlib.suppress(OSError):
            for d in r.iterdir():
                if d.is_dir() and any(n in d.name.lower() for n in names):
                    out.append(str(d))
                    if len(out) > 10:
                        return out
    out += _registry_places(names)
    return out


def _registry_places(names: set[str]) -> list[str]:
    try:
        import winreg  # type: ignore
    except ImportError:
        return []
    out = []
    for hive, label in ((winreg.HKEY_CURRENT_USER, "HKCU"), (winreg.HKEY_LOCAL_MACHINE, "HKLM")):
        with contextlib.suppress(OSError):
            with winreg.OpenKey(hive, "Software") as k:
                i = 0
                while True:
                    try:
                        sub = winreg.EnumKey(k, i)
                    except OSError:
                        break
                    i += 1
                    if any(n in sub.lower() for n in names):
                        out.append(f"{label}\\Software\\{sub} (registry)")
    return out[:6]


def inspect(path: str) -> str:
    p = _p(path)
    lines = _folder_report(p) if p.is_dir() else _file_report(p)
    text = "\n".join(lines)
    _save_report(p.name, text)
    return text


def _save_report(name: str, text: str) -> None:
    with contextlib.suppress(OSError):
        d = home() / "reports"
        d.mkdir(exist_ok=True)
        safe = re.sub(r"[^\w.\-]+", "_", name)[:80] or "report"
        (d / f"{safe}.md").write_text(f"# {name}\n\n{time.strftime('%Y-%m-%d %H:%M')}\n\n{text}\n", "utf-8")


# ------------------------------------------------------------------ an app's data, read-only

def data(path: str, table: str = "", limit: int = 20) -> str:
    p = _p(path)
    if p.is_dir():
        return "That's a folder. inspect it first to find its data files."
    with open(p, "rb") as f:
        head = f.read(64 * 1024)
    kind = file_kind(p, head)
    limit = max(1, min(int(limit or 20), 200))
    if kind == "SQLite database":
        return _sqlite(p, table, limit)
    if kind == "dBase/FoxPro table (.dbf)":
        return _dbf(p, limit, table)
    if kind.startswith("Access database") or p.suffix.lower() in (".mdb", ".accdb"):
        return _access(p, table, limit)
    if kind == "JSON" or p.suffix.lower() == ".json":
        return _json_outline(p)
    if kind in ("XML", "XML/HTML") or p.suffix.lower() in (".xml", ".config"):
        return _xml_outline(p)
    if kind == "settings file (INI)" or p.suffix.lower() in (".ini", ".cfg", ".conf", ".properties", ".env", ".udl"):
        return _ini(p)
    if p.suffix.lower() in (".mdf", ".ldf"):
        return ("That's a SQL Server database file. It can't be read while SQL Server has it open; ask me to connect "
                "to the server instead (the server name is in the app's settings files) or attach a copy in SQL Server "
                "Management Studio.")
    if p.suffix.lower() in (".fdb", ".gdb"):
        return "That's a Firebird database. It needs the Firebird client (fbclient.dll) and the app's password to open."
    return f"{p.name} is {kind}. I can't open it as a table; re_strings shows the text inside it."


def _redact_row(cols: list[str], row) -> list[str]:
    out = []
    for c, v in zip(cols, row):
        if v is None:
            out.append("")
        elif _SECRET_NAME.search(c or ""):
            out.append("•••")
        elif isinstance(v, (bytes, bytearray, memoryview)):
            out.append(f"<{len(bytes(v))} bytes>")
        else:
            s = str(v).replace("\n", " ")
            out.append(s[:60] + ("…" if len(s) > 60 else ""))
    return out


def _grid(cols: list[str], rows: list[list[str]]) -> str:
    if not rows:
        return " | ".join(cols) + "\n(no rows)"
    return "\n".join([" | ".join(cols)] + [" | ".join(r) for r in rows])


def _sqlite(p: Path, table: str, limit: int) -> str:
    uri = "file:" + p.resolve().as_posix() + "?mode=ro&immutable=1"
    con = sqlite3.connect(uri, uri=True, timeout=2)
    try:
        tabs = [r[0] for r in con.execute("select name from sqlite_master where type in ('table','view') "
                                          "and name not like 'sqlite_%' order by name")]
        if table:
            t = next((x for x in tabs if x.lower() == table.lower()), None)
            if not t:
                return f"No table '{table}'. Tables: " + ", ".join(tabs[:80])
            cur = con.execute(f'select * from "{t}" limit ?', (limit,))
            cols = [d[0] for d in cur.description]
            n = con.execute(f'select count(*) from "{t}"').fetchone()[0]
            rows = [_redact_row(cols, r) for r in cur.fetchall()]
            return f"{t}: {n} rows. First {len(rows)}:\n" + _grid(cols, rows)
        lines = [f"{p.name}: SQLite database with {len(tabs)} tables (opened read-only):"]
        for t in tabs[:60]:
            cols = [r[1] for r in con.execute(f'pragma table_info("{t}")')]
            try:
                n = con.execute(f'select count(*) from "{t}"').fetchone()[0]
            except sqlite3.Error:
                n = "?"
            lines.append(f"- {t} ({n} rows): " + ", ".join(cols[:25]) + (" ..." if len(cols) > 25 else ""))
        if len(tabs) > 60:
            lines.append(f"...and {len(tabs) - 60} more tables")
        lines.append("Name a table to see its rows. Password-like columns are hidden.")
        return "\n".join(lines)
    finally:
        con.close()


def _dbf(p: Path, limit: int, search: str = "") -> str:
    with open(p, "rb") as f:
        head = f.read(65536)
        h = _dbf_header(head)
        if not h:
            return f"{p.name} isn't a dBase table I can read."
        cols = [x["name"] for x in h["fields"]]
        rows = []
        f.seek(h["header"])
        scanned = 0
        while len(rows) < limit and scanned < min(h["records"], 200000):
            rec = f.read(h["reclen"])
            scanned += 1
            if len(rec) < h["reclen"]:
                break
            if rec[:1] == b"*":
                continue
            vals, o = [], 1
            for fl in h["fields"]:
                raw = rec[o:o + fl["len"]]
                o += fl["len"]
                if fl["type"] in "CNFDL":
                    vals.append(raw.decode("cp1252", "ignore").strip())
                else:
                    vals.append(f"<{fl['type']}>")
            if search and not any(search.lower() in v.lower() for v in vals):
                continue
            rows.append(_redact_row(cols, vals))
    desc = ", ".join(f"{x['name']} ({x['type']}{x['len']})" for x in h["fields"][:40])
    memo = " Its long text is in the matching .fpt/.dbt file." if any(x["type"] in "MGB" for x in h["fields"]) else ""
    return (f"{p.name}: dBase/FoxPro table, {h['records']} records, last changed {h['updated']}.{memo}\nColumns: {desc}\n"
            + _grid(cols[:20], [r[:20] for r in rows]))


def _access(p: Path, table: str, limit: int) -> str:
    try:
        import pyodbc  # type: ignore
    except ImportError:
        return ("That's an Access database. Reading it needs pyodbc and Microsoft's free Access Database Engine "
                "(search 'Microsoft Access Database Engine 2016 Redistributable'). Or open it in Access and export "
                "the tables to Excel.")
    conn = (r"DRIVER={Microsoft Access Driver (*.mdb, *.accdb)};DBQ=" + str(p) + ";ReadOnly=1;Exclusive=0;")
    try:
        con = pyodbc.connect(conn, readonly=True, autocommit=True, timeout=5)
    except Exception as e:
        return f"Couldn't open the Access database ({str(e)[:160]}). It may need its password or the Access Database Engine."
    try:
        cur = con.cursor()
        tabs = [r.table_name for r in cur.tables(tableType="TABLE")]
        if table:
            t = next((x for x in tabs if x.lower() == table.lower()), None)
            if not t:
                return f"No table '{table}'. Tables: " + ", ".join(tabs[:80])
            cur.execute(f"SELECT TOP {int(limit)} * FROM [{t}]")
            cols = [d[0] for d in cur.description]
            return f"{t}:\n" + _grid(cols, [_redact_row(cols, r) for r in cur.fetchall()])
        lines = [f"{p.name}: Access database with {len(tabs)} tables:"]
        for t in tabs[:60]:
            cols = [c.column_name for c in cur.columns(table=t)]
            lines.append(f"- {t}: " + ", ".join(cols[:25]))
        return "\n".join(lines)
    finally:
        con.close()


def _shape(v, depth: int = 0):
    if depth > 3:
        return "…"
    if isinstance(v, dict):
        return {k: _shape(x, depth + 1) for k, x in list(v.items())[:40]}
    if isinstance(v, list):
        return [_shape(v[0], depth + 1), f"{len(v)} items"] if v else []
    return type(v).__name__ if v is not None else "null"


def _json_outline(p: Path) -> str:
    raw = p.read_text("utf-8", "ignore")[:5_000_000]
    try:
        obj = json.loads(raw)
    except json.JSONDecodeError as e:
        return f"{p.name} isn't valid JSON ({e})."
    txt = json.dumps(_shape(obj), indent=1)[:5000]
    return f"{p.name}: JSON. Its shape (names and kinds of values, not the values):\n{txt}"


def _xml_outline(p: Path) -> str:
    import xml.etree.ElementTree as ET

    try:
        root = ET.parse(p).getroot()
    except Exception as e:
        return f"{p.name} isn't readable XML ({e})."
    lines = [f"{p.name}: XML, top element <{root.tag}>."]
    seen: Counter = Counter()

    def walk(el, path, depth):
        if depth > 4:
            return
        for ch in list(el)[:200]:
            key = f"{path}/{ch.tag}"
            seen[key] += 1
            if seen[key] == 1:
                attrs = ", ".join(f"{k}={hide_secrets(v[:60])[0]}" if not _SECRET_NAME.search(k) else f"{k}=•••"
                                  for k, v in list(ch.attrib.items())[:6])
                lines.append("  " * depth + f"<{ch.tag}> {attrs}".rstrip())
            walk(ch, key, depth + 1)

    walk(root, root.tag, 1)
    return "\n".join(lines[:200])


def _ini(p: Path) -> str:
    lines = [f"{p.name}: settings file."]
    hidden = 0
    for raw in p.read_text("utf-8", "ignore").splitlines()[:400]:
        s = raw.strip()
        if not s or s[0] in ";#":
            continue
        m = re.match(r"([^=:]+)[=:](.*)", s)
        if m and _SECRET_NAME.search(m.group(1)):
            lines.append(f"{m.group(1).strip()} = •••")
            hidden += 1
            continue
        c, n = hide_secrets(s[:200])
        hidden += n
        lines.append(c)
    if hidden:
        lines.append(f"({hidden} passwords/keys hidden.)")
    return "\n".join(lines)


# ------------------------------------------------------------------ take apart

def _out_dir(p: Path) -> Path:
    d = home() / "unpacked" / re.sub(r"[^\w.\-]+", "_", p.name)[:80]
    if d.exists():
        d = d.with_name(d.name + time.strftime("-%Y%m%d-%H%M%S"))
    d.mkdir(parents=True)
    return d


def _safe_join(base: Path, name: str) -> Path | None:
    name = name.replace("\\", "/").lstrip("/")
    if not name or any(part in ("..", "") for part in name.split("/")) or re.match(r"^[A-Za-z]:", name):
        return None
    t = (base / name).resolve()
    return t if str(t).startswith(str(base.resolve())) else None


def unpack(path: str) -> str:
    p = _p(path)
    if p.is_dir():
        asar = next((x for x in (p / "resources" / "app.asar", p / "app.asar") if x.exists()), None)
        if not asar:
            return "That's a folder. Name the file to take apart (a program, app.asar, .jar/.apk, archive)."
        p = asar
    with open(p, "rb") as f:
        head = f.read(64 * 1024)
    kind = file_kind(p, head)
    if kind == "Electron app archive (app.asar)" or _is_asar(head):
        out = _out_dir(p)
        n = _asar_extract(p, out)
        return _after_unpack(out, f"Took apart the Electron app: {n} files.")
    if kind in ("zip archive", "zip-based file", "Java app (.jar)", "Android app (.apk)", "Python wheel", "NuGet package",
                "Windows Store app package (.msix/.appx)", "Word document", "Excel workbook", "PowerPoint", "Office file"):
        out = _out_dir(p)
        n = _zip_extract(p, out)
        extra = " Java classes stay compiled; a Java decompiler (jadx/CFR) can turn them into source." if kind.endswith(("(.jar)", "(.apk)")) else ""
        return _after_unpack(out, f"Unpacked {n} files.{extra}")
    if kind in ("gzip archive", "tar archive"):
        out = _out_dir(p)
        with tarfile.open(p) as t:
            members = [m for m in t.getmembers() if _safe_join(out, m.name) and (m.isfile() or m.isdir())]
            t.extractall(out, members=members, **({"filter": "data"} if hasattr(tarfile, "data_filter") else {}))
        return _after_unpack(out, f"Unpacked {len(members)} files.")
    if kind == "Windows program":
        with open(p, "rb") as f:
            data_ = f.read(MAX_READ)
        if _PYI_MAGIC in data_[-1024 * 1024:]:
            out = _out_dir(p)
            msg = _pyinstaller_extract(data_, out)
            return _after_unpack(out, msg)
        try:
            net = PE(data_).dotnet()
        except Exception:
            net = None
        if net is not None:
            ilspy = shutil.which("ilspycmd")
            if ilspy:
                out = _out_dir(p)
                r = RUN([ilspy, "-p", "-o", str(out), str(p)], capture_output=True, text=True, timeout=600)
                if r.returncode == 0:
                    return _after_unpack(out, "Turned the .NET program back into C# source with ILSpy.")
                return f"ILSpy couldn't decompile it: {(r.stderr or r.stdout)[-300:]}"
            return ("It's a .NET program. To get its C# source, install ILSpy's command line once "
                    "(dotnet tool install -g ilspycmd), then ask again. inspect already lists its classes, screens and SQL.")
    seven = _seven_zip()
    if seven:
        out = _out_dir(p)
        r = RUN([seven, "x", "-y", f"-o{out}", str(p)], capture_output=True, text=True, timeout=600)
        if r.returncode in (0, 1):
            return _after_unpack(out, "Opened it with 7-Zip.")
        with contextlib.suppress(OSError):
            out.rmdir()
        return f"7-Zip couldn't open it ({(r.stderr or r.stdout).strip()[-200:]})."
    return (f"{p.name} is {kind}. I can't take it apart without 7-Zip (free, 7-zip.org), which opens most installers "
            "and archives. inspect and re_strings still work on it.")


def _seven_zip() -> str:
    for c in (shutil.which("7z"), shutil.which("7za"), r"C:\Program Files\7-Zip\7z.exe", r"C:\Program Files (x86)\7-Zip\7z.exe"):
        if c and Path(c).exists():
            return c
    return ""


def _asar_extract(p: Path, out: Path) -> int:
    with open(p, "rb") as f:
        _, hsize = struct.unpack("<II", f.read(8))
        hdr = f.read(hsize)
        jlen = struct.unpack_from("<I", hdr, 4)[0]
        tree = json.loads(hdr[8:8 + jlen].decode("utf-8"))
        base = 8 + hsize
        count = 0
        total = 0
        unpacked_dir = Path(str(p) + ".unpacked")

        def walk(node: dict, prefix: str):
            nonlocal count, total
            for name, ent in (node.get("files") or {}).items():
                rel = f"{prefix}/{name}" if prefix else name
                if "files" in ent:
                    walk(ent, rel)
                    continue
                t = _safe_join(out, rel)
                if not t:
                    continue
                t.parent.mkdir(parents=True, exist_ok=True)
                if ent.get("unpacked"):
                    src = unpacked_dir / rel
                    if src.exists():
                        shutil.copyfile(src, t)
                        count += 1
                    continue
                size = int(ent.get("size", 0))
                total += size
                if total > UNPACK_CAP:
                    raise ValueError("bigger than 1 GB unpacked; stopped")
                f.seek(base + int(ent.get("offset", 0)))
                t.write_bytes(f.read(size))
                count += 1

        walk(tree, "")
    return count


def _zip_extract(p: Path, out: Path) -> int:
    n = 0
    total = 0
    with zipfile.ZipFile(p) as z:
        for info in z.infolist():
            t = _safe_join(out, info.filename)
            if not t or info.is_dir():
                continue
            total += info.file_size
            if total > UNPACK_CAP:
                break
            t.parent.mkdir(parents=True, exist_ok=True)
            with z.open(info) as src, open(t, "wb") as dst:
                shutil.copyfileobj(src, dst)
            n += 1
    return n


def _pyinstaller_extract(d: bytes, out: Path) -> str:
    pos = d.rfind(_PYI_MAGIC)
    pkg_len, toc, toc_len, pyver = struct.unpack_from(">IIII", d, pos + 8)
    cookie = 88 if b"python" in d[pos + 24:pos + 88].lower() else 24
    pkg_start = pos + cookie - pkg_len
    if pkg_start < 0:
        raise ValueError("the PyInstaller table is damaged")
    o = pkg_start + toc
    end = o + toc_len
    n, scripts = 0, []
    while o < end:
        esize, epos, dsize, usize, flag, typ = struct.unpack_from(">IIIIBc", d, o)
        name = d[o + 18:o + esize].rstrip(b"\0").decode("utf-8", "ignore")
        o += esize
        if esize <= 18:
            break
        blob = d[pkg_start + epos:pkg_start + epos + dsize]
        if flag:
            with contextlib.suppress(zlib.error):
                blob = zlib.decompress(blob)
        t = _safe_join(out, name + (".pyc-code" if typ == b"s" else ""))
        if not t:
            continue
        t.parent.mkdir(parents=True, exist_ok=True)
        t.write_bytes(blob)
        n += 1
        if typ == b"s" and not name.startswith("pyi"):
            scripts.append(name)
    ver = f"{pyver // 100}.{pyver % 100}" if pyver > 99 else f"{pyver // 10}.{pyver % 10}"
    msg = f"Took apart the PyInstaller program (Python {ver}): {n} parts."
    if scripts:
        msg += (" Its own scripts: " + ", ".join(scripts[:10]) + ". They are compiled Python; re_strings reads their text, "
                "and a Python decompiler (pycdc) can turn them back into code.")
    return msg


_IPC = re.compile(r"ipc(?:Main|Renderer)\s*\.\s*(?:handle|on|invoke|send|sendSync)\s*\(\s*['\"`]([\w:\-./]{2,80})['\"`]")
_URL = re.compile(r"['\"`](https?://[^'\"`\s]{6,200})['\"`]")


def _after_unpack(out: Path, msg: str) -> str:
    files = [f for f in out.rglob("*") if f.is_file()]
    lines = [msg, f"Saved in {out} ({len(files)} files)."]
    pkg = out / "package.json"
    if pkg.exists():
        with contextlib.suppress(Exception):
            j = json.loads(pkg.read_text("utf-8", "ignore"))
            deps = list((j.get("dependencies") or {}).keys())
            lines.append(f"App: {j.get('productName') or j.get('name')} {j.get('version', '')}, starts from {j.get('main', 'index.js')}."
                         + (" Uses: " + ", ".join(deps[:20]) if deps else ""))
    js = [f for f in files if f.suffix in (".js", ".cjs", ".mjs", ".ts") and f.stat().st_size < 5 * 1024 * 1024
          and "node_modules" not in f.parts][:600]
    ipc: Counter = Counter()
    urls: Counter = Counter()
    for f in js:
        text = f.read_text("utf-8", "ignore")
        ipc.update(_IPC.findall(text))
        urls.update(u for u in _URL.findall(text) if not re.search(r"(w3\.org|schema|example\.|localhost:\d+/?$|github\.com/[^/]+/[^/]+/(issues|blob))", u))
    if ipc:
        lines.append("Messages between its window and its back end: " + ", ".join(k for k, _ in ipc.most_common(40)))
    if urls:
        clean = [hide_secrets(u)[0] for u, _ in urls.most_common(25)]
        lines.append("Servers it talks to: " + ", ".join(clean))
    kinds = Counter(f.suffix.lower() or "(none)" for f in files)
    lines.append("File kinds: " + ", ".join(f"{k} {v}" for k, v in kinds.most_common(10)))
    lines.append("To read the code: code_overview on that folder, then code_search / code_read.")
    text = "\n".join(lines)
    _save_report(out.name + "-unpacked", text)
    return text


# ------------------------------------------------------------------ a website's hidden API

_cap_lock = threading.RLock()
_cap: dict = {"thread": None, "stop": None, "reqs": {}, "site": "", "started": 0.0, "error": "", "target": ""}
MAX_REQS = 3000
MAX_BODIES = 300
CAPTURE_MINUTES = 30
_KEEP_TYPES = {"XHR", "Fetch", "EventSource", "WebSocket", "Other", "Document"}


def api_start(site: str = "", url: str = "") -> str:
    from . import bgchrome

    with _cap_lock:
        if _cap["thread"] and _cap["thread"].is_alive():
            return f"Already watching{' ' + _cap['site'] if _cap['site'] else ''} ({len(_cap['reqs'])} requests so far). Say stop when done."
        if url:
            bgchrome.open_page(url)
        page = bgchrome._page()
        ws_url = page.get("webSocketDebuggerUrl")
        if not ws_url:
            return "Zuvo's Chrome tab isn't reachable. Open the site with web_open first."
        site = (site or "").strip().lower()
        if not site:
            from urllib.parse import urlparse

            site = urlparse(url or page.get("url", "")).hostname or ""
        stop = threading.Event()
        _cap.update(reqs={}, site=site, started=time.time(), error="", stop=stop, target=page.get("id", ""))
        th = threading.Thread(target=_capture_loop, args=(ws_url, stop), name="zuvo-api-capture", daemon=True)
        _cap["thread"] = th
        th.start()
    return (f"Watching the API{' of ' + site if site else ''} in Zuvo's Chrome. Use the site normally in that window "
            f"(web_show brings it up): open the pages and do the actions you want automated. Say stop when done "
            f"(it stops by itself after {CAPTURE_MINUTES} minutes).")


def _capture_loop(ws_url: str, stop: threading.Event) -> None:
    from . import bgchrome

    try:
        s = bgchrome._Session(ws_url)
    except Exception as e:
        _cap["error"] = f"couldn't attach to Chrome: {e}"
        return
    ws = s.ws
    ids = iter(range(10_000_000, 99_999_999))
    pending: dict[int, str] = {}
    bodies = 0
    try:
        n = next(ids)
        ws.send(json.dumps({"id": n, "method": "Network.enable", "params": {"maxPostDataSize": 65536}}))
        end = time.monotonic() + CAPTURE_MINUTES * 60
        while not stop.is_set() and time.monotonic() < end:
            try:
                raw = ws.recv(timeout=0.5)
            except TimeoutError:
                continue
            except Exception as e:
                if "timed out" in str(e).lower() or type(e).__name__ == "TimeoutError":
                    continue
                _cap["error"] = f"Chrome closed the link: {e}"
                break
            msg = json.loads(raw)
            if "id" in msg:
                rid = pending.pop(msg["id"], None)
                if rid and rid in _cap["reqs"] and "result" in msg:
                    r = msg["result"]
                    body = r.get("body", "")
                    if not r.get("base64Encoded"):
                        _cap["reqs"][rid]["body"] = body[:20000]
                continue
            m, p = msg.get("method", ""), msg.get("params", {})
            if m == "Network.requestWillBeSent":
                if len(_cap["reqs"]) >= MAX_REQS or p.get("type") not in _KEEP_TYPES:
                    continue
                rq = p.get("request", {})
                _cap["reqs"][p["requestId"]] = {"url": rq.get("url", ""), "method": rq.get("method", "GET"),
                                                "headers": rq.get("headers", {}), "post": (rq.get("postData") or "")[:20000],
                                                "type": p.get("type", ""), "t": time.time()}
            elif m == "Network.responseReceived":
                r = _cap["reqs"].get(p.get("requestId"))
                if r is not None:
                    rs = p.get("response", {})
                    r["status"] = rs.get("status")
                    r["mime"] = rs.get("mimeType", "")
            elif m == "Network.loadingFinished":
                rid = p.get("requestId")
                r = _cap["reqs"].get(rid)
                if r and bodies < MAX_BODIES and "json" in (r.get("mime") or "") and r.get("type") != "Document":
                    n = next(ids)
                    pending[n] = rid
                    bodies += 1
                    ws.send(json.dumps({"id": n, "method": "Network.getResponseBody", "params": {"requestId": rid}}))
            elif m == "Network.webSocketCreated":
                _cap["reqs"][p.get("requestId", str(time.time()))] = {"url": p.get("url", ""), "method": "WEBSOCKET",
                                                                      "headers": {}, "post": "", "type": "WebSocket", "t": time.time()}
    finally:
        s.close()


def api_stop() -> str:
    with _cap_lock:
        th = _cap.get("thread")
        if not th:
            return "I'm not watching any site. Say 'watch the API of <site>' to start."
        if _cap.get("stop"):
            _cap["stop"].set()
        th.join(timeout=3)
        _cap["thread"] = None
        reqs = list(_cap["reqs"].values())
        site = _cap["site"]
        err = _cap.get("error", "")
    if not reqs:
        return "Nothing was captured." + (f" ({err})" if err else " Did you use the site in Zuvo's Chrome window (web_show)?")
    amap = build_map(reqs, site)
    return save_map(amap) + (f"\n(Note: {err})" if err else "")


_SEG_ID = re.compile(r"^(\d+|[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}|[0-9a-f]{12,}|"
                     r"[A-Za-z0-9_\-]{20,}|[\w.+\-]+@[\w\-.]+)$", re.I)
_STATIC = re.compile(r"\.(js|css|png|jpe?g|gif|svg|webp|ico|woff2?|ttf|map|mp4|webm)(\?|$)", re.I)
_NOISE = re.compile(r"(google-analytics|googletagmanager|doubleclick|facebook\.net|hotjar|sentry|segment\.io|"
                    r"clarity\.ms|mixpanel|amplitude|newrelic|datadoghq|intercom|/collect\b|/beacon\b|/log(ging)?/|"
                    r"/telemetry|/metrics\b|/tracking|/pixel)", re.I)


def _template(path: str) -> str:
    segs = [("{id}" if _SEG_ID.match(s) and not s.isalpha() else s) for s in path.split("/")]
    return "/".join(segs) or "/"


def _auth_of(headers: dict) -> str:
    h = {k.lower(): v for k, v in (headers or {}).items()}
    if "authorization" in h:
        return (h["authorization"].split(" ", 1)[0] or "token").lower() + " token in the Authorization header"
    for k in h:
        if re.search(r"(api[-_]?key|x-auth|x-token|x-access|x-session)", k):
            return f"key in the {k} header"
    if any(re.search(r"(csrf|xsrf)", k) for k in h):
        return "signed-in cookie + CSRF header"
    return "signed-in cookie (the browser session)"


def build_map(reqs: list[dict], site: str = "") -> dict:
    from urllib.parse import parse_qsl, urlparse

    eps: dict[str, dict] = {}
    for r in reqs:
        u = urlparse(r.get("url", ""))
        if not u.scheme.startswith(("http", "ws")) or _STATIC.search(u.path) or _NOISE.search(r.get("url", "")):
            continue
        if site and site not in (u.hostname or "") and (u.hostname or "") not in site:
            continue
        if r.get("type") == "Document" and r.get("method") == "GET":
            continue
        tpl = _template(u.path)
        gql = ""
        body = None
        if r.get("post"):
            with contextlib.suppress(Exception):
                body = json.loads(r["post"])
            if isinstance(body, dict) and "query" in body and re.search(r"graphql", u.path, re.I):
                gql = body.get("operationName") or re.findall(r"(query|mutation)\s+(\w+)", body.get("query", ""))[0][1]
        key = f"{r.get('method')} {u.hostname}{tpl}" + (f" [{gql}]" if gql else "")
        e = eps.setdefault(key, {"method": r.get("method"), "host": u.hostname, "path": tpl, "graphql": gql,
                                 "count": 0, "query": set(), "body": None, "form": set(), "statuses": set(),
                                 "auth": _auth_of(r.get("headers", {})), "response": None, "example": ""})
        e["count"] += 1
        e["query"].update(k for k, _ in parse_qsl(u.query, keep_blank_values=True))
        if r.get("status"):
            e["statuses"].add(r["status"])
        if isinstance(body, (dict, list)):
            e["body"] = e["body"] or _shape(body)
        elif r.get("post") and "=" in r["post"] and not body:
            e["form"].update(k for k, _ in parse_qsl(r["post"], keep_blank_values=True))
        if r.get("body") and e["response"] is None:
            with contextlib.suppress(Exception):
                e["response"] = _shape(json.loads(r["body"]))
        if not e["example"]:
            ex = u._replace(query="&".join(f"{k}=…" for k, _ in parse_qsl(u.query))).geturl()
            e["example"] = hide_secrets(ex)[0]
    out = []
    for e in sorted(eps.values(), key=lambda x: (-x["count"], x["path"])):
        e["query"] = sorted(e["query"])
        e["form"] = sorted(e["form"])
        e["statuses"] = sorted(e["statuses"])
        out.append(e)
    hosts = Counter(e["host"] for e in out)
    return {"site": site or (hosts.most_common(1)[0][0] if hosts else ""), "made": time.strftime("%Y-%m-%d %H:%M"),
            "requests": len(reqs), "endpoints": out}


def save_map(amap: dict) -> str:
    d = home() / "api"
    d.mkdir(exist_ok=True)
    name = re.sub(r"[^\w.\-]+", "_", amap.get("site") or "site")[:80]
    (d / f"{name}.json").write_text(json.dumps(amap, indent=1, default=list), "utf-8")
    md = render_map(amap)
    (d / f"{name}.md").write_text(md, "utf-8")
    return md + f"\n\nSaved as {d / (name + '.md')} (and .json)."


def render_map(amap: dict, limit: int = 40) -> str:
    eps = amap.get("endpoints", [])
    lines = [f"API map of {amap.get('site') or 'the site'}: {len(eps)} endpoints from {amap.get('requests', 0)} requests "
             f"({amap.get('made', '')}). Secrets are hidden."]
    auths = Counter(e["auth"] for e in eps)
    if auths:
        lines.append("Signs in with: " + "; ".join(a for a, _ in auths.most_common(2)) + ".")
    for e in eps[:limit]:
        head = f"\n{e['method']} {e['host']}{e['path']}" + (f"  (GraphQL {e['graphql']})" if e.get("graphql") else "")
        lines.append(head + f"  ×{e['count']}" + (f"  status {', '.join(map(str, e['statuses']))}" if e.get("statuses") else ""))
        if e.get("query"):
            lines.append("  query: " + ", ".join(e["query"][:20]))
        if e.get("form"):
            lines.append("  form fields: " + ", ".join(e["form"][:20]))
        if e.get("body"):
            lines.append("  sends: " + json.dumps(e["body"])[:300])
        if e.get("response"):
            lines.append("  answers: " + json.dumps(e["response"])[:400])
    if len(eps) > limit:
        lines.append(f"\n...and {len(eps) - limit} more in the saved file.")
    return "\n".join(lines)


def api_maps(site: str = "") -> str:
    d = home() / "api"
    files = sorted(d.glob("*.json")) if d.exists() else []
    if not files:
        return "No API maps yet. Say 'watch the API of <site>', use the site in Zuvo's Chrome, then say stop."
    if site:
        f = next((x for x in files if site.lower() in x.stem.lower()), None)
        if not f:
            return "No map for that site. Maps: " + ", ".join(x.stem for x in files)
        return render_map(json.loads(f.read_text("utf-8")))
    return "API maps: " + ", ".join(f"{x.stem} ({time.strftime('%d %b', time.localtime(x.stat().st_mtime))})" for x in files)


def api_status() -> str:
    th = _cap.get("thread")
    if th and th.is_alive():
        mins = (time.time() - _cap["started"]) / 60
        return f"Watching {_cap['site'] or 'the site'} for {mins:.0f} min, {len(_cap['reqs'])} requests so far."
    return "Not watching any site."
