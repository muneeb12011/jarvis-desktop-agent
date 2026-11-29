"""Phase 3 (Zuvo brief): action contracts and evidence-based "done". A failed or unproven action is never
reported as done; the same message is never sent twice; failed postconditions replan a bounded number of times."""

from __future__ import annotations

import asyncio

import pytest

from app import agent as agent_mod
from app import capabilities, contracts
from app import tools as tools_mod
from app.providers import AssistantTurn, ToolCall
from app.tools import REGISTRY, Tool, ToolResult

tools_mod.load_all()

LINKEDIN = "Messaging | LinkedIn - Google Chrome | chrome.exe"
NOTEPAD = "*notes.txt - Notepad | notepad.exe"


@pytest.fixture
def screen(monkeypatch):
    box = {"value": "", "window": LINKEDIN, "host": "example.com"}
    monkeypatch.setattr(contracts, "FOCUSED_VALUE", lambda: box["value"])
    monkeypatch.setattr(contracts, "WINDOW", lambda: box["window"])
    monkeypatch.setattr(contracts, "PAGE_HOST", lambda: box["host"])
    monkeypatch.setattr(contracts, "SLEEP", lambda s: None)
    monkeypatch.setattr(capabilities, "FOREGROUND", lambda: box["window"])
    return box


def _ctx(tool, args, window=LINKEDIN, goal="message Ali hi", pending=""):
    return contracts.Context(tool, args, goal, window, "", pending)


def _run(ctx, result, screen=None, after=None):
    def act():
        if after:
            after()
        return result

    return contracts.run(ctx, act, lambda t: ToolResult(t, ok=False))


# ------------------------------------------------------------------ evidence


def test_type_is_met_only_when_the_field_holds_the_text(screen):
    screen["value"] = "Hello Ali"
    r, rec = _run(_ctx("type_text", {"text": "Hello Ali"}, window=NOTEPAD), ToolResult("Typed 9 characters."))
    assert rec.status == "met" and rec.source == "uia" and r.ok and "[contract type: met" in r.text
    screen["value"] = "Hello"
    r, rec = _run(_ctx("type_text", {"text": "Hello Ali"}, window=NOTEPAD), ToolResult("Typed 9 characters."))
    assert rec.status == "failed" and not r.ok and "FAILED" in r.text
    screen["value"] = None  # an app that hides its text
    r, rec = _run(_ctx("type_text", {"text": "x"}, window=NOTEPAD), ToolResult("Typed."))
    assert rec.status == "unknown" and r.ok


def test_send_needs_the_box_to_empty(screen):
    r, rec = _run(_ctx("type_text", {"text": "Hi Ali", "press_enter": True}),
                  ToolResult("Typed and pressed Enter. [send-check: still-in-box]"))
    assert rec.contract == "send_message" and rec.status == "failed" and not r.ok
    r, rec = _run(_ctx("type_text", {"text": "Hi Sara", "press_enter": True}),
                  ToolResult("Typed and pressed Enter. [send-check: cleared]"))
    assert rec.status == "met"


def test_the_same_message_is_never_sent_twice(screen):
    ok = ToolResult("Typed and pressed Enter. [send-check: cleared]")
    _run(_ctx("type_text", {"text": "Hi Ali", "press_enter": True}), ok)
    r, rec = _run(_ctx("type_text", {"text": "hi  ali", "press_enter": True}), ToolResult("should not run"))
    assert rec.source == "pre" and not r.ok and "already sent" in r.text
    r, rec = _run(_ctx("type_text", {"text": "Hi Ali"}), ToolResult("should not run"))  # typing it again too
    assert rec.source == "pre" and not r.ok
    r, rec = _run(_ctx("type_text", {"text": "Hi Ali", "press_enter": True}, goal="send Ali hi again"), ok)
    assert rec.status == "met"  # your own words asked for it
    r, rec = _run(_ctx("type_text", {"text": "Hi Ali", "press_enter": True}, window="Ali | WhatsApp.exe"), ok)
    assert rec.status == "met"  # another app is another target


def test_an_unknown_send_still_blocks_a_blind_resend(screen):
    screen["value"] = None
    _run(_ctx("type_text", {"text": "Invoice attached", "press_enter": True}), ToolResult("Typed. [send-check: unknown]"))
    r, rec = _run(_ctx("type_text", {"text": "Invoice attached", "press_enter": True}), ToolResult("x"))
    assert rec.source == "pre"


