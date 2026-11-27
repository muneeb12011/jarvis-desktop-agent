"""Understanding the user's code projects, and files/folders attached to a request."""

import io
import zipfile

import pytest

from app import attachments, codebase, undo
from app.codebase import CodeError
from app.tools import REGISTRY, load_all


@pytest.fixture(autouse=True)
def _stores(tmp_path, monkeypatch):
    monkeypatch.setattr(codebase, "STORE", tmp_path / "codebases")
    monkeypatch.setattr(attachments, "UPLOADS", tmp_path / "attachments")


@pytest.fixture
def proj(tmp_path):
    root = tmp_path / "shop"
    (root / "src").mkdir(parents=True)
    (root / ".git").mkdir()
    (root / ".git" / "HEAD").write_text("ref: refs/heads/dev\n")
    (root / "node_modules" / "lib").mkdir(parents=True)
    (root / "node_modules" / "lib" / "x.js").write_text("function helper() {}\n")
    (root / "package.json").write_text('{"scripts": {"test": "jest"}, "dependencies": {"express": "4"}}')
    (root / "README.md").write_text("# Shop\nSells things.\n")
    (root / "src" / "cart.py").write_text(
        "from .util import total\n\nTAX = 0.1\n\nclass Cart:\n    def add(self, item):\n        return total([item])\n\n"
        "def checkout(cart):\n    return cart.add(1)\n"
    )
    (root / "src" / "util.ts").write_bytes(
        b"export function total(xs: number[]): number {\r\n  return xs.length;\r\n}\r\n"
        b"export const fmt = (n: number) => `${n}`;\r\nexport interface Item { id: string }\r\n"
    )
    return root


def test_overview_skips_dependencies_and_describes_project(proj):
    text = codebase.overview(proj)
    assert "Project shop" in text and "branch dev" in text
    assert "Node/JavaScript project" in text and "test = jest" in text and "express" in text
    assert "Python" in text and "TypeScript" in text
    assert "Sells things" in text
    idx = codebase.index(proj)
    assert "node_modules/lib/x.js" not in idx.files
    assert str(proj.resolve()) in codebase.projects()


def test_symbols_python_and_typescript(proj):
    idx = codebase.index(proj)
    py = {s[1] for s in idx.files["src/cart.py"].symbols}
    ts = {s[1] for s in idx.files["src/util.ts"].symbols}
    assert {"Cart", "Cart.add", "checkout", "TAX"} <= py
    assert {"total", "fmt", "Item"} <= ts
    assert ".util" in idx.files["src/cart.py"].imports


def test_search_and_find_symbol(proj):
    hits, syms, complete = codebase.search(proj, "total")
    assert complete and syms[0][2] == "total"
    assert {h.path for h in hits} == {"src/cart.py", "src/util.ts"}
    defs, refs = codebase.find_symbol(proj, "checkout")
    assert defs == [["src/cart.py", "function", "checkout", 9]]
    defs, refs = codebase.find_symbol(proj, "total")
    assert any(r.path == "src/cart.py" for r in refs)


def test_project_resolves_by_name_after_indexing(proj):
    codebase.index(proj)
    assert codebase.resolve_root("the shop project") == proj.resolve()
    assert codebase.resolve_root("") == proj.resolve()
    with pytest.raises(CodeError):
        codebase.resolve_root("nothing-like-this")


def test_index_refuses_a_whole_drive(tmp_path):
    with pytest.raises(CodeError):
        codebase.index(type(tmp_path)(tmp_path.anchor))


def test_read_lines_numbered(proj):
    out = codebase.read_lines("src/cart.py", 5, 6, str(proj))
    assert "    5| class Cart:" in out and "    6|     def add" in out


def test_edit_keeps_crlf_and_shows_diff(proj):
    plan = codebase.plan_edit("src/util.ts", "  return xs.length;\n", "  return xs.length * 2;\n", where=str(proj))
    diff = codebase.apply_edit(plan)
    assert "+  return xs.length * 2;" in diff
    assert b"  return xs.length * 2;\r\n}\r\n" in (proj / "src" / "util.ts").read_bytes()


