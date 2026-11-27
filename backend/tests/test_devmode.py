"""Developer mode: VS Code launching, repo map/areas, git tools and their approvals, PowerShell know-how."""

import shutil
import subprocess

import pytest

from app import codebase, devmode, policy, undo
from app.autonomy import HardConfirm
from app.tools import REGISTRY, load_all
from app.tools.system import _confirm_shell

load_all()

needs_git = pytest.mark.skipif(shutil.which("git") is None, reason="git not installed")


@pytest.fixture(autouse=True)
def _stores(tmp_path, monkeypatch):
    monkeypatch.setattr(codebase, "STORE", tmp_path / "codebases")
    monkeypatch.setenv("GIT_AUTHOR_NAME", "Test")
    monkeypatch.setenv("GIT_AUTHOR_EMAIL", "t@example.com")
    monkeypatch.setenv("GIT_COMMITTER_NAME", "Test")
    monkeypatch.setenv("GIT_COMMITTER_EMAIL", "t@example.com")
    policy.reset_for_tests()


@pytest.fixture
def proj(tmp_path):
    root = tmp_path / "shop"
    (root / "app").mkdir(parents=True)
    (root / "web").mkdir()
    (root / "app" / "__init__.py").write_text("")
    (root / "app" / "util.py").write_text("def total(xs):\n    return sum(xs)\n\n\nclass Money:\n    pass\n")
    (root / "app" / "cart.py").write_text("from .util import total\n\n\nclass Cart:\n    def add(self, x):\n        return total([x])\n")
    (root / "app" / "orders.py").write_text("from app.util import Money\n\n\ndef place_order():\n    return Money()\n")
    (root / "web" / "api.ts").write_text("import { fmt } from './fmt';\nexport function login() { return fmt(1); }\n")
    (root / "web" / "fmt.ts").write_text("export const fmt = (n: number) => `${n}`;\n")
    return root


def test_repo_map_ranks_depended_on_files_first(proj):
    text = devmode.repo_map(str(proj))
    lines = text.splitlines()
    assert "app/util.py" in lines[2]  # imported by two files
    assert "used by 2" in lines[2] and "total:1" in lines[2]
    focused = devmode.repo_map(str(proj), focus="login")
    assert focused.splitlines()[2].startswith("web/api.ts")
    counts, _ = devmode.dependency_counts(codebase.cached_or_build(str(proj)))
    assert counts["web/fmt.ts"] == 1


def test_areas_summarises_each_part(proj):
    text = devmode.areas(str(proj))
    assert "- app/:" in text and "- web/:" in text
    assert "key file app/util.py" in text


def test_vscode_args_open_project_and_goto_line(proj, monkeypatch):
    (proj / ".git").mkdir()
    args = devmode.vscode_args("code", proj / "app" / "cart.py", line=5)
    assert args[0] == "code" and str(proj) in args and args[-2] == "-g" and args[-1].endswith("cart.py:5:1")
    assert devmode.vscode_args("code", proj, new_window=True) == ["code", "-n", str(proj)]
    monkeypatch.setattr(devmode, "find_vscode", lambda: None)
    with pytest.raises(codebase.CodeError, match="VS Code"):
        devmode.open_in_vscode(proj)


def test_scaffold_never_overwrites(tmp_path):
    folder, made = devmode.scaffold("My App", str(tmp_path), "python")
    assert (folder / "main.py").read_text().count("My App") == 1
    assert any(p.name == "test_main.py" for p in made)
    pkg_folder, _ = devmode.scaffold("web-thing", str(tmp_path), "node")
    assert '"name": "web-thing"' in (pkg_folder / "package.json").read_text()
    with pytest.raises(codebase.CodeError, match="already exists"):
        devmode.scaffold("My App", str(tmp_path), "python")
    with pytest.raises(codebase.CodeError):
        devmode.scaffold("../evil", str(tmp_path), "empty")


def test_new_project_tool_is_undoable(tmp_path, monkeypatch):
    monkeypatch.setattr(devmode, "find_vscode", lambda: None)
    res = REGISTRY["vscode_new_project"].run({"name": "demo", "parent": str(tmp_path), "kind": "web", "git_init": False})
    assert res.ok and res.undo == {"copied": [str(tmp_path / "demo")]}
    assert "VS Code" in res.text  # says it couldn't open it, but the project is made
    monkeypatch.setattr(undo, "UNDO_DIR", tmp_path / "undo")
    msg = undo.SPECS["vscode_new_project"][1](res.undo)
    assert "Removed demo" in msg and not (tmp_path / "demo").exists()


def test_powershell_help_and_rules():
    assert "-LiteralPath" in devmode.powershell_help("")
    port = devmode.powershell_help("which process uses port 3000")
    assert "Get-NetTCPConnection" in port
    assert "Import-Csv" in devmode.powershell_help("data")


