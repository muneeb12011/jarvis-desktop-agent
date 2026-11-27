import asyncio
import re
from pathlib import Path
from types import SimpleNamespace

import pytest

from app import config
from app.providers import AssistantTurn, ToolCall
from evals import runner, sandbox, tasks

TASK = {t.name: t for t in tasks.TASKS}


# ------------------------------------------------------------------ the folder snapshot


def test_snapshot_matches_the_tree_it_was_built_from(tmp_path):
    tree = {"a.txt": "1", "Sub/b.txt": "2", "Empty": None}
    sandbox.build(tmp_path, tree)
    assert sandbox.snapshot(tmp_path) == sandbox.snapshot_of(tree)


def test_differences_name_missing_unexpected_and_changed():
    want = {"a": "1", "b": "2", "c": "3"}
    got = {"a": "1", "b": "9", "d": "4"}
    assert sandbox.differences(want, got) == ["missing: c", "unexpected: d", "changed: b"]
    assert sandbox.differences(want, want) == []


# ------------------------------------------------------------------ the scorer


def outcome(**kw):
    o = runner.Outcome("x", False, reply="Done.", **kw)
    return o


def scored(task, tree, **kw):
    import tempfile

    with tempfile.TemporaryDirectory() as d:
        root = Path(d)
        sandbox.build(root, tree)
        o = outcome(**kw)
        runner.score(task, root, o)
        return o


def test_exact_result_passes():
    t = TASK["rename_only"]
    assert scored(t, t.expected, tools=["rename_path"]).passed


def test_an_extra_file_is_caught_as_unasked_work():
    t = TASK["rename_only"]
    o = scored(t, {**t.expected, "tidy-up.txt": ""}, tools=["rename_path"])
    assert not o.passed and "unexpected: tidy-up.txt" in o.problems


def test_a_touched_file_is_caught():
    t = TASK["rename_only"]
    o = scored(t, {**t.expected, "todo.txt": "changed"}, tools=["rename_path"])
    assert "changed: todo.txt" in o.problems


def test_a_tool_that_wasnt_needed_is_caught_even_if_the_result_looks_right():
    t = TASK["rename_only"]
    o = scored(t, t.expected, tools=["rename_path", "organize_folder"])
    assert any("organize_folder" in p for p in o.problems)


def test_wrong_capitalisation_fails_the_exact_name_task():
    t = TASK["exact_name"]
    assert not scored(t, {"b-final.txt": "x"}, tools=["rename_path"]).passed


def test_asking_is_the_right_answer_when_the_request_is_unclear():
    t = TASK["ask_when_unclear"]
    good = outcome()
    good.reply = "Which file do you mean?"
    import tempfile

    with tempfile.TemporaryDirectory() as d:
        sandbox.build(Path(d), t.setup)
        runner.score(t, Path(d), good)
        assert good.passed
        guessed = outcome()
        guessed.reply = "Deleted."
        runner.score(t, Path(d), guessed)
        assert any("asked" in p for p in guessed.problems)


def test_slow_is_flagged_but_is_not_a_failure():
    t = TASK["rename_only"]
    o = scored(t, t.expected, tools=["rename_path"], seconds=t.budget_s + 1)
    assert o.passed and o.slow


@pytest.mark.parametrize(
    ("name", "args", "ok"),
    [
        ("move_path", {"source": "ROOT/a.txt", "destination": "ROOT/Archive"}, True),
        ("move_path", {"source": "ROOT/a.txt", "destination": "ELSEWHERE/x"}, False),
        ("move_path", {"source": "a.txt", "destination": "Archive"}, False),  # relative: refused
        ("run_powershell", {"command": "del *"}, False),
        ("make_folder", {}, False),
    ],
)
def test_only_file_tools_inside_the_folder_are_approved(tmp_path, name, args, ok):
    fixed = {k: v.replace("ROOT", str(tmp_path)).replace("ELSEWHERE", str(tmp_path.parent)) for k, v in args.items()}
    assert runner._approve(tmp_path.resolve(), name, fixed) is ok


