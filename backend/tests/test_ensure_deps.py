"""scripts/ensure_deps.py: finds what the venv is missing, follows -r includes, respects platform markers."""

import importlib.util
from pathlib import Path

_spec = importlib.util.spec_from_file_location("ensure_deps", Path(__file__).resolve().parents[1] / "scripts" / "ensure_deps.py")
ensure_deps = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(ensure_deps)


def test_reads_includes_and_skips_comments(tmp_path):
    (tmp_path / "base.txt").write_text("requests>=1  # http\n# a comment\n--index-url x\n", encoding="utf-8")
    (tmp_path / "req.txt").write_text("-r base.txt\npytest\n", encoding="utf-8")
    assert ensure_deps.read_requirements(tmp_path / "req.txt") == ["requests>=1", "pytest"]


def test_missing_and_too_old_are_reported_platform_markers_respected():
    bad = dict(ensure_deps.missing([
        "pytest",  # installed
        "surely-not-a-real-package-xyz",
        "pytest>=999",
        'another-fake-package; sys_platform == "nonexistent-os"',
    ]))
    assert "surely-not-a-real-package-xyz" in bad and bad["surely-not-a-real-package-xyz"] == "not installed"
    assert "pytest>=999" in bad and bad["pytest>=999"].startswith("have ")
    assert "pytest" not in bad
    assert not any("another-fake" in k for k in bad)


def test_fingerprint_follows_the_file(tmp_path, monkeypatch):
    (tmp_path / "requirements.txt").write_text("a\n", encoding="utf-8")
    monkeypatch.setattr(ensure_deps, "BACKEND", tmp_path)
    one = ensure_deps.fingerprint()
    (tmp_path / "requirements.txt").write_text("a\nb\n", encoding="utf-8")
    assert ensure_deps.fingerprint() != one
