"""Privacy: nothing that identifies the person leaves the app, and nothing personal can ship in a release."""

import importlib.util
import json
import os
import struct
import zipfile
from pathlib import Path

import pytest

from app import config, privacy

ROOT = Path(__file__).resolve().parents[2]


def _scanner():
    spec = importlib.util.spec_from_file_location("privacy_scan", ROOT / "tools" / "privacy_scan.py")
    mod = importlib.util.module_from_spec(spec)
    import sys

    sys.modules["privacy_scan"] = mod  # dataclasses look their module up by name
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture
def me(monkeypatch, tmp_path):
    privacy._machine_names.cache_clear()
    monkeypatch.setattr(privacy.getpass, "getuser", lambda: "zarakhan")
    monkeypatch.setattr(privacy.socket, "gethostname", lambda: "ZARA-LAPTOP")
    monkeypatch.setenv("COMPUTERNAME", "ZARA-LAPTOP")
    monkeypatch.setenv("USERPROFILE", r"C:\Users\zarakhan")
    monkeypatch.setattr(config, "USER_NAME", "Zara Khan", raising=False)
    monkeypatch.setattr(config, "USER_TITLE", "", raising=False)
    yield
    privacy._machine_names.cache_clear()


def test_scrub_removes_name_login_pc_home_email_and_phone(me):
    raw = (r"Traceback: File C:\Users\zarakhan\Zuvo\backend\app\x.py on ZARA-LAPTOP, user zarakhan; "
           "Zara Khan <zara.k@gmail.com>, call +92 321 4567890. Also /home/omar/notes.txt")
    out = privacy.scrub(raw)
    for leaked in ("zarakhan", "ZARA-LAPTOP", "Zara", "Khan", "zara.k@gmail.com", "4567890", "omar"):
        assert leaked not in out, leaked
    assert "~" in out and "<email>" in out and "<phone>" in out and "<pc>" in out


def test_scrub_keeps_ordinary_text(me):
    s = "Opened Excel and saved Report.xlsx in 2.4 s (step 12 of 30)."
    assert privacy.scrub(s) == s


def test_crash_report_file_has_no_identity(me, tmp_path, monkeypatch):
    from app import crashlog

    monkeypatch.setattr(crashlog, "DIR", tmp_path)
    try:
        raise RuntimeError(r"can't open C:\Users\zarakhan\Desktop\salary.xlsx for Zara Khan")
    except RuntimeError as e:
        path = crashlog.write("test", e)
    text = path.read_text("utf-8")
    assert "zarakhan" not in text and "Zara" not in text and "salary.xlsx" in text


def test_trace_export_strings_are_scrubbed(me):
    from app import trace_export

    out = trace_export._re_redact({"a": [r"C:\Users\zarakhan\file.txt", "mail zara.k@gmail.com"]})
    assert "zarakhan" not in json.dumps(out) and "zara.k@" not in json.dumps(out)


# ------------------------------------------------------------------ the release gate


def _asar(files: dict[str, bytes]) -> bytes:
    """A minimal app.asar, the way Electron lays it out."""
    off, tree, body = 0, {"files": {}}, b""
    for name, data in files.items():
        node = tree
        parts = name.split("/")
        for d in parts[:-1]:
            node = node["files"].setdefault(d, {"files": {}})
        node["files"][parts[-1]] = {"size": len(data), "offset": str(off)}
        off += len(data)
        body += data
    js = json.dumps(tree).encode()
    pickle = struct.pack("<II", len(js) + 4, len(js)) + js
    return struct.pack("<II", 4, len(pickle)) + pickle + body


def test_scanner_finds_identity_contacts_paths_keys_and_files_that_must_not_ship(tmp_path, monkeypatch):
    ps = _scanner()
    monkeypatch.setenv("ZUVO_PRIVACY_TERMS", "Zara Khan")
    app = tmp_path / "app"
    (app / "resources" / "backend" / "data").mkdir(parents=True)
    (app / "resources" / "LICENSE.txt").write_text("Copyright (c) 2026 Zara Khan.")
    (app / "resources" / "backend" / "cfg.py").write_text(
        'OWNER = "zara.k@gmail.com"\nPATH = r"C:\\Users\\zarakhan\\Docs"\nKEY = "AIza' + "B" * 35 + '"\n'
        'EXAMPLE = "ali@example.com"  # fine\nTEL = "+92 321 4567890"\n')
    (app / "resources" / "backend" / "data" / "memory.db").write_bytes(b"SQLite format 3\x00")
    (app / "resources" / "backend" / ".env").write_text("GROQ_API_KEY=x")
    (app / "resources" / "app.asar").write_bytes(_asar({"package.json": b'{"author": "Zara Khan"}',
                                                        "dist/a.js": b"console.log(1)"}))
    found = ps.scan_path(app, ps.identity_terms(False), True, tmp_path)
    kinds = {(Path(f.path).name.split("!/")[-1], f.kind) for f in found}
    assert ("LICENSE.txt", "identity") in kinds
    assert ("cfg.py", "email") in kinds and ("cfg.py", "home folder") in kinds
    assert ("cfg.py", "Google API key") in kinds and ("cfg.py", "phone") in kinds
    assert ("memory.db", "must not ship") in kinds and (".env", "must not ship") in kinds
    assert any(f.path.endswith("app.asar!/package.json") and f.kind == "identity" for f in found)
    assert not any("example.com" in f.text for f in found)


def test_scanner_checks_patch_zips_and_pictures(tmp_path, monkeypatch):
    ps = _scanner()
    monkeypatch.setenv("ZUVO_PRIVACY_TERMS", "zarakhan")
    z = tmp_path / "patch.zip"
    with zipfile.ZipFile(z, "w") as f:
        f.writestr("backend/app/x.py", "# made on C:/Users/zarakhan/dev\n")
    png = b"\x89PNG\r\n\x1a\n" + struct.pack(">I4s", 11, b"tEXt") + b"Author\x00Zara" + b"\x00" * 4 + \
        struct.pack(">I4s", 0, b"IEND") + b"\x00" * 4
    (tmp_path / "shot.png").write_bytes(png)
    found = ps.scan_path(z, ps.identity_terms(False), True, tmp_path)
    assert any(f.kind == "identity" for f in found) and any(f.kind == "home folder" for f in found)
    pics = ps.scan_path(tmp_path / "shot.png", [], False, tmp_path)
    assert any(f.kind == "picture metadata" for f in pics)


def test_scanner_reads_exe_version_strings():
    ps = _scanner()
    blob = b"MZ" + b"\x00" * 50 + "CompanyName".encode("utf-16-le") + b"\x00\x00" + "Zara Khan".encode("utf-16-le") + b"\x00\x00\x00\x00"
    assert ps.pe_strings(blob)["CompanyName"] == "Zara Khan"


def test_the_source_tree_passes_the_gate():
    """Every change runs this: the repo itself has no personal information (generic checks)."""
    ps = _scanner()
    if not (ROOT / ".git").exists():
        pytest.skip("needs the git checkout (only tracked files are the product; data folders are not)")
    allow = ps.load_allow(ROOT)
    bad = [f for f in ps.scan_path(ROOT, ps.identity_terms(False), False, ROOT) if not ps.allowed(f, allow)]
    assert not bad, "\n".join(f.show() for f in bad[:20])
