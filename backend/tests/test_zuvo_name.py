"""The product is called Zuvo; the old name keeps working where people or data still use it."""
from app import config, platform_utils, winapi


def test_default_name_is_zuvo():
    if not config._get("JARVIS_NAME", ""):  # a .env can still choose another name
        assert config.ASSISTANT_NAME == "Zuvo"


def test_own_window_is_recognised_under_both_names():
    for exe, title in (("Jarvis.exe", "Jarvis"), ("Zuvo.exe", "Zuvo")):
        info = winapi.WindowInfo(hwnd=1, title=title, pid=1, exe="c:\\programs\\" + exe, name=exe,
                                 rect=(0, 0, 10, 10), maximized=False, minimized=False)
        assert winapi.is_jarvis(info)
    other = winapi.WindowInfo(hwnd=2, title="Zuvo notes.txt - Notepad", pid=2, exe="c:\\windows\\notepad.exe",
                              name="notepad.exe", rect=(0, 0, 10, 10), maximized=False, minimized=False)
    assert not winapi.is_jarvis(other)


def test_files_folder_shortcut_accepts_both_names(monkeypatch, tmp_path):
    from app import save_places
    monkeypatch.setattr(save_places, "get", lambda kind: tmp_path)
    assert platform_utils._resolve_real("zuvo/a.md") == tmp_path / "a.md"
    assert platform_utils._resolve_real("jarvis/a.md") == tmp_path / "a.md"
