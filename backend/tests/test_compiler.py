"""The compiler: repeated requests become scripts that run with no model call, after a sandboxed trial."""

import asyncio
import os

import pytest

from app import agent as agent_mod
from app import compiler, config, db, memory, proofs, undo
from app.providers import AssistantTurn, ToolCall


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
    monkeypatch.setattr(config, "PROOF_MODE", "auto")
    monkeypatch.setattr(config, "COMPILE_AFTER", 3)
    monkeypatch.setattr(config, "COMPILER", "on")


def _run(goal, src, dest):
    return {"goal": goal, "steps": [{"kind": "tool", "tool": "move_path", "args": {"source": src, "destination": dest}}], "seconds": 40}


def test_build_turns_changing_values_into_slots_from_the_request():
    runs = [
        _run("move report1.pdf from downloads to the Archive folder", "downloads/report1.pdf", "D:/Archive/"),
        _run("move invoice-7.pdf from downloads to the Archive folder", "downloads/invoice-7.pdf", "D:/Archive/"),
        _run("Move notes.txt from downloads to the archive folder", "downloads/notes.txt", "D:/Archive/"),
    ]
    script = compiler.build(runs)
    assert script is not None
    # Words from the request become slots ("downloads" too), constants stay as they were.
    assert script["steps"][0]["args"] == {"source": "{p1}/{p2}", "destination": "D:/Archive/"}
    compiler.save(script, compiler.signature(runs[0]["steps"]))
    plan = compiler.route("move Budget 2027.xlsx from downloads to the Archive folder.")
    assert plan and plan["steps"][0]["args"]["source"] == "downloads/Budget 2027.xlsx"
    assert compiler.route("delete everything in downloads") is None


def test_values_the_request_doesnt_explain_are_never_guessed():
    runs = [
        _run("tidy my downloads", "downloads/a.pdf", "D:/A/"),
        _run("tidy my downloads", "downloads/b.pdf", "D:/B/"),
        _run("tidy my downloads", "downloads/c.pdf", "D:/C/"),
    ]
    assert compiler.build(runs) is None


def test_screen_steps_are_left_to_show_me_once():
    assert compiler.signature([{"kind": "click", "name": "OK"}]) is None
    assert compiler.signature([{"kind": "tool", "tool": "run_powershell", "args": {"command": "x"}}]) is None


def test_observe_compiles_after_three_similar_runs():
    for name in ("a.pdf", "b.pdf"):
        r = _run(f"move {name} from downloads to the Archive folder", f"downloads/{name}", "D:/Archive/")
        assert compiler.observe(r["goal"], r["steps"], 30, 4, True) is None
    r = _run("move c.pdf from downloads to the Archive folder", "downloads/c.pdf", "D:/Archive/")
    made = compiler.observe(r["goal"], r["steps"], 30, 4, True)
    assert made and made["status"] == "trial"
    assert compiler.public_list()[0]["id"] == made["id"]


def test_a_trial_that_fails_the_check_is_turned_off_and_one_that_passes_is_trusted():
    for i, verdict in ((1, "pass"), (2, "fail")):
        runs = [_run(f"copy {n} to backup{i}", f"{n}", f"E:/backup{i}/") for n in ("x.txt", "y.txt", "z.txt")]
        runs = [{**r, "steps": [{"kind": "tool", "tool": "copy_path", "args": r["steps"][0]["args"]}]} for r in runs]
        s = compiler.save(compiler.build(runs), f"sig{i}")
        compiler.record_result(s["id"], verdict == "pass", 1.2, "", verdict)
    assert sorted(c["status"] for c in compiler.public_list()) == ["active", "off"]


class ScriptedBrain:
    def __init__(self, turns):
        self.turns = list(turns)
        self.calls = 0
        self.last_provider = "fake"
        self.current = type("P", (), {"supports_vision": True})()

    def complete(self, system, messages, tools):
        self.calls += 1
        return self.turns.pop(0)

    def status(self):
        return []


def test_agent_routes_a_repeated_request_to_the_compiled_script_and_proves_it(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "PROOF_MODE", "off")  # the first three run live, as usual
    home = tmp_path / "home"
    (home / "downloads").mkdir(parents=True)
    for n in ("a.pdf", "b.pdf", "c.pdf", "d.pdf"):
        (home / "downloads" / n).write_text(n)
    dest = str(home / "Archive") + os.sep

    def events_sink(evs):
        async def emit(e):
            evs.append(e)

        return emit

    async def ask(text, turns, evs):
        a = agent_mod.Agent(events_sink(evs), brain=ScriptedBrain(turns), persist=False, allow_gui=False)
        a.learn = True
        await a._run(text, False)
        await asyncio.sleep(0.2)  # the compiler logs off the event loop
        return a

    for n in ("a.pdf", "b.pdf", "c.pdf"):
        turns = [
            AssistantTurn("", [ToolCall("c1", "move_path", {"source": str(home / "downloads" / n), "destination": dest})], provider="fake"),
            AssistantTurn("Moved.", provider="fake"),
        ]
        asyncio.run(ask(f"move {n} to the archive", turns, []))
    assert compiler.public_list() and compiler.public_list()[0]["status"] == "trial"

    evs: list = []
    a = asyncio.run(ask("move d.pdf to the archive", [], evs))  # no turns: a model call would fail the test
    assert a.brain.calls == 0
    assert any("compiled shortcut" in e.get("text", "") for e in evs if e["type"] == "notice")
    card = next(e["proof"] for e in evs if e["type"] == "proof")  # on trial: rehearsed and checked even with proof mode off
    assert (home / "downloads" / "d.pdf").exists()
    assert proofs.decide(card["id"], True)["status"] == "committed"
    assert (home / "Archive" / "d.pdf").exists()
    assert compiler.public_list()[0]["status"] in ("active", "off")
