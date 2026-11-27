"""Proof-of-work: rehearse on shadow copies, an independent checker in its own process, proof cards, commit."""

import asyncio
import json
import os
import shutil
from pathlib import Path

import pytest

from app import agent as agent_mod
from app import config, db, memory, proof_judge, proofs, proofwork, sandbox, settings, undo
from app.providers import AssistantTurn, ToolCall
from app.tools import REGISTRY, load_all

load_all()


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    monkeypatch.setenv("JARVIS_REHEARSAL_DIR", str(tmp_path / "rehearsals"))
    monkeypatch.setenv("JARVIS_JUDGE_MODEL", "none")
    data = tmp_path / "data"
    data.mkdir()
    monkeypatch.setattr(config, "DATA_DIR", data)
    monkeypatch.setattr(undo, "UNDO_DIR", data / "undo")
    monkeypatch.setattr(memory, "DB_PATH", tmp_path / "m.db")
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "a.db")
    monkeypatch.setattr(config, "CONFIRM_LEVEL", "normal")
    monkeypatch.setattr(config, "PROOF_MODE", "auto")
    monkeypatch.setattr(config, "PROOF_AUTOCOMMIT", False)


@pytest.fixture
def home(tmp_path):
    root = tmp_path / "home"
    (root / "inbox").mkdir(parents=True)
    (root / "inbox" / "a.pdf").write_text("PDF A")
    (root / "inbox" / "notes.txt").write_text("line one\nline two\n")
    (root / "keep.txt").write_text("keep")
    return root


def tree(root: Path) -> dict:
    return {p.relative_to(root).as_posix(): (p.read_text() if p.is_file() else None) for p in sorted(root.rglob("*"))}


def run(name, **args):
    return REGISTRY[name].run(args)


# ---------------------------------------------------------------------- sandbox


def test_rehearsal_touches_nothing_real_and_commit_applies_and_undo_reverses(home):
    before = tree(home)
    r = sandbox.Rehearsal.start("tidy inbox")
    with sandbox.bound(r, write=True):
        assert run("make_folder", path=str(home / "inbox" / "Docs")).ok
        assert run("move_path", source=str(home / "inbox" / "a.pdf"), destination=str(home / "inbox" / "Docs")).ok
        assert run("write_file", path=str(home / "inbox" / "notes.txt"), content="line one\nline 2\n").ok
        assert run("write_file", path=str(home / "summary.md"), content="# Summary").ok
    with sandbox.bound(r, write=False):
        listing = run("list_dir", path=str(home / "inbox")).text
    assert "Docs" in listing and "a.pdf" not in listing  # look-ups see the rehearsal's world
    assert tree(home) == before  # ...but the real disk is untouched

    ops = {(c["op"], Path(c["path"]).name) for c in r.changes()}
    assert ops == {("move", "a.pdf"), ("modify", "notes.txt"), ("create", "summary.md")}

    res = sandbox.commit(r)
    assert all(a["ok"] for a in res["after"])
    assert (home / "inbox" / "Docs" / "a.pdf").read_text() == "PDF A"
    assert (home / "inbox" / "notes.txt").read_text() == "line one\nline 2\n"
    assert (home / "summary.md").exists()

    undo.undo_entry(res["undo_id"])
    assert tree(home) == before


def test_commit_refuses_when_the_real_file_changed_after_the_rehearsal(home):
    r = sandbox.Rehearsal.start("edit")
    with sandbox.bound(r, write=True):
        run("write_file", path=str(home / "keep.txt"), content="new")
    (home / "keep.txt").write_text("someone else edited this")
    with pytest.raises(sandbox.CommitError, match="changed after the rehearsal"):
        sandbox.commit(r)
    assert (home / "keep.txt").read_text() == "someone else edited this"


