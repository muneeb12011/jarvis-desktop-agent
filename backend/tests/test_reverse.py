"""Reverse engineering on real sample files, without Windows or Chrome."""

from __future__ import annotations

import io
import json
import sqlite3
import struct
import zipfile
import zlib
from pathlib import Path

import pytest

from app import reverse

DISTLIB = Path(__import__("pip").__file__).parent / "_vendor" / "distlib"


@pytest.fixture(autouse=True)
def _clean(tmp_path, monkeypatch):
    from app import config

    monkeypatch.setattr(config, "DATA_DIR", tmp_path / "data")
    for v in ("APPDATA", "LOCALAPPDATA", "PROGRAMDATA", "USERPROFILE"):
        monkeypatch.delenv(v, raising=False)


def test_tools_are_registered_and_routed():
    from app import provenance, toolsets
    from app.tools import load_all

    reg = load_all()
    for n in ("re_inspect", "re_strings", "re_data", "re_unpack", "re_api"):
        assert n in reg and reg[n].category == "reverse"
        assert provenance.kind_for_tool(reg[n])[1] == provenance.UNTRUSTED
    assert "reverse" in toolsets.BUILTIN_GROUPS


def test_real_windows_program():
    exe = DISTLIB / "t64.exe"
    if not exe.exists():
        pytest.skip("no sample exe")
    out = reverse.inspect(str(exe))
    assert "64-bit x64 Windows" in out
    assert "kernel32.dll" in out.lower()
    assert "What it can do" in out
    pe = reverse.PE(exe.read_bytes())
    assert "kernel32.dll" in pe.imports()
    assert (Path(reverse.home()) / "reports" / "t64.exe.md").exists()


def test_strings_sort_and_hide_secrets(tmp_path):
    f = tmp_path / "app.bin"
    f.write_bytes(b"\x00\x01" * 50 + b"Data Source=SRV01;Initial Catalog=Ledger;User ID=sa;Password=Hunter22;\x00"
                  + b"\x00https://api.example-erp.pk/v2/invoices\x00SELECT name, balance FROM customers WHERE id=@id\x00"
                  + "HKEY_CURRENT_USER\\Software\\Busy".encode("utf-16-le") + b"\x00\x00" + b"sk-abcdefghijklmnopqrstuvwxyz123456\x00")
    out = reverse.strings(str(f))
    assert "connection strings" in out and "SQL" in out and "web addresses" in out and "registry keys" in out
    assert "Hunter22" not in out and "sk-abcdefghij" not in out and "hidden" in out
    assert "invoices" in reverse.strings(str(f), search="invoices")


def test_sqlite_read_only_and_password_hidden(tmp_path):
    db = tmp_path / "shop.db"
    con = sqlite3.connect(db)
    con.execute("create table users(id int, name text, password text)")
    con.execute("insert into users values (1, 'Ali', 'secret1')")
    con.execute("create table sales(id int, total real)")
    con.commit()
    con.close()
    out = reverse.data(str(db))
    assert "users (1 rows)" in out and "sales (0 rows)" in out
    rows = reverse.data(str(db), table="users")
    assert "Ali" in rows and "secret1" not in rows and "•••" in rows
    assert "SQLite database" in reverse.inspect(str(db))


def _dbf(path: Path, rows):
    fields = [("CODE", "C", 6), ("NAME", "C", 20), ("AMOUNT", "N", 10)]
    hlen = 32 + 32 * len(fields) + 1
    rlen = 1 + sum(f[2] for f in fields)
    b = struct.pack("<BBBBIHH", 0x03, 124, 11, 20, len(rows), hlen, rlen) + b"\0" * 20
    for name, t, ln in fields:
        b += name.encode().ljust(11, b"\0") + t.encode() + b"\0" * 4 + bytes([ln, 0]) + b"\0" * 14
    b += b"\x0d"
    for r in rows:
        b += b" " + r[0].ljust(6).encode() + r[1].ljust(20).encode() + r[2].rjust(10).encode()
    path.write_bytes(b + b"\x1a")


