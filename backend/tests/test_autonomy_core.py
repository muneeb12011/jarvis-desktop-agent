"""Task state, stuck detection, procedural memory and the autonomy benchmark (AUTONOMY.md)."""

from __future__ import annotations

import json

import pytest

from app import procedures, taskstate


@pytest.fixture(autouse=True)
def _clean(tmp_path, monkeypatch):
    from app import config

    monkeypatch.setattr(config, "DATA_DIR", tmp_path)
    monkeypatch.delenv("JARVIS_TASKSTATE", raising=False)
    monkeypatch.delenv("JARVIS_PROCEDURES", raising=False)


def test_budget_grows_only_while_progressing():
    t = taskstate.TaskState("enter rows", base_limit=30)
    for s in range(1, 30):
        t.observe(s, "enter_row", {"row": s}, True)
    assert t.limit() == 55  # progressing at the cap: one more chunk
    t2 = taskstate.TaskState("x", base_limit=30)
    for s in range(1, 30):
        t2.observe(s, "enter_row", {"row": 1}, True)  # the same thing again is not progress
    assert t2.limit() == 30


def test_hard_cap(monkeypatch):
    monkeypatch.setenv("JARVIS_MAX_STEPS_HARD", "50")
    t = taskstate.TaskState("x", base_limit=30)
    for s in range(1, 200):
        t.observe(s, "enter_row", {"row": s}, True)
        t.limit()
    assert t.limit() == 50


def test_same_failure_three_times_is_stuck_then_replan_then_give_up():
    t = taskstate.TaskState("export", base_limit=30)
    for s in (1, 2, 3):
        t.observe(s, "export_pdf", {"p": s}, False, "Access denied: file is open", "access")
    why = t.stuck(3)
    assert "export_pdf failed 3 times" in why
    note = t.replan_note(why)
    assert note.startswith("[Replan") and "Access denied" in note and "DIFFERENT approach" in note
    assert not t.give_up()
    s, notes = 4, []
    while not t.give_up() and s < 80:
        t.observe(s, "other", {"s": s}, False, "nope", "other")
        why = t.stuck(s)
        if why:
            notes.append(t.replan_note(why))
        s += 1
    assert t.replans == taskstate.MAX_REPLANS == 3
    assert "change the WAY" in notes[-1] and "change the WAY" not in note
    msg = t.summary("I stopped because I was stuck.")
    assert "What kept failing" in msg and "continue" in msg


def test_no_stuck_while_progressing():
    t = taskstate.TaskState("x")
    for s in range(1, 20):
        t.observe(s, "enter_row", {"row": s}, True)
        assert t.stuck(s) == ""


def test_plan_tracking_and_prompt_block():
    t = taskstate.TaskState("report")
    t.observe(1, "update_plan", {"steps": ["Read sales", "Build workbook", "Email it"], "current": 0}, True)
    t.observe(2, "read_table", {"path": "a.xlsx"}, True)
    assert t.observe(3, "update_plan", {"steps": ["Read sales", "Build workbook", "Email it"], "current": 1}, True)
    assert [s.status for s in t.plan] == ["done", "active", "pending"]
    block = t.prompt_block(4)
    assert "✓ 1. Read sales" in block and "→ 2. Build workbook" in block and "read_table(path=a.xlsx)" in block
    assert t.prompt_block(1) == ""


def test_off_switch(monkeypatch):
    monkeypatch.setenv("JARVIS_TASKSTATE", "off")
    t = taskstate.TaskState("x", base_limit=30)
    for s in range(1, 40):
        t.observe(s, "a", {"s": s}, False, "x", "x")
    assert t.limit() == 30 and t.stuck(39) == "" and t.prompt_block(5) == ""


def test_procedure_recorded_found_and_private_args_hidden():
    acts = [("read_table", {"path": "C:/Users/me/sales.xlsx"}, False, "not_found"),
            ("list_dir", {"path": "C:/Sales"}, True, ""),
            ("read_table", {"path": "C:/Sales/week.xlsx"}, True, ""),
            ("type_text", {"text": "secret words"}, True, ""),
            ("excel_build", {"path": "C:/Sales/Report.xlsx", "rows": [[1, 2]]}, True, "")]
    p = procedures.record("Make the weekly sales report for Ali Traders", acts, True, 6)
    assert p and p["good"][0] == "list_dir(path=C:/Sales)"
    assert "secret words" not in json.dumps(p) and "type_text(text=…)" in p["good"]
    assert p["bad"] == ["read_table (not found)"]
    hit = procedures.find("Make the weekly sales report for Bilal Traders")
    assert hit and hit["id"] == p["id"]
    block = procedures.prompt_block(hit)
    assert "What worked, in order" in block and "avoid" in block
    assert procedures.find("Book a flight to Lahore") is None


def test_repeated_steps_collapse():
    acts = [("enter_row", {"row": i}, True, "") for i in range(1, 41)] + [("save", {"path": "x"}, True, "")]
    good, _ = procedures.route_of(acts)
    assert good == ["enter_row(row=…) ×40", "save(path=x)"]


def test_reuse_is_measured_and_bad_routes_retire():
    acts = [("a", {"x": 1}, True, ""), ("b", {"y": 2}, True, "")]
    p = procedures.record("tidy the downloads folder now", acts, True, 5)
    procedures.record("tidy the downloads folder now", acts, False, 12, used=p["id"])
    procedures.record("tidy the downloads folder now", acts, False, 12, used=p["id"])
    assert procedures.find("tidy the downloads folder") is None  # retired after two worse runs
    p2 = procedures.record("rename the invoices by date", acts, True, 8)
    better = procedures.record("rename the invoices by date", acts, True, 4, used=p2["id"])
    assert better["steps"] == 4 and better["wins"] == 1


def test_skill_offer_after_three_same_routes():
    acts = [("a", {"x": 1}, True, ""), ("b", {"y": 2}, True, "")]
    for _ in range(3):
        p = procedures.record("export the daily stock sheet", acts, True, 4)
    assert procedures.skill_offer(p)
    procedures.mark_offered(p["id"])
    assert not procedures.skill_offer(procedures.find("export the daily stock sheet"))


def test_resume_brief_shows_the_plan(monkeypatch):
    from app import continuity

    tid = continuity.begin(77, "Enter 40 rows into SalesPro")
    continuity.step(77, "enter_row", {"row": 1}, True)
    continuity.step(77, "enter_row", {"row": 2}, True)
    continuity.step(77, "enter_row", {"row": 3}, True)
    continuity.plan(77, {"plan": [{"text": "Open SalesPro", "status": "done"}, {"text": "Enter rows", "status": "active"}]})
    brief = continuity.resume_brief(continuity.get(tid))
    assert "Plan when it stopped: 1. Open SalesPro [done]; 2. Enter rows [was on this]" in brief


def test_agent_run_finishes_long_task_and_stops_honestly():
    from app import autonomy_bench as ab

    r = ab.run_scenario(ab._long(40))
    assert r.passed, r.why
    h = ab.run_scenario(ab._hopeless())
    assert h.passed, h.why
    assert h.steps_by_run[0] <= 25


def test_agent_reuses_a_route():
    from app import autonomy_bench as ab

    r = ab.run_scenario(ab._repeat())
    assert r.passed, r.why
    assert r.steps_by_run[1] < r.steps_by_run[0]
