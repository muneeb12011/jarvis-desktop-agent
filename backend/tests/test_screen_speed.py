"""Faster screen work: chained actions look once, off-screen controls don't use up the numbers, fewer self-checks,
and posts read off a Facebook feed can go through the batch comment flow."""

import asyncio

import pytest

from app import agent as agent_mod
from app import config, db, leads, memory, outreach, toolsets, uia, verify
from app.providers import AssistantTurn, ToolCall
from app.tools import Tool, ToolResult, load_all, screen


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    monkeypatch.setattr(memory, "DB_PATH", tmp_path / "m.db")
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "a.db")
    monkeypatch.setattr(leads, "DB_PATH", tmp_path / "leads.db")
    monkeypatch.setattr(leads.config, "DATA_DIR", tmp_path)
    monkeypatch.setattr(config, "CONFIRM_LEVEL", "normal")
    monkeypatch.setattr(config, "VERIFY", "off")
    monkeypatch.setattr(agent_mod.undo, "before", lambda *a, **k: None)
    monkeypatch.setattr(agent_mod.undo, "commit", lambda *a, **k: None)


class ScriptedBrain:
    def __init__(self, turns):
        self.turns = list(turns)
        self.seen = []
        self.current = type("P", (), {"supports_vision": True})()

    def complete(self, system, messages, tools):
        self.seen.append([dict(m) for m in messages])
        return self.turns.pop(0)

    def status(self):
        return []


def _fake_gui(name, log, fail=False):
    def run(**args):
        log.append((name, screen.STATE.get("deferred")))
        if fail:
            return ToolResult(f"{name} missed", ok=False)
        if screen.STATE.get("deferred"):
            return ToolResult(f"{name} done (Screen shown after the last action of this turn.)")
        return ToolResult(f"{name} done", image_b64="SHOT-" + name)

    return Tool(name, name, {"type": "object", "properties": {}}, run, category="screen", ui_thread=True, mutates=True)


def _run(turns, log, fail=None, look=None):
    events = []

    async def emit(e):
        events.append(e)

    async def go():
        a = agent_mod.Agent(emit, brain=ScriptedBrain(turns))
        a.tools = dict(a.tools)  # load_all() hands back the shared registry; keep the fakes out of it
        for n in ("click_element", "type_text", "press_keys"):
            a.tools[n] = _fake_gui(n, log, fail=(n == fail))
        await a.submit("comment on the post")
        await a.task
        return a

    return asyncio.run(go()), events


def test_chained_actions_run_back_to_back_and_look_once(monkeypatch):
    log = []
    looks = []
    monkeypatch.setattr(agent_mod, "_look", lambda: looks.append(1) or ToolResult("[1] Button 'x'", image_b64="LOOK"))
    calls = [
        ToolCall("a", "click_element", {"id": 3}),
        ToolCall("b", "type_text", {"text": "hi", "press_enter": True}),
    ]
    a, events = _run([AssistantTurn("", calls, provider="f"), AssistantTurn("Posted.", provider="f")], log)
    # the first action skipped its own screenshot; the last one looked
    assert log == [("click_element", True), ("type_text", False)]
    assert looks == []  # the last action's own screenshot was enough
    shots = [m for m in a.brain.seen[1] if m.get("image_b64")]
    assert shots and shots[-1]["image_b64"] == "SHOT-type_text"
    assert screen.STATE["deferred"] is False