def test_foxpro_dbf_table(tmp_path):
    f = tmp_path / "LEDGER.DBF"
    _dbf(f, [("C001", "Ali Traders", "50000.00"), ("C002", "Bilal & Sons", "1200.50")])
    out = reverse.data(str(f))
    assert "2 records" in out and "last changed 2024-11-20" in out
    assert "Ali Traders" in out and "Bilal & Sons" in out
    assert "Bilal" in reverse.data(str(f), table="bilal") and "Ali Traders" not in reverse.data(str(f), table="bilal")


def test_app_folder_finds_stack_data_and_connections(tmp_path):
    app = tmp_path / "BusyWin"
    (app / "resources").mkdir(parents=True)
    exe = DISTLIB / "t64.exe"
    if exe.exists():
        (app / "Busy.exe").write_bytes(exe.read_bytes())
    (app / "Busy.exe.config").write_text('<configuration><connectionStrings><add name="db" connectionString='
                                         '"Data Source=.\\SQLEXPRESS;Initial Catalog=BusyComp0001;Password=pw123" />'
                                         '</connectionStrings></configuration>')
    _dbf(app / "ITEMS.DBF", [("I1", "Cement", "1450")])
    (app / "vfp9r.dll").write_bytes(b"MZ")
    out = reverse.inspect(str(app))
    assert "Visual FoxPro" in out
    assert "ITEMS.DBF" in out
    assert "BusyComp0001" in out and "pw123" not in out


def _asar(path: Path, files: dict[str, bytes]):
    tree, blob, off = {"files": {}}, b"", 0
    for name, data in files.items():
        node = tree
        parts = name.split("/")
        for d in parts[:-1]:
            node = node["files"].setdefault(d, {"files": {}})
        node["files"][parts[-1]] = {"size": len(data), "offset": str(off)}
        blob += data
        off += len(data)
    j = json.dumps(tree).encode()
    pickled = struct.pack("<II", len(j) + 4, len(j)) + j
    pickled += b"\0" * (-len(pickled) % 4)
    path.write_bytes(struct.pack("<II", 4, len(pickled)) + pickled + blob)


def test_unpack_electron_asar(tmp_path):
    a = tmp_path / "app.asar"
    _asar(a, {"package.json": b'{"name":"shopdesk","version":"2.1.0","main":"main.js","dependencies":{"axios":"1"}}',
              "main.js": b"ipcMain.handle('save-invoice', x); fetch('https://api.shopdesk.pk/v1/orders')",
              "../evil.txt": b"no"})
    out = reverse.unpack(str(a))
    assert "Electron" in out and "shopdesk 2.1.0" in out
    assert "save-invoice" in out and "api.shopdesk.pk" in out
    assert not (tmp_path / "evil.txt").exists()


def test_unpack_zip_blocks_escape(tmp_path):
    z = tmp_path / "plugin.jar"
    with zipfile.ZipFile(z, "w") as zf:
        zf.writestr("META-INF/MANIFEST.MF", "Main-Class: a.B\n")
        zf.writestr("a/B.class", b"\xca\xfe\xba\xbe")
        zf.writestr("../../escape.txt", "x")
    out = reverse.unpack(str(z))
    assert "Unpacked 2 files" in out and "Java" in out


def test_pyinstaller_bundle(tmp_path):
    exe = DISTLIB / "t64.exe"
    if not exe.exists():
        pytest.skip("no sample exe")
    stub = exe.read_bytes()
    entries = [("billing", b"s", zlib.compress(b"print('billing app')"), 1), ("PYZ-00.pyz", b"z", b"PYZ\0data", 0)]
    data, toc = b"", b""
    for name, typ, blob, flag in entries:
        nm = name.encode() + b"\0"
        nm += b"\0" * (-(18 + len(nm)) % 16)
        toc += struct.pack(">IIIIBc", 18 + len(nm), len(data), len(blob), len(blob), flag, typ) + nm
        data += blob
    pkg = data + toc
    cookie_len = 88
    total = len(pkg) + cookie_len
    cookie = reverse._PYI_MAGIC + struct.pack(">IIII", total, len(data), len(toc), 311) + b"python311.dll".ljust(64, b"\0")
    f = tmp_path / "billing.exe"
    f.write_bytes(stub + pkg + cookie)
    assert "PyInstaller" in reverse.inspect(str(f))
    out = reverse.unpack(str(f))
    assert "Python 3.11" in out and "billing" in out
    d = next((reverse.home() / "unpacked").iterdir())
    assert (d / "billing.pyc-code").read_bytes() == b"print('billing app')"