def test_press_enter_and_send_button_use_the_pending_text(screen):
    c = _ctx("press_keys", {"keys": ["enter"]}, pending="See you at 5")
    assert contracts.for_call(c).name == "send_message"
    c = contracts.Context("click_element", {"id": 4}, "", LINKEDIN, "Send", "See you at 5")
    assert contracts.for_call(c).name == "send_message"
    assert contracts.for_call(_ctx("press_keys", {"keys": ["enter"]}, window=NOTEPAD)) is None


def test_save_checks_the_title(screen):
    screen["window"] = "notes.txt - Notepad | notepad.exe"
    c = _ctx("press_keys", {"keys": ["ctrl", "s"]}, window=NOTEPAD)
    rec = contracts.run(c, lambda: ToolResult("Pressed ctrl+s."), lambda t: ToolResult(t, ok=False))[1]
    assert rec.status == "unknown"  # snapshot taken after the window variable was already clean
    screen["window"] = NOTEPAD

    def save():
        screen["window"] = "notes.txt - Notepad | notepad.exe"
        return ToolResult("Pressed ctrl+s.")

    assert contracts.run(c, save, lambda t: ToolResult(t, ok=False))[1].status == "met"
    screen["window"] = NOTEPAD
    assert contracts.run(c, lambda: ToolResult("Pressed."), lambda t: ToolResult(t, ok=False))[1].status == "failed"


def test_write_and_move_are_checked_on_disk(tmp_path):
    f = tmp_path / "a.txt"
    f.write_text("hello", encoding="utf-8")
    ctx = contracts.Context("write_file", {"path": str(f), "content": "hello"})
    assert _run(ctx, ToolResult(f"Wrote {f} (5 chars)."))[1].status == "met"
    ctx = contracts.Context("write_file", {"path": str(f), "content": "other"})
    r, rec = _run(ctx, ToolResult(f"Wrote {f} (5 chars)."))
    assert rec.status == "failed" and not r.ok
    b = tmp_path / "b.txt"
    ctx = contracts.Context("move_path", {"source": str(f), "destination": str(b)})
    res = ToolResult("Moved.", undo={"moves": [{"from": str(f), "to": str(b)}]})
    assert _run(ctx, res)[1].status == "failed"  # b doesn't exist: the move didn't happen
    f.rename(b)
    assert _run(ctx, ToolResult("Moved.", undo={"moves": [{"from": str(f), "to": str(b)}]}))[1].status == "met"


def test_open_url_reads_the_address_bar(screen):
    ctx = contracts.Context("open_url", {"url": "https://www.example.com/a"})
    screen["host"] = "example.com"
    assert _run(ctx, ToolResult("Opened."))[1].status == "met"
    screen["host"] = "evil.example"
    assert _run(ctx, ToolResult("Opened."))[1].status == "failed"
    screen["host"] = ""
    assert _run(ctx, ToolResult("Opened."))[1].status == "unknown"


def test_submit_needs_the_page_to_change(screen):
    ctx = contracts.Context("fill_form", {"fields": [], "submit_id": 9}, window=LINKEDIN)
    assert _run(ctx, ToolResult("Filled 2 fields.\nI did NOT submit because of the problems above."))[1].status == "failed"
    assert _run(ctx, ToolResult("Filled. Clicked [9] Submit."))[1].status == "unknown"

    def go():
        screen["window"] = "Thanks! | chrome.exe"

    assert _run(ctx, ToolResult("Filled. Clicked [9] Submit."), after=go)[1].status == "met"


def test_a_crashing_collector_is_never_met(screen, monkeypatch):
    monkeypatch.setattr(contracts, "FOCUSED_VALUE", lambda: 1 / 0)
    r, rec = _run(_ctx("type_text", {"text": "x"}, window=NOTEPAD), ToolResult("Typed."))
    assert rec.status == "unknown" and "evidence check failed" in rec.detail


def test_flag_off_passes_results_through(screen, monkeypatch):
    monkeypatch.setenv("JARVIS_CONTRACTS", "off")
    r, rec = _run(_ctx("type_text", {"text": "x"}), ToolResult("Typed."))
    assert rec is None and r.text == "Typed."


def test_a_later_success_clears_a_failure():
    R = contracts.Record
    recs = [R("type", "k", "failed", "uia", "x"), R("type", "k", "met", "uia", "y")]
    assert contracts.unresolved(recs) == [] and contracts.failures_for(recs, "k") == 1
    assert contracts.unresolved(recs[:1])


