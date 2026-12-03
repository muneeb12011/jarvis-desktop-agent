"""Signed hot patches (hotpatch.py): only signed, matching, hash-checked patches apply; bad ones roll back."""

from __future__ import annotations

import base64
import hashlib
import io
import json
import zipfile

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from app import config, hotpatch

V = "4.0.0-beta.1"


@pytest.fixture()
def env(tmp_path, monkeypatch):
    key = Ed25519PrivateKey.generate()
    pub = key.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    (tmp_path / "pub.txt").write_text(base64.b64encode(pub).decode())
    monkeypatch.setattr(hotpatch, "PUBKEY_FILE", tmp_path / "pub.txt")
    monkeypatch.setattr(config, "DATA_DIR", tmp_path / "data")
    monkeypatch.setenv("ZUVO_PACKAGED", "1")
    monkeypatch.setenv("ZUVO_VERSION", V)
    monkeypatch.delenv("JARVIS_HOTPATCH", raising=False)
    root = tmp_path / "install"
    (root / "backend" / "app").mkdir(parents=True)
    (root / "backend" / "app" / "x.py").write_text("VALUE = 1\n")
    return key, root


def make(key, files: dict, n=1, version=V, tamper_zip=False):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        for p, data in files.items():
            z.writestr(p, data)
    zb = buf.getvalue()
    man = {"app_version": version, "patch": n, "notes": "test fix", "zip_sha256": hashlib.sha256(zb).hexdigest(),
           "files": [{"path": p, "sha256": hashlib.sha256(d.encode()).hexdigest()} for p, d in files.items()]}
    raw = json.dumps(man).encode()
    sig = base64.b64encode(key.sign(raw)).decode()
    if tamper_zip:
        zb = zb + b"x"
    return raw, sig, zb


def test_signed_patch_applies_on_boot_and_becomes_good(env):
    key, root = env
    assert hotpatch.enabled()
    hotpatch.stage(*make(key, {"backend/app/x.py": "VALUE = 2\n", "backend/app/new.py": "N = 1\n"}))
    assert (root / "backend/app/x.py").read_text() == "VALUE = 1\n"  # staging changes nothing
    assert hotpatch.boot(root) == "applied patch 1"
    assert (root / "backend/app/x.py").read_text() == "VALUE = 2\n" and (root / "backend/app/new.py").exists()
    assert hotpatch.status()["trial"]
    assert "patch 1" in hotpatch.mark_healthy()
    assert not hotpatch.status()["trial"] and hotpatch.status()["applied"] == 1
    with pytest.raises(ValueError, match="already applied"):
        hotpatch.stage(*make(key, {"backend/app/x.py": "VALUE = 3\n"}, n=1))


def test_patch_that_never_gets_healthy_is_rolled_back_and_not_retried(env):
    key, root = env
    hotpatch.stage(*make(key, {"backend/app/x.py": "VALUE = 2\n", "backend/app/new.py": "N = 1\n"}))
    hotpatch.boot(root)
    for _ in range(3):
        assert hotpatch.boot(root) == "patch on trial"
    assert hotpatch.boot(root) == "rolled back patch 1"
    assert (root / "backend/app/x.py").read_text() == "VALUE = 1\n" and not (root / "backend/app/new.py").exists()
    assert "didn't work" in hotpatch.mark_healthy()
    with pytest.raises(ValueError, match="failed here before"):
        hotpatch.stage(*make(key, {"backend/app/x.py": "VALUE = 2\n"}, n=1))
    hotpatch.stage(*make(key, {"backend/app/x.py": "VALUE = 9\n"}, n=2))  # a newer fix still comes through


@pytest.mark.parametrize("case", ["other_key", "edited_manifest", "wrong_version", "bad_path", "requirements", "zip"])
def test_refuses_anything_not_exactly_signed_and_allowed(env, case):
    key, root = env
    files = {"backend/app/x.py": "VALUE = 2\n"}
    if case == "bad_path":
        files = {"backend/../evil.py": "x"}
    if case == "requirements":
        files = {"backend/app/requirements.txt": "evil"}
    raw, sig, zb = make(Ed25519PrivateKey.generate() if case == "other_key" else key, files,
                        version="9.9.9" if case == "wrong_version" else V, tamper_zip=case == "zip")
    if case == "edited_manifest":
        raw = raw.replace(b"test fix", b"evil fix")
    with pytest.raises(ValueError):
        hotpatch.stage(raw, sig, zb)
    assert hotpatch.boot(root) == "nothing to do"
    assert (root / "backend/app/x.py").read_text() == "VALUE = 1\n"


def test_off_for_source_copies_and_without_a_key(env, monkeypatch):
    key, root = env
    monkeypatch.delenv("ZUVO_PACKAGED")
    assert not hotpatch.enabled() and hotpatch.boot(root) == "off"
    monkeypatch.setenv("ZUVO_PACKAGED", "1")
    hotpatch.PUBKEY_FILE.write_text("")
    assert not hotpatch.enabled()


def test_full_update_ends_the_trial(env, monkeypatch):
    key, root = env
    hotpatch.stage(*make(key, {"backend/app/x.py": "VALUE = 2\n"}))
    hotpatch.boot(root)
    monkeypatch.setenv("ZUVO_VERSION", "4.0.0-beta.2")
    assert hotpatch.boot(root) == "nothing to do" and not hotpatch.status()["trial"]


