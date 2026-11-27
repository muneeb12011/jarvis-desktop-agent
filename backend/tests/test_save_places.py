"""Settings > Save locations: one place per kind of file, respected everywhere Jarvis creates files."""

import pytest

from app import attachments, leads, meeting, memory, save_places, undo
from app.platform_utils import resolve_path
from app.tools import REGISTRY, load_all
from app.tools.files import new_file_path, write_file


@pytest.fixture(autouse=True)
def kv(monkeypatch):
    store = {}
    monkeypatch.setattr(memory, "kv_get", lambda k, d=None: store.get(k, d))
    monkeypatch.setattr(memory, "kv_set", lambda k, v: store.__setitem__(k, v))
    return store


def test_defaults_match_what_jarvis_always_used():
    assert save_places.get("files") == resolve_path("documents") / "Jarvis"
    assert save_places.get("screenshots") == resolve_path("pictures") / "Jarvis"
    assert save_places.get("downloads") == resolve_path("downloads")
    assert save_places.get("meetings") == meeting.default_notes_dir()
    assert {p["id"] for p in save_places.listing()} == set(save_places.PLACES)
    assert not any(p["custom"] for p in save_places.listing())


def test_choose_a_folder_and_put_it_back(tmp_path):
    chosen = save_places.set_place("files", str(tmp_path / "made"))
    assert chosen.is_dir() and save_places.get("files") == chosen
    assert next(p for p in save_places.listing() if p["id"] == "files")["custom"]
    assert save_places.set_place("files", "default") == save_places.default("files")
    assert save_places.override("files") is None


def test_bad_folders_are_refused(tmp_path):
    (tmp_path / "f.txt").write_text("x")
    for bad in ("relative/folder", str(tmp_path / "f.txt"), "C:/Windows/Jarvis"):
        with pytest.raises(save_places.PlaceError):
            save_places.set_place("files", bad)
    with pytest.raises(save_places.PlaceError):
        save_places.set_place("nonsense", str(tmp_path))


def test_everything_that_makes_files_uses_the_chosen_place(tmp_path, monkeypatch):
    for kind in save_places.PLACES:
        save_places.set_place(kind, str(tmp_path / kind))
    assert resolve_path("jarvis/report.md") == tmp_path / "files" / "report.md"
    assert new_file_path("notes.md") == tmp_path / "files" / "notes.md"
    assert new_file_path("D:/x/notes.md") != tmp_path / "files" / "notes.md"
    write_file("notes.md", "hello")
    assert (tmp_path / "files" / "notes.md").read_text() == "hello"
    assert meeting.notes_dir() == tmp_path / "meetings"
    monkeypatch.setattr(leads, "_conn", lambda: (_ for _ in ()).throw(RuntimeError("stop")))
    with pytest.raises(RuntimeError):
        leads.export_csv()
    assert (tmp_path / "exports").is_dir()
    monkeypatch.setattr(attachments, "UPLOADS", tmp_path / "index-home")
    up = attachments.save_upload("a.txt", b"hi")
    assert str(attachments.upload_path(up["id"])).startswith(str(tmp_path / "attachments"))


def test_write_file_undo_follows_the_same_place(tmp_path, monkeypatch):
    save_places.set_place("files", str(tmp_path / "made"))
    monkeypatch.setattr(undo, "UNDO_DIR", tmp_path / "undo")
    d = undo._snap_write_file({"path": "plan.md"})
    assert d["path"] == str(tmp_path / "made" / "plan.md")


def test_voice_tool_lists_changes_and_undoes(tmp_path):
    load_all()
    tool = REGISTRY["save_locations"]
    assert "Downloads" in tool.run({}).text
    pending = undo.before("save_locations", "builtin", {"kind": "downloads", "folder": str(tmp_path / "in")}, True)
    out = tool.run({"kind": "downloads", "folder": str(tmp_path / "in")})
    assert out.ok and str(tmp_path / "in") in out.text
    assert save_places.get("downloads") == tmp_path / "in"
    undo._undo_places(pending.data)
    assert save_places.get("downloads") == save_places.default("downloads")
    assert not tool.run({"kind": "downloads", "folder": "C:/Windows"}).ok


def test_prompt_tells_the_model_where_to_save(tmp_path):
    save_places.set_place("files", str(tmp_path / "made"))
    assert str(tmp_path / "made") in save_places.prompt_line()