def test_shell_git_remote_and_destructive_always_ask():
    assert _confirm_shell({"command": "git status"}) is None
    assert _confirm_shell({"command": "git diff"}) is None
    for cmd in ("git push origin main", "git reset --hard HEAD~1", "git clean -fd", "git push --force"):
        assert isinstance(_confirm_shell({"command": cmd}), HardConfirm), cmd
    assert not isinstance(_confirm_shell({"command": "git commit -m x"}), HardConfirm)


def test_policy_marks_git_reads_read_only_and_push_critical():
    assert policy.is_read_only(REGISTRY["git_status"]) and policy.is_read_only(REGISTRY["code_map"])
    assert not policy.is_read_only(REGISTRY["git_commit"])
    reason, blocked = policy.decide(REGISTRY["git_push"], {}, None)
    assert isinstance(reason, HardConfirm) and blocked is None
    # a routine (not the user) trying to commit has to ask
    reason, _ = policy.decide(REGISTRY["git_commit"], {"message": "x"}, None, automated=True)
    assert isinstance(reason, HardConfirm)


def test_plain_git_errors():
    assert "sign in" in devmode.plain_git_error("fatal: could not read Username for 'https://github.com'")
    assert "Pull first" in devmode.plain_git_error(" ! [rejected] main -> main (fetch first)")
    assert "isn't a git repository" in devmode.plain_git_error("fatal: not a git repository")


def _git(root, *args):
    subprocess.run(["git", "-C", str(root), *args], check=True, capture_output=True)


@needs_git
def test_git_status_commit_undo_and_secrets(proj, monkeypatch, tmp_path):
    _git(proj, "init", "-q", "-b", "main")
    (proj / ".env").write_text("KEY=secret\n")
    st = REGISTRY["git_status"].run({"project": str(proj)})
    assert st.ok and "on branch main" in st.text and "new: .env" in st.text

    confirm = REGISTRY["git_commit"].confirmation_reason({"project": str(proj), "message": "first", "all": True})
    assert confirm and "Commit" in confirm and "app/cart.py" in confirm

    res = REGISTRY["git_commit"].run({"project": str(proj), "message": "first", "all": True})
    assert res.ok, res.text
    assert "Left out .env" in res.text
    tracked = subprocess.run(["git", "-C", str(proj), "ls-files"], capture_output=True, text=True).stdout
    assert ".env" not in tracked and "app/cart.py" in tracked

    (proj / "app" / "cart.py").write_text("# changed\n")
    diff = REGISTRY["git_diff"].run({"project": str(proj)})
    assert "# changed" in diff.text
    res2 = REGISTRY["git_commit"].run({"project": str(proj), "message": "second", "files": ["app/cart.py"]})
    assert res2.ok
    assert "second" in REGISTRY["git_log"].run({"project": str(proj)}).text

    msg = undo.SPECS["git_commit"][1](res2.undo)
    assert "Took back" in msg
    log = REGISTRY["git_log"].run({"project": str(proj)}).text
    assert "  second" not in log and log.endswith("first")
    assert "app/cart.py" in subprocess.run(["git", "-C", str(proj), "diff", "--cached", "--name-only"], capture_output=True, text=True).stdout


@needs_git
def test_git_branch_and_push_to_local_remote(proj, tmp_path):
    remote = tmp_path / "remote.git"
    subprocess.run(["git", "init", "-q", "--bare", str(remote)], check=True)
    _git(proj, "init", "-q", "-b", "main")
    _git(proj, "add", "-A")
    _git(proj, "commit", "-q", "-m", "init")
    _git(proj, "remote", "add", "origin", str(remote))

    assert REGISTRY["git_branch"].confirmation_reason({"action": "create", "name": "feat"}) is None
    assert isinstance(REGISTRY["git_branch"].confirmation_reason({"action": "delete", "name": "feat"}), HardConfirm)
    assert REGISTRY["git_branch"].run({"action": "create", "name": "feat", "project": str(proj)}).ok
    assert devmode.current_branch(proj) == "feat"

    ask = REGISTRY["git_push"].confirmation_reason({"project": str(proj)})
    assert isinstance(ask, HardConfirm) and "feat" in ask
    pushed = REGISTRY["git_push"].run({"project": str(proj)})
    assert pushed.ok and "tracks origin/feat" in pushed.text, pushed.text
    again = REGISTRY["git_push"].run({"project": str(proj)})
    assert "nothing new" in again.text

    refused = REGISTRY["git_push"].run({"project": str(proj), "branch": "main", "force": True})
    assert not refused.ok and "won't force-push main" in refused.text

    assert REGISTRY["git_branch"].run({"action": "switch", "name": "main", "project": str(proj)}).ok
    pull = REGISTRY["git_pull"].run({"project": str(proj)})
    assert not pull.ok  # main has no upstream: explained in plain words, nothing changed