# ------------------------------------------------------------------ through the real agent loop


class Brain:
    def __init__(self, turns, check='{"verdict": "done", "reason": "looks done", "fix": ""}'):
        self.turns, self.check = list(turns), check
        self.current = type("P", (), {"supports_vision": False})()

    def complete(self, system, messages, tools):
        if not tools:
            return AssistantTurn(self.check, provider="fake")
        return self.turns.pop(0) if self.turns else AssistantTurn("Done.", provider="fake")

    def status(self):
        return []


def _agent(monkeypatch, request, turns, tool_fn, answer=True):
    t = Tool("type_text", "", {"type": "object", "properties": {}}, tool_fn, category="screen", mutates=True)
    t.ui_thread = True
    monkeypatch.setitem(REGISTRY, "type_text", t)
    monkeypatch.setattr(agent_mod.Agent, "_take_screen", lambda self: asyncio.sleep(0, True))
    events, holder = [], {}

    async def emit(e):
        events.append(e)
        if e["type"] == "confirm_request":
            asyncio.get_running_loop().call_soon(holder["a"].resolve_confirm, e["id"], answer)

    async def go():
        a = agent_mod.Agent(emit, brain=Brain(turns))
        holder["a"] = a
        await a.submit(request)
        await a.task
        return a

    return asyncio.run(go()), events


def _reply(events):
    return [e for e in events if e["type"] == "reply"][-1]["text"]


def test_benchmark_checker_cannot_say_done_for_an_unsent_message(monkeypatch, screen):
    """Known problem 3a (2026-11-27): the checker said "done" for a message that was never sent."""
    typed = []
    fn = lambda text="", press_enter=False, **a: typed.append(text) or ToolResult(  # noqa: E731
        "Typed and pressed Enter. [send-check: still-in-box] The text is still in the box, so it was NOT sent.")
    turns = [AssistantTurn("", [ToolCall("c1", "type_text", {"text": "Hi Ali", "press_enter": True})], provider="fake"),
             AssistantTurn("Sent it.", provider="fake")]
    a, events = _agent(monkeypatch, "message Ali hi on linkedin", turns, fn)
    assert "Not done, checked in code" in _reply(events) and "still in the box" in _reply(events)


def test_benchmark_the_same_message_is_not_typed_three_times(monkeypatch, screen):
    """Known problem 3b (2026-11-27): the same message was typed three times."""
    typed = []
    fn = lambda text="", press_enter=False, **a: typed.append(text) or ToolResult("Typed and pressed Enter. [send-check: cleared]")  # noqa: E731
    call = lambda i: ToolCall(f"c{i}", "type_text", {"text": "Hi Ali", "press_enter": True})  # noqa: E731
    turns = [AssistantTurn("", [call(1)], provider="fake"), AssistantTurn("", [call(2)], provider="fake"),
             AssistantTurn("", [call(3)], provider="fake"), AssistantTurn("Sent.", provider="fake")]
    a, events = _agent(monkeypatch, "message Ali hi on linkedin", turns, fn)
    assert typed == ["Hi Ali"], typed


def test_failed_postconditions_replan_then_stop(monkeypatch, screen):
    screen["window"] = NOTEPAD
    screen["value"] = "something else"
    typed = []
    fn = lambda text="", **a: typed.append(text) or ToolResult("Typed.")  # noqa: E731
    turns = [AssistantTurn("", [ToolCall(f"c{i}", "type_text", {"text": "total: 42"})], provider="fake") for i in range(5)]
    a, events = _agent(monkeypatch, "type total: 42 in notepad", turns, fn)
    assert len(typed) == contracts.MAX_REPLANS and "I stopped" in _reply(events)


def test_a_met_contract_lets_the_task_finish(monkeypatch, screen):
    screen["window"] = NOTEPAD
    screen["value"] = "total: 42"
    fn = lambda text="", **a: ToolResult("Typed.")  # noqa: E731
    turns = [AssistantTurn("", [ToolCall("c1", "type_text", {"text": "total: 42"})], provider="fake"),
             AssistantTurn("Typed it.", provider="fake")]
    a, events = _agent(monkeypatch, "type total: 42 in notepad", turns, fn)
    assert "Not done" not in _reply(events) and a._contracts[-1].status == "met"