def test_delete_goes_to_the_undo_trash_not_away(home, tmp_path):
    r = sandbox.Rehearsal.start("remove")
    with sandbox.bound(r, write=True):
        p = sandbox.redirect(home / "keep.txt")
        p.unlink()
    assert [c["op"] for c in r.changes()] == ["delete"]
    res = sandbox.commit(r)
    assert not (home / "keep.txt").exists()
    trashed = res["record"]["trashed"][0]["trash"]
    assert Path(trashed).read_text() == "keep"


def test_shadow_paths_in_tool_results_are_shown_as_real(home):
    r = sandbox.Rehearsal.start("x")
    with sandbox.bound(r, write=True):
        text = run("write_file", path=str(home / "n.txt"), content="hi").text
    assert str(r.fs) in text
    assert r.unshadow_text(text) == f"Wrote {home / 'n.txt'} (2 chars)."


def test_a_folder_too_big_to_mirror_is_not_trusted_if_moved(home, monkeypatch):
    monkeypatch.setattr(sandbox, "MAX_FILES_PER_DIR", 1)
    r = sandbox.Rehearsal.start("move big")
    with sandbox.bound(r, write=True):
        run("move_path", source=str(home / "inbox"), destination=str(home / "archive"))
    assert any(c["op"] == "unsafe" for c in r.changes())
    with pytest.raises(sandbox.CommitError):
        sandbox.commit(r)
    assert (home / "inbox" / "a.pdf").exists()


def test_only_whole_file_tools_are_rehearsable():
    assert sandbox.rehearsable(REGISTRY["move_path"], {})
    assert not sandbox.rehearsable(REGISTRY["organize_folder"], {"dry_run": True})
    assert sandbox.rehearsable(REGISTRY["organize_folder"], {"dry_run": False})
    assert not sandbox.rehearsable(REGISTRY["run_powershell"], {"command": "rm x"})


# ---------------------------------------------------------------------- the independent checker


def test_checker_runs_in_its_own_process_and_gathers_its_own_evidence(home):
    r = sandbox.Rehearsal.start("fix the second line of notes")
    with sandbox.bound(r, write=True):
        run("write_file", path=str(home / "inbox" / "notes.txt"), content="line one\nline 2\n")
    r.save()
    v = proof_judge.judge("fix the second line of notes", rehearsal_root=r.root)
    assert v["pid"] != os.getpid()
    change = v["evidence"]["changes"][0]
    assert change["op"] == "modify" and "-line two" in change["diff"] and "+line 2" in change["diff"]
    assert v["verdict"] in ("unsure", "pass")  # code checks only in tests (no model)
    assert v["evidence_sha"]


def test_checker_fails_when_nothing_would_change(home):
    r = sandbox.Rehearsal.start("x")
    r.save()
    v = proof_judge.evaluate({"goal": "make a report", "rehearsal": str(r.root)})
    assert v["verdict"] == "fail"


def test_checker_model_never_gets_a_pass_past_a_hard_fact(monkeypatch):
    monkeypatch.setenv("JARVIS_JUDGE_MODEL", "")

    class FakeBrain:
        def __init__(self, order=None):
            pass

        def complete(self, system, messages, tools):
            assert "ASSISTANT" not in messages[0]["text"]  # it never sees the agent's own claim
            return AssistantTurn('{"verdict": "pass", "reasons": ["looks fine"]}', provider="fake")

    import app.providers as providers

    monkeypatch.setattr(providers, "Brain", FakeBrain)
    ev = {"url": "https://x.test/form", "steps": [{"do": "fill", "target": "Name", "ok": False, "error": "not found"}], "blocked": []}
    v = proof_judge.evaluate({"goal": "send the form", "web": ev})
    assert v["verdict"] == "fail"


# ---------------------------------------------------------------------- proof cards


def _proof_for(home, goal="tidy"):
    r = sandbox.Rehearsal.start(goal)
    with sandbox.bound(r, write=True):
        run("move_path", source=str(home / "inbox" / "a.pdf"), destination=str(home / "keep.txt.d") + os.sep)
    r.save()
    v = proof_judge.judge(goal, rehearsal_root=r.root)
    return proofs.create(goal, v, rehearsal=r), r