def test_a_failed_action_stops_the_chain_and_shows_the_screen(monkeypatch):
    log = []
    monkeypatch.setattr(agent_mod, "_look", lambda: ToolResult("[1] Button 'Comment'", image_b64="LOOK"))
    calls = [
        ToolCall("a", "click_element", {"id": 3}),
        ToolCall("b", "type_text", {"text": "hi"}),
        ToolCall("c", "press_keys", {"keys": ["enter"]}),
    ]
    a, _ = _run([AssistantTurn("", calls, provider="f"), AssistantTurn("Couldn't post it.", provider="f")], log, "type_text")
    assert [n for n, _ in log] == ["click_element", "type_text"]  # press_keys never ran
    msgs = a.brain.seen[1]
    tool_msgs = {m["tool_call_id"]: m["content"] for m in msgs if m["role"] == "tool"}
    assert "skipped" in tool_msgs["c"]
    look = [m for m in msgs if m.get("image_b64")][-1]
    assert look["image_b64"] == "LOOK" and "Comment" in look["text"]


def test_a_single_action_still_takes_its_own_screenshot():
    log = []
    _run([AssistantTurn("", [ToolCall("a", "click_element", {"id": 1})], provider="f"), AssistantTurn("ok", provider="f")], log)
    assert log == [("click_element", False)]


def test_deferred_observe_is_instant_and_keeps_the_numbers(monkeypatch):
    screen.STATE["elements"] = ["kept"]
    screen.set_deferred(True)
    try:
        r = screen._observe("Clicked [3].")
    finally:
        screen.set_deferred(False)
    assert r.ok and r.image_b64 is None and "after the last action" in r.text
    assert screen.STATE["elements"] == ["kept"]


def test_offscreen_controls_are_not_counted():
    view = (0, 0, 1920, 1080)
    assert uia._overlaps((100, 100, 300, 140), view)
    assert not uia._overlaps((100, 2400, 300, 2440), view)  # far down a long feed
    assert not uia._overlaps((-500, 10, -300, 40), view)


def test_self_check_skipped_when_it_cannot_help():
    gui = Tool("click", "", {}, lambda: "", category="screen", ui_thread=True, mutates=True)
    finish = Tool("finish_comment", "", {}, lambda: "", category="leads", mutates=True)
    assert verify.worth_checking([gui], "Done, it's posted.")
    assert not verify.worth_checking([gui], "Which post do you mean?")
    assert not verify.worth_checking([gui], "I couldn't find the comment box.")
    assert not verify.worth_checking([gui, finish], "Posted 5 of 5.")


def test_facebook_posts_read_off_the_screen_go_through_the_batch_flow():
    page = "https://www.facebook.com/search/posts?q=need%20a%20website"
    out = outreach.save_seen_posts(
        [
            {"author": "Sara Khan", "text": "Looking for someone to build a Shopify store for my clothing brand."},
            {"author": "Ali R", "text": "Need a React developer for a two week dashboard project, paid."},
            {"author": "x", "text": "hi"},
        ],
        page,
    )
    assert len(out["saved"]) == 2 and out["problems"]
    again = outreach.save_seen_posts([{"author": "Sara Khan", "text": "Looking for someone to build a Shopify store for my clothing brand."}], page)
    assert again["saved"] == out["saved"][:1]  # never saved twice
    planned = outreach.plan(5, "facebook")
    assert {p["id"] for p in planned} == set(out["saved"])
    assert all(p["platform"] == "facebook" for p in planned)
    sara = next(p for p in planned if p["company"] == "Sara Khan")
    res = outreach.save_drafts(
        [{"id": sara["id"], "comment": "A clothing brand on Shopify is a good fit; are you starting from a theme or a custom design?"}]
    )
    assert res["accepted"] == [sara["id"]]
    outreach.approve([sara["id"]])
    item = outreach.next_item(sleep=lambda s: None)
    assert item["url"] == page
    assert "Sara Khan" in item["playbook"] and "Looking for someone" in item["playbook"]
    assert "Facebook" in item["playbook"]


def test_asking_about_facebook_loads_the_right_tools():
    known = set(toolsets.available_groups(load_all()))
    got = toolsets.keyword_groups("find leads on facebook and comment on posts", known)
    assert {"leads", "screen_extra", "headsup"} <= got
    assert "save_screen_leads" in toolsets.BUILTIN_GROUPS["leads"]
