"""Crash reports stay on the PC, with keys removed (crashlog.py)."""

from app import crashlog


def test_write_redacts_and_prunes(tmp_path, monkeypatch):
    monkeypatch.setattr(crashlog, "DIR", tmp_path / "crashes")
    monkeypatch.setattr(crashlog, "KEEP", 3)
    key = "sk-ant-api03-" + "x" * 40
    try:
        raise RuntimeError(f"boom with {key}")
    except RuntimeError as e:
        path = crashlog.write("test", e)
    assert path is not None and path.exists()
    text = path.read_text(encoding="utf-8")
    assert "RuntimeError" in text and key not in text and "Zuvo" in text
    for n in range(5):
        crashlog.write(f"again {n}", tb_text=f"Error {n}")
    assert len(list((tmp_path / "crashes").glob("*.txt"))) <= 3
    assert crashlog.recent(2) and crashlog.recent(2)[0]["error"]


def test_install_is_skipped_under_pytest():
    import sys

    before = sys.excepthook
    crashlog.install()
    assert sys.excepthook is before
