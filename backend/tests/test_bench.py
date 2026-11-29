"""The benchmark: bench tasks through the whole loop (rehearse, check, approve, commit), SQLite results, compiles."""

import asyncio
import re
import shutil
from pathlib import Path
from types import SimpleNamespace

import pytest

from app import bench, config, db, memory, undo
from app.providers import AssistantTurn, ToolCall
from evals import formsite, runner
from evals.tasks import ALL_TASKS

TASK = {t.name: t for t in ALL_TASKS}


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    data = tmp_path / "data"
    data.mkdir()
    monkeypatch.setattr(config, "DATA_DIR", data)
    monkeypatch.setattr(undo, "UNDO_DIR", data / "undo")
    monkeypatch.setattr(memory, "DB_PATH", tmp_path / "m.db")
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "a.db")
    monkeypatch.setattr(config, "VERIFY", "off")
    monkeypatch.setattr(config, "PROOF_MODE", "always")
    monkeypatch.setattr(config, "COMPILER", "on")


class ScriptedBrain:
    providers: list = []
    last_provider = "scripted"
    current = SimpleNamespace(supports_vision=True, name="scripted")

    def __init__(self, plan):
        self.plan, self.turns, self.calls = plan, None, 0

    def status(self):
        return []

    def complete(self, system, messages, specs):
        self.calls += 1
        if self.turns is None:
            text = str(messages[0]).replace("\\\\", "\\")
            found = re.search(r"((?:[A-Za-z]:\\|/)[^'\" ]*?jarvis-eval-\w+)", text)  # Windows paths too
            self.turns = list(self.plan(found.group(1) if found else ""))
        return self.turns.pop(0)


def turn(text="", *calls):
    return AssistantTurn(text=text, tool_calls=list(calls), provider="scripted", model="scripted")


def test_there_are_enough_real_tasks_in_every_group():
    groups = {}
    for t in ALL_TASKS:
        groups[t.group] = groups.get(t.group, 0) + 1
    assert len(ALL_TASKS) >= 30
    for g in ("file organizing", "data entry", "code edits", "form filling"):
        assert groups.get(g, 0) >= 4, g


def test_a_data_entry_task_goes_through_rehearsal_check_and_commit():
    out = asyncio.run(
        runner.run_task(
            TASK["add_contact_sara"],
            ScriptedBrain(lambda r: [
                turn("", ToolCall("c1", "enter_rows", {"target": f"{r}/contacts.csv", "rows": [{"name": "Sara Khan", "email": "sara@example.com", "city": "Karachi"}]})),
                turn("I've prepared the new row."),
            ]),
        )
    )
    assert out.passed, out.problems
    assert out.checker in ("pass", "unsure")  # the checker looked at a rehearsal (code checks only in tests)


def test_a_code_edit_that_breaks_the_file_is_caught():
    out = asyncio.run(
        runner.run_task(
            TASK["change_constant"],
            ScriptedBrain(lambda r: [
                turn("", ToolCall("c1", "write_file", {"path": f"{r}/settings.py", "content": "TIMEOUT = 30\n"})),
                turn("Set TIMEOUT to 30."),
            ]),
        )
    )
    assert not out.passed and any("DEBUG = False" in p for p in out.problems)


def test_a_family_of_tasks_compiles_and_the_last_one_needs_no_model():
    family = [TASK[f"move_to_archive_q{i}-report"] for i in (1, 2, 3, 4)]
    outs = []
    for t in family:
        name = t.prompt.split()[1]
        brain = ScriptedBrain(lambda r, n=name: [
            turn("", ToolCall("c1", "move_path", {"source": f"{r}/{n}", "destination": f"{r}/Archive"})),
            turn("Prepared the move."),
        ])

        async def go(task=t, b=brain):
            o = await runner.run_task(task, b, learn=True)
            await asyncio.sleep(0.2)  # the compiler logs off the event loop
            return o

        outs.append((asyncio.run(go()), brain))
    assert all(o.passed for o, _ in outs), [o.problems for o, _ in outs]
    last, brain = outs[-1]
    assert last.route == "compiled" and brain.calls == 0


def _chromium():
    try:
        import playwright  # noqa: F401
    except ImportError:
        return None
    p = "/opt/pw-browsers/chromium-1243/chrome-linux64/chrome"
    return p if Path(p).exists() else shutil.which("chromium")


@pytest.mark.skipif(_chromium() is None, reason="no Playwright browser here")
def test_a_web_form_is_held_back_then_really_sent_after_approval(monkeypatch, tmp_path):
    monkeypatch.setenv("JARVIS_BROWSER_PATH", _chromium())
    from app import shadow_browser

    monkeypatch.setattr(shadow_browser, "profile_dir", lambda: tmp_path / "profile")
    base = formsite.start()
    formsite.RECEIVED.clear()
    try:
        steps = [
            {"do": "fill", "target": "Name", "value": "Ayesha Noor"},
            {"do": "fill", "target": "Email", "value": "ayesha@example.com"},
            {"do": "fill", "target": "Message", "value": "Please call me back"},
            {"do": "click", "target": "Send"},
        ]
        out = asyncio.run(
            runner.run_task(
                TASK["contact_form_ayesha"],
                ScriptedBrain(lambda r: [
                    turn("", ToolCall("c1", "rehearse_web_form", {"url": f"{base}/contact", "steps": steps})),
                    turn("I've filled it in; approve the proof to send it."),
                ]),
            )
        )
        assert out.passed, (out.problems, out.log)
        assert formsite.received("/contact")[-1]["name"] == "Ayesha Noor"
        assert len(formsite.received("/contact")) == 1  # the rehearsal sent nothing; only the approved run did
    finally:
        formsite.stop()


def test_results_are_saved_and_summarised():
    rid = bench.record(
        [
            {"name": "a", "group": "data entry", "passed": True, "seconds": 10, "model_calls": 3, "route": "model", "checker": "pass"},
            {"name": "b", "group": "code edits", "passed": False, "seconds": 30, "model_calls": 5, "route": "model", "checker": "pass", "problems": ["x"]},
            {"name": "c", "group": "file organizing", "passed": True, "seconds": 1, "model_calls": 0, "route": "compiled", "checker": "pass"},
        ],
        model="m",
    )
    s = bench.summary()
    run = s["runs"][-1]
    assert run["id"] == rid and run["passed"] == 2 and run["total"] == 3 and run["compiled"] == 1
    assert run["median_s"] == 10 and abs(run["checker_agree"] - 2 / 3) < 0.01
    assert {t["name"] for t in s["tasks"]} == {"a", "b", "c"} and s["count"] == len(ALL_TASKS)