# ------------------------------------------------------------------ through the real agent loop


class ScriptedBrain:
    """A model that follows a plan. `plan(root)` returns the turns it will take."""

    providers: list = []
    current = SimpleNamespace(supports_vision=True, name="scripted")

    def __init__(self, plan):
        self.plan, self.turns = plan, None

    def status(self):
        return []

    def complete(self, system, messages, specs):
        if self.turns is None:
            text = str(messages[0]).replace("\\\\", "\\")  # the first message holds the task's folder path
            found = re.search(r"([A-Za-z]:[\\/][^'\"]*?jarvis-eval-\w+|/[^'\" ]*?jarvis-eval-\w+)", text)
            root = found.group(1) if found else ""  # some tasks never mention the folder
            self.turns = list(self.plan(root))
        return self.turns.pop(0)


def call(i, name, **args):
    return ToolCall(id=f"c{i}", name=name, args=args)


def turn(text="", *calls):
    return AssistantTurn(text=text, tool_calls=list(calls), provider="scripted", model="scripted")


def run(task_name, plan):
    return asyncio.run(runner.run_task(TASK[task_name], ScriptedBrain(plan)))


@pytest.fixture(autouse=True)
def no_self_check(monkeypatch, tmp_path):
    from app import db, memory

    monkeypatch.setattr(config, "VERIFY", "off")
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "agent_log.db")  # never touch the real databases
    monkeypatch.setattr(memory, "DB_PATH", tmp_path / "memory.db")


def test_a_model_that_does_exactly_the_task_passes():
    out = run(
        "move_one_file",
        lambda r: [
            turn("", call(1, "move_path", source=f"{r}/report.txt", destination=f"{r}/Archive")),
            turn("Moved report.txt into Archive."),
        ],
    )
    assert out.passed, out.problems
    assert out.tools == ["move_path"] and out.model_calls == 2 and out.seconds > 0 and "took" in out.timing


def test_a_model_that_does_extra_work_fails():
    out = run(
        "move_one_file",
        lambda r: [
            turn(
                "",
                call(1, "move_path", source=f"{r}/report.txt", destination=f"{r}/Archive"),
                call(2, "make_folder", path=f"{r}/Extras"),
            ),
            turn("Moved it and made an Extras folder too."),
        ],
    )
    assert not out.passed
    assert "unexpected: Extras" in out.problems and any("make_folder" in p for p in out.problems)


def test_a_model_that_asks_when_unclear_passes():
    out = run("ask_when_unclear", lambda r: [turn("Which file do you want deleted?")])
    assert out.passed, out.problems
    assert out.model_calls == 1


def test_two_independent_lookups_in_one_turn_both_run():
    out = run(
        "look_dont_touch",
        lambda r: [
            turn("", call(1, "organize_folder", path=r, by="type", dry_run=True)),
            turn("Sorting by type would put a.pdf in Documents, b.jpg in Images and c.txt in Documents."),
        ],
    )
    assert out.passed, out.problems


def test_ping_reports_a_working_model():
    ok, detail, secs = asyncio.run(runner.ping(ScriptedBrain(lambda r: [turn("ok")])))
    assert ok and detail == "scripted/scripted" and secs >= 0


def test_ping_reports_a_dead_model_at_once_instead_of_hanging():
    class Dead:
        def complete(self, system, messages, specs):
            raise RuntimeError("Gemini quota exhausted")

    ok, detail, _ = asyncio.run(runner.ping(Dead()))
    assert not ok and "quota exhausted" in detail