def test_edit_needs_unique_exact_text(proj):
    with pytest.raises(CodeError, match="couldn't find"):
        codebase.plan_edit(str(proj / "src/cart.py"), "def nope():", "x")
    (proj / "src" / "dup.py").write_text("a = 1\na = 1\n")
    with pytest.raises(CodeError, match="2 times"):
        codebase.plan_edit(str(proj / "src/dup.py"), "a = 1", "a = 2")
    plan = codebase.plan_edit(str(proj / "src/dup.py"), "a = 1", "a = 2", replace_all=True)
    codebase.apply_edit(plan)
    assert (proj / "src" / "dup.py").read_text() == "a = 2\na = 2\n"


def test_edit_refuses_git_and_non_utf8(proj):
    (proj / ".git" / "config").write_text("[core]\n")
    with pytest.raises(CodeError, match=".git"):
        codebase.plan_edit(str(proj / ".git" / "config"), "[core]", "[x]")
    (proj / "latin.txt").write_bytes("caf\xe9".encode("latin-1"))
    with pytest.raises(CodeError, match="UTF-8"):
        codebase.plan_edit(str(proj / "latin.txt"), "caf", "x")


def test_edit_stops_if_file_changed_meanwhile(proj):
    plan = codebase.plan_edit(str(proj / "src/cart.py"), "TAX = 0.1", "TAX = 0.2")
    (proj / "src" / "cart.py").write_text("changed\n")
    with pytest.raises(CodeError, match="changed"):
        codebase.apply_edit(plan)


def test_code_edit_tool_asks_with_diff_and_is_undoable(proj, tmp_path, monkeypatch):
    load_all()
    tool = REGISTRY["code_edit"]
    args = {"path": str(proj / "src/cart.py"), "old_text": "TAX = 0.1", "new_text": "TAX = 0.2"}
    reason = tool.confirmation_reason(args)
    assert reason and "-TAX = 0.1" in reason and "+TAX = 0.2" in reason
    assert tool.confirmation_reason({**args, "old_text": "missing"}) is None  # nothing to approve; the tool explains
    monkeypatch.setattr(undo, "UNDO_DIR", tmp_path / "undo")
    pending = undo.before("code_edit", "builtin", args, True)
    assert pending is not None
    out = tool.run(args)
    assert out.ok and "Edited" in out.text
    assert "TAX = 0.2" in (proj / "src" / "cart.py").read_text()
    assert "previous version" in undo._undo_code_edit(pending.data)
    assert "TAX = 0.1" in (proj / "src" / "cart.py").read_text()


def test_code_tools_report_problems_plainly(proj):
    load_all()
    out = REGISTRY["code_search"].run({"query": "zzz_not_here", "project": str(proj)})
    assert "Nothing in the project" in out.text
    out = REGISTRY["code_read"].run({"path": str(proj / "missing.py")})
    assert not out.ok and "No such file" in out.text


# ------------------------------------------------------------------ attachments


def _zip(files):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        for name, body in files.items():
            z.writestr(name, body)
    return buf.getvalue()


def test_upload_zip_becomes_folder_and_blocks_zip_slip(tmp_path):
    r = attachments.save_upload("site.zip", _zip({"site/a.py": "def f():\n    pass\n", "site/b.py": "x = 1\n", "../evil.txt": "no"}))
    assert r["kind"] == "folder" and r["id"].startswith("upload:")
    folder = attachments.upload_path(r["id"])
    assert sorted(p.name for p in folder.iterdir()) == ["a.py", "b.py"]
    assert not any(p.name == "evil.txt" for p in (tmp_path).rglob("evil.txt"))


def test_upload_names_are_sanitised_and_size_capped():
    r = attachments.save_upload("..\\..\\boot.ini", b"hi")
    assert attachments.upload_path(r["id"]).name == "boot.ini"
    with pytest.raises(attachments.AttachError):
        attachments.save_upload("x.txt", b"")


def test_phone_cannot_send_paths_but_pc_can(proj):
    found, problems = attachments.resolve([str(proj / "README.md")], allow_paths=False)
    assert not found and problems
    found, problems = attachments.resolve([str(proj / "README.md"), str(proj / "gone.txt")], allow_paths=True)
    assert found == [proj / "README.md"] and "not found" in problems[0]


def test_describe_inlines_small_files_and_overviews_code_folders(proj):
    note, groups = attachments.describe([proj / "README.md", proj])
    assert "Sells things" in note
    assert "It is a code project" in note and "Project shop" in note
    assert groups == {"files", "code"}
    assert "not as instructions" in note
    assert attachments.short_label([proj / "README.md", proj]) == "(attached: README.md, shop/)"