def test_unknown_binary_records(tmp_path):
    rec = b"INV" + b"\x00" * 5 + b"CUSTOMER NAME HERE  " + b"\x01\x02\x03\x04" + b"\x00" * 32
    f = tmp_path / "SALES.DAT"
    f.write_bytes(b"".join(rec[:3] + bytes([i % 256]) + rec[4:] for i in range(400)))
    out = reverse.inspect(str(f))
    assert f"records of {len(rec)} bytes" in out


def test_api_map_groups_ids_and_hides_tokens():
    reqs = [
        {"url": "https://erp.example.pk/api/v1/invoices/1043?include=items&token=abc123secret", "method": "GET",
         "headers": {"Authorization": "Bearer eyJhbGciOi.xyz.abc"}, "type": "XHR", "status": 200, "mime": "application/json",
         "body": json.dumps({"id": 1043, "customer": {"name": "Ali"}, "items": [{"sku": "A1", "qty": 2}]})},
        {"url": "https://erp.example.pk/api/v1/invoices/1044?include=items", "method": "GET", "headers": {},
         "type": "XHR", "status": 200},
        {"url": "https://erp.example.pk/api/v1/invoices", "method": "POST", "headers": {}, "type": "Fetch",
         "post": json.dumps({"customer_id": 7, "lines": [{"sku": "A1", "qty": 1}]}), "status": 201},
        {"url": "https://www.google-analytics.com/collect?v=1", "method": "POST", "headers": {}, "type": "XHR"},
        {"url": "https://erp.example.pk/static/app.js", "method": "GET", "headers": {}, "type": "Other"},
    ]
    m = reverse.build_map(reqs, "erp.example.pk")
    paths = [(e["method"], e["path"]) for e in m["endpoints"]]
    assert ("GET", "/api/v1/invoices/{id}") in paths and ("POST", "/api/v1/invoices") in paths
    assert len(m["endpoints"]) == 2
    get = next(e for e in m["endpoints"] if e["method"] == "GET")
    assert get["count"] == 2 and "include" in get["query"] and "bearer" in get["auth"]
    md = reverse.save_map(m)
    assert "abc123secret" not in md and "eyJhbGciOi" not in md
    assert "customer" in md and "erp.example.pk" in reverse.api_maps()


def test_api_capture_through_fake_chrome(monkeypatch):
    import queue

    from app import bgchrome

    events = queue.Queue()
    sent = []

    class WS:
        def send(self, s):
            m = json.loads(s)
            sent.append(m)
            if m["method"] == "Network.getResponseBody":
                events.put(json.dumps({"id": m["id"], "result": {"body": '{"ok": true, "rows": [1]}', "base64Encoded": False}}))

        def recv(self, timeout=None):
            try:
                return events.get(timeout=timeout)
            except queue.Empty:
                raise TimeoutError

        def close(self):
            pass

    monkeypatch.setattr(bgchrome, "_page", lambda: {"id": "t1", "url": "https://shop.example.pk/", "webSocketDebuggerUrl": "ws://x"})
    monkeypatch.setattr(bgchrome, "CONNECT", lambda url: WS())
    assert "Watching" in reverse.api_start()
    for ev in ({"method": "Network.requestWillBeSent", "params": {"requestId": "r1", "type": "Fetch",
                "request": {"url": "https://shop.example.pk/api/cart/55", "method": "GET", "headers": {}}}},
               {"method": "Network.responseReceived", "params": {"requestId": "r1", "response": {"status": 200, "mimeType": "application/json"}}},
               {"method": "Network.loadingFinished", "params": {"requestId": "r1"}}):
        events.put(json.dumps(ev))
    import time

    for _ in range(50):
        if reverse._cap["reqs"].get("r1", {}).get("body"):
            break
        time.sleep(0.05)
    out = reverse.api_stop()
    assert "GET shop.example.pk/api/cart/{id}" in out and '"rows"' in out
    assert sent[0]["method"] == "Network.enable"