def test_make_patch_script_output_verifies(env, tmp_path, monkeypatch):
    import importlib.util
    import sys
    from pathlib import Path

    key, root = env
    spec = importlib.util.spec_from_file_location("make_patch", Path(__file__).resolve().parents[2] / "tools" / "make_patch.py")
    mp = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mp)
    (root / "frontend").mkdir()
    (root / "frontend" / "package.json").write_text(json.dumps({"version": V}))
    monkeypatch.setattr(mp, "ROOT", root)
    monkeypatch.setattr(mp, "KEY", tmp_path / "k.pem")
    monkeypatch.setattr(mp, "PUB", hotpatch.PUBKEY_FILE)
    monkeypatch.setattr(mp, "OUT", root / "release-patch")
    (root / "backend/app/x.py").write_text("VALUE = 5\n")
    monkeypatch.setattr(sys, "argv", ["make_patch", "--notes", "five", "backend/app/x.py"])
    monkeypatch.setattr(mp, "released", lambda v: False)
    import pytest

    with pytest.raises(SystemExit, match="isn't released yet"):
        mp.main()  # no installer out yet: nothing to patch, nothing made
    assert not (root / "release-patch").exists()
    monkeypatch.setattr(mp, "released", lambda v: True)
    mp.main()
    out = root / "release-patch"
    hotpatch.stage((out / "patch.json").read_bytes(), (out / "patch.json.sig").read_text(), (out / "patch.zip").read_bytes())
    assert hotpatch.state()["staged"]["notes"] == "five"


def test_settings_switch_turns_patches_off_but_check_now_still_works(env, monkeypatch):
    from app import settings

    key, root = env
    assert settings.current()["hotpatch"] is True and "no patches yet" in settings.current()["hotpatch_info"]
    settings.update({"hotpatch": False})
    assert not hotpatch.enabled() and hotpatch.available() and hotpatch.boot(root) == "off"
    settings.update({"hotpatch": True})
    assert hotpatch.enabled()
    monkeypatch.delenv("ZUVO_PACKAGED")
    assert "Not available" in hotpatch.summary()


# ------------------------------------------------------------------ HUD files (from 4.0.0-beta.2)


def test_hud_page_files_can_be_patched_but_not_the_main_process(env):
    key, root = env
    (root / "app" / "dist").mkdir(parents=True)
    (root / "app" / "dist" / "renderer.js").write_text("old")
    hotpatch.stage(*make(key, {"app/dist/renderer.js": "new", "app/dist/style.css": "b{}", "backend/app/x.py": "VALUE = 3\n"}))
    assert hotpatch.boot(root) == "applied patch 1"
    assert (root / "app/dist/renderer.js").read_text() == "new" and (root / "app/dist/style.css").exists()
    for bad in ("app/dist/main.js", "app/dist/preload.js", "app/dist/runtime.js", "app/dist/setup-page.js", "app/main.js",
                "app/dist/../x.js", "app/package.json"):
        man = json.loads(make(key, {bad: "x"}, n=2)[0])
        assert any("not allowed" in p for p in hotpatch.problems(man)), bad


def test_patched_hud_that_never_connects_is_rolled_back(env, monkeypatch):
    import asyncio

    key, root = env
    (root / "app" / "dist").mkdir(parents=True)
    (root / "app" / "dist" / "renderer.js").write_text("old")
    monkeypatch.setattr(hotpatch, "ROOT", root)
    monkeypatch.setattr(hotpatch, "HEALTHY_AFTER", 0)
    monkeypatch.setattr(hotpatch, "HUD_WAIT", 0)
    monkeypatch.setattr(hotpatch, "check_now", lambda: "")
    hotpatch.stage(*make(key, {"app/dist/renderer.js": "broken"}))
    hotpatch.boot(root)
    assert hotpatch.trial_touches_hud()
    notes = []

    async def notify(m):
        notes.append(m)
        raise asyncio.CancelledError  # stop the loop after the first notice

    with pytest.raises(asyncio.CancelledError):
        asyncio.run(hotpatch.loop(notify, lambda: False))
    assert (root / "app/dist/renderer.js").read_text() == "old"
    assert "didn't work" in notes[0]["text"] and 1 in hotpatch.status()["bad"]


def test_patched_hud_that_connects_is_kept(env, monkeypatch):
    import asyncio

    key, root = env
    (root / "app" / "dist").mkdir(parents=True)
    (root / "app" / "dist" / "renderer.js").write_text("old")
    monkeypatch.setattr(hotpatch, "ROOT", root)
    monkeypatch.setattr(hotpatch, "HEALTHY_AFTER", 0)
    hotpatch.stage(*make(key, {"app/dist/renderer.js": "new"}))
    hotpatch.boot(root)
    notes = []

    async def notify(m):
        notes.append(m)
        raise asyncio.CancelledError

    with pytest.raises(asyncio.CancelledError):
        asyncio.run(hotpatch.loop(notify, lambda: True))
    assert (root / "app/dist/renderer.js").read_text() == "new" and "patch 1" in notes[0]["text"]