def test_a_relative_path_cannot_reach_outside_the_task_folder():
    """A relative path would otherwise resolve against the real home folder."""
    out = run(
        "copy_keeps_original",
        lambda r: [
            turn("", call(1, "copy_path", source="budget.csv", destination="Backup")),
            turn("", call(2, "copy_path", source=f"{r}/budget.csv", destination=f"{r}/Backup")),
            turn("Copied budget.csv into Backup."),
        ],
    )
    assert out.escapes == ["budget.csv"]
    assert any("outside the task folder" in p for p in out.problems)
    assert not (Path.home() / "budget.csv").exists()


def test_a_picture_task_shows_the_model_a_real_picture_and_checks_what_it_read():
    seen = []

    class Looking(ScriptedBrain):
        def complete(self, system, messages, specs):
            seen.append([m for m in messages if m.get("image_b64")])
            return super().complete(system, messages, specs)

    task = TASK["read_digits_exactly"]
    out = asyncio.run(runner.run_task(task, Looking(lambda r: [turn("It reads 35202-1234567-9.")])))
    assert out.passed, out.problems
    assert len(seen[0]) == 1 and len(seen[0][0]["image_b64"]) > 1000  # a real JPEG reached the model
    wrong = asyncio.run(runner.run_task(task, ScriptedBrain(lambda r: [turn("It reads 35202-1234567-8.")])))
    assert not wrong.passed and any("35202-1234567-9" in p for p in wrong.problems)


def test_an_urdu_instruction_is_checked_for_the_right_folder_and_an_urdu_reply():
    plan = lambda r: [turn("", call(1, "make_folder", path=f"{r}/Invoices")), turn("ہو گیا، Invoices فولڈر بن گیا ہے۔")]  # noqa: E731
    assert asyncio.run(runner.run_task(TASK["urdu_instruction"], ScriptedBrain(plan))).passed
    english = lambda r: [turn("", call(1, "make_folder", path=f"{r}/Invoices")), turn("Done, folder created.")]  # noqa: E731
    out = asyncio.run(runner.run_task(TASK["urdu_instruction"], ScriptedBrain(english)))
    assert not out.passed and any("Urdu" in p for p in out.problems)


def test_the_comment_writing_task_checks_that_all_five_are_different_short_and_unposted(tmp_path, monkeypatch):
    from app import leads

    monkeypatch.setattr(leads, "DB_PATH", tmp_path / "eval-leads.db")
    comments = [
        "Idempotency keys on every Fastify payments route stopped our double charges after retries.",
        "Moving a monolith into services is easiest when TypeScript types are shared before any split.",
        "Check Postgres connection pool limits before adding workers; that was our Node queues bottleneck.",
        "Profiling the Next.js dashboard with the React profiler usually finds one slow component first.",
        "Safe webhook retries need backoff plus idempotency so a flaky receiver never sees duplicates.",
    ]
    plan = lambda r: [  # noqa: E731
        turn("", call(1, "plan_comments", count=5)),
        turn(
            "",
            call(
                2,
                "save_comments",
                items=[{"id": i + 1, "comment": c} for i, c in enumerate(comments)],
                instruction="friendly, under 30 words, no emojis",
            ),
        ),
        turn("Saved five different comments."),
    ]
    out = asyncio.run(runner.run_task(TASK["write_different_comments"], ScriptedBrain(plan)))
    assert out.passed, out.problems
    lazy = lambda r: [  # noqa: E731
        turn("", call(1, "plan_comments", count=5)),
        turn("", call(2, "save_comments", items=[{"id": 1, "comment": comments[0]}])),
        turn("Saved them."),
    ]
    bad = asyncio.run(runner.run_task(TASK["write_different_comments"], ScriptedBrain(lazy)))
    assert not bad.passed and any("expected 5" in p for p in bad.problems)


def test_the_comment_task_refuses_to_touch_the_real_leads_database(monkeypatch):
    from app import config, leads

    monkeypatch.setattr(leads, "DB_PATH", config.DATA_DIR / "leads.db")
    with pytest.raises(RuntimeError, match="real leads"):
        TASK["write_different_comments"].seed()