def test_approve_applies_and_reject_discards(home):
    p, _ = _proof_for(home)
    pub = proofs.public(p)
    assert pub["status"] == "pending" and pub["counts"] == {"move": 1}
    assert proofs.pending()[0]["id"] == p["id"]
    done = proofs.decide(p["id"], True, by="phone")
    assert done["status"] == "committed", done.get("result")
    assert (home / "keep.txt.d" / "a.pdf").exists()
    assert proofwork.after_decision(done).startswith("[The user approved")

    p2, r2 = _proof_for(home, "again")
    assert proofs.decide(p2["id"], False)["status"] == "rejected"
    assert not r2.root.exists()


def test_sandbox_edited_after_the_check_is_not_applied(home):
    p, r = _proof_for(home)
    (r.shadow(home / "sneaky.txt")).parent.mkdir(parents=True, exist_ok=True)
    r.shadow(home / "sneaky.txt").write_text("added after the check")
    out = proofs.decide(p["id"], True)
    assert out["status"] == "failed" and "changed after it was checked" in out["result"]["error"]
    assert not (home / "sneaky.txt").exists() and (home / "inbox" / "a.pdf").exists()


def test_autocommit_only_for_new_files(home, monkeypatch):
    monkeypatch.setattr(config, "PROOF_AUTOCOMMIT", True)
    assert proofwork.autocommit_ok({"verdict": "pass", "kind": "files", "evidence": {"changes": [{"op": "create", "path": "x"}]}})
    assert not proofwork.autocommit_ok({"verdict": "pass", "kind": "files", "evidence": {"changes": [{"op": "delete", "path": "x"}]}})
    assert not proofwork.autocommit_ok({"verdict": "unsure", "kind": "files", "evidence": {"changes": [{"op": "create", "path": "x"}]}})


# ---------------------------------------------------------------------- agent loop


class ScriptedBrain:
    def __init__(self, turns):
        self.turns = list(turns)
        self.seen = []
        self.last_provider = "fake"
        self.current = type("P", (), {"supports_vision": True})()

    def complete(self, system, messages, tools):
        self.seen.append([dict(m) for m in messages])
        return self.turns.pop(0)

    def status(self):
        return []


def _agent(turns, events):
    async def emit(e):
        events.append(e)

    return agent_mod.Agent(emit, brain=ScriptedBrain(turns), persist=False, allow_gui=False)


def test_agent_rehearses_then_waits_for_the_proof_card(home):
    events = []
    turns = [
        AssistantTurn("", [ToolCall("c1", "move_path", {"source": str(home / "inbox" / "a.pdf"), "destination": str(home / "Done") + os.sep})], provider="fake"),
        AssistantTurn("I've prepared the move of a.pdf into Done.", provider="fake"),
    ]

    async def go():
        a = _agent(turns, events)
        await a._run("rehearse: move a.pdf from inbox to Done", False)
        return a

    a = asyncio.run(go())
    assert (home / "inbox" / "a.pdf").exists() and not (home / "Done").exists()
    cards = [e["proof"] for e in events if e["type"] == "proof"]
    assert len(cards) == 1 and cards[0]["counts"] == {"move": 1}
    assert not any(e["type"] == "confirm_request" for e in events)  # one proof card instead of a popup per step
    assert "nothing real has changed yet" in a.last_reply
    tool_msg = next(m for m in a.history if m["role"] == "tool")
    assert str(home / "Done") in tool_msg["content"] and "rehearsal" not in tool_msg["content"].split("(Rehearsed")[0]

    assert proofs.decide(cards[0]["id"], True)["status"] == "committed"
    assert (home / "Done" / "a.pdf").exists()


