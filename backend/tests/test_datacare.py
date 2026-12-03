"""Your data (DATA-CARE.md): backups, restore at the next start, download my data, erase, support report."""

import json
import sqlite3
import zipfile

import pytest

from app import config, datacare, toolsets
from app import tools as tools_mod


@pytest.fixture(autouse=True)
def data(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DATA_DIR", tmp_path)
    with sqlite3.connect(tmp_path / "memory.db") as c:
        c.execute("CREATE TABLE facts (text TEXT)")
        c.execute("INSERT INTO facts VALUES ('likes tea')")
    (tmp_path / "standing_prefs.json").write_text('{"tone": "short"}')
    (tmp_path / ".env").write_text("GROQ_API_KEY=gsk_secret")
    (tmp_path / "connections.vault").write_text("vault")
    (tmp_path / "smallbiz").mkdir()
    (tmp_path / "smallbiz" / "staff.json").write_text("[]")
    return tmp_path


def _fact(root):
    with sqlite3.connect(root / "memory.db") as c:
        return [r[0] for r in c.execute("SELECT text FROM facts")]


def test_a_backup_holds_your_data_and_never_your_keys(data):
    r = datacare.backup()
    names = zipfile.ZipFile(r["path"]).namelist()
    assert {"memory.db", "standing_prefs.json", "smallbiz/staff.json", "MANIFEST.json"} <= set(names)
    assert ".env" not in names and "connections.vault" not in names
    assert r["stores"] == 1 and not r["skipped"]


def test_restore_waits_for_the_next_start_and_backs_up_first(data):
    name = datacare.backup()["name"]
    with sqlite3.connect(data / "memory.db") as c:
        c.execute("UPDATE facts SET text='changed'")
    msg = datacare.request_restore(name)
    assert "next starts" in msg and _fact(data) == ["changed"]  # nothing happens while running
    assert datacare.apply_pending() == "restored"
    assert _fact(data) == ["likes tea"]
    assert any("before-restore" in b["name"] for b in datacare.list_backups())
    assert datacare.apply_pending() == ""  # done once


def test_a_zip_that_isnt_a_clean_backup_is_refused(data):
    bad = datacare.backups_dir() / "zuvo-backup-evil.zip"
    with zipfile.ZipFile(bad, "w") as zf:
        zf.writestr("MANIFEST.json", "{}")
        zf.writestr("../../startup/run.bat", "evil")
    assert "never holds" in datacare.request_restore(bad.name)
    assert not (data / "restore-pending.json").exists()


def test_erase_needs_the_exact_words_and_runs_at_the_next_start(data):
    assert "Not erased" in datacare.request_erase("yes")
    datacare.request_erase("ERASE MY DATA")
    assert (data / "memory.db").exists()
    assert datacare.apply_pending() == "erased"
    assert not (data / "memory.db").exists() and not (data / "smallbiz").exists()
    assert (data / ".env").exists()  # keys are Settings' business, not erased here


def test_cancel_a_pending_restore_or_erase(data):
    datacare.request_erase("ERASE MY DATA")
    assert datacare.cancel_pending() and datacare.apply_pending() == ""


def test_old_backups_are_pruned(data, monkeypatch):
    monkeypatch.setattr(datacare, "KEEP", 2)
    for i in range(4):
        datacare.backup(label=f"n{i}")
    assert len(datacare.list_backups()) == 2


def test_download_my_data_has_a_readme(data):
    r = datacare.export_data()
    z = zipfile.ZipFile(r["path"])
    assert "README.txt" in z.namelist() and "memory.db" in z.namelist() and ".env" not in z.namelist()


def test_support_report_is_scrubbed_and_has_no_databases(data):
    (data / "logs").mkdir()
    (data / "logs" / "jarvis.log").write_text("error for sam.carter@gmail.com in /home/omar/x")
    r = datacare.support_report()
    z = zipfile.ZipFile(r["path"])
    assert not [n for n in z.namelist() if n.endswith(".db")]
    log = z.read("logs/jarvis.log.txt").decode()
    assert "sam.carter@gmail.com" not in log and "/home/omar" not in log
    json.loads(z.read("info.json"))


def test_the_tools_exist_and_restore_always_asks():
    reg = tools_mod.load_all()
    for n in ("backup_now", "list_backups", "restore_backup", "export_my_data", "make_support_report", "stop_all_jobs"):
        assert n in reg
    assert "erase" not in " ".join(reg)  # erasing is never a tool the model can call
    from app.autonomy import HardConfirm

    assert isinstance(reg["restore_backup"].confirm({"name": "x"}), HardConfirm)
    assert "data" in toolsets.keyword_groups("can you back up my memories", {"data", "assistant"})