def test_a_failed_check_gives_the_agent_one_more_go_in_the_sandbox(home, monkeypatch):
    calls = []

    def fake_judge(goal, rehearsal_root=None, web=None, avoid=""):
        calls.append(goal)
        verdict = "fail" if len(calls) == 1 else "pass"
        ev = proof_judge.file_evidence(sandbox.Rehearsal.load(rehearsal_root).state())
        return {"verdict": verdict, "reasons": ["the file is in the wrong folder"] if verdict == "fail" else ["moved"], "risks": [], "checks": [], "evidence": ev}

    monkeypatch.setattr(proof_judge, "judge", fake_judge)
    events = []
    turns = [
        AssistantTurn("", [ToolCall("c1", "move_path", {"source": str(home / "inbox" / "a.pdf"), "destination": str(home / "Wrong") + os.sep})], provider="fake"),
        AssistantTurn("Moved.", provider="fake"),
        AssistantTurn("", [ToolCall("c2", "move_path", {"source": str(home / "Wrong" / "a.pdf"), "destination": str(home / "Done") + os.sep})], provider="fake"),
        AssistantTurn("Prepared: a.pdf goes to Done.", provider="fake"),
    ]

    async def go():
        a = _agent(turns, events)
        await a._run("rehearse moving a.pdf to Done", False)
        return a

    a = asyncio.run(go())
    assert len(calls) == 2
    assert any("Independent check of the sandbox result: FAIL" in m.get("text", "") for m in a.history if m["role"] == "user")
    card = next(e["proof"] for e in events if e["type"] == "proof")
    assert card["verdict"] == "pass"
    moves = [c for c in card["changes"] if c["op"] == "move"]
    assert [c["path"] for c in moves] == [str(home / "Done" / "a.pdf")]  # (the empty "Wrong" folder shows as a new folder)
    assert (home / "inbox" / "a.pdf").exists()


def test_proof_mode_off_acts_live_as_before(home, monkeypatch):
    monkeypatch.setattr(config, "PROOF_MODE", "off")
    events = []
    turns = [
        AssistantTurn("", [ToolCall("c1", "move_path", {"source": str(home / "inbox" / "a.pdf"), "destination": str(home / "Done") + os.sep})], provider="fake"),
        AssistantTurn("Moved.", provider="fake"),
    ]

    async def go():
        a = _agent(turns, events)
        await a._run("move a.pdf to Done", False)

    asyncio.run(go())
    assert (home / "Done" / "a.pdf").exists()
    assert not any(e["type"] == "proof" for e in events)


def test_proof_mode_setting(monkeypatch):
    monkeypatch.setattr(memory, "kv_set", lambda *a: None)
    monkeypatch.setattr(memory, "kv_get", lambda *a: "{}")
    assert settings.update({"proof_mode": "always"})["proof_mode"] == "always"
    assert settings.update({"proof_mode": "sometimes"})["proof_mode"] == "always"
    assert proofwork.wants_proof("do a dry run of tidying downloads")
    assert not proofwork.wants_proof("tidy downloads")


# ---------------------------------------------------------------------- shadow browser


def _browser() -> str | None:
    try:
        import playwright  # noqa: F401
    except ImportError:
        return None
    for p in ("/opt/pw-browsers/chromium-1243/chrome-linux64/chrome", shutil.which("chromium") or ""):
        if p and Path(p).exists():
            return p
    return None


@pytest.mark.skipif(_browser() is None, reason="no Playwright browser here")
def test_shadow_browser_holds_back_what_the_form_would_send(tmp_path, monkeypatch):
    monkeypatch.setenv("JARVIS_BROWSER_PATH", _browser())
    page = tmp_path / "form.html"
    page.write_text(
        '<form method="post" action="https://example.invalid/submit"><label for="n">Name</label><input id="n" name="name">'
        '<button type="submit">Send</button></form>'
    )
    out = REGISTRY["rehearse_web_form"].run(
        {"url": page.as_uri(), "steps": [{"do": "fill", "target": "Name", "value": "Ada"}, {"do": "click", "target": "Send"}]}
    )
    assert out.ok, out.text
    ev = out.ui["evidence"]
    assert ev["blocked"][0]["method"] == "POST" and "name=Ada" in ev["blocked"][0]["body"]
    assert ev["screenshot"]
    assert json.dumps(ev["plan"])  # what commit() replays after approval
