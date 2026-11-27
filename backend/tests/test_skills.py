"""Skills: show me once (recorded demos), instant replay (saved agent runs), parameters, replay and approvals."""

from __future__ import annotations

import asyncio
import json
from dataclasses import dataclass
from types import SimpleNamespace

import pytest

from app import autonomy, recorder, skills, uia
from app.tools import ToolResult, load_all


@pytest.fixture(autouse=True)
def fresh_db(tmp_path, monkeypatch):
    monkeypatch.setattr(skills, "DB_PATH", tmp_path / "skills.db")
    skills._last_trace.clear()
    skills._traces.clear()
    skills._cancel.clear()
    yield


@dataclass
class FakeBrain:
    reply: str
    calls: int = 0

    def complete(self, system, messages, tools):
        self.calls += 1
        return SimpleNamespace(text=self.reply)


def win(app="excel.exe", title="Book1 - Excel", rect=(0, 0, 1000, 800), cls="XLMAIN"):
    return {"app": app, "exe": f"C:\\Apps\\{app}", "title": title, "rect": list(rect), "cls": cls}


def click(name, ctype="Button", x=100, y=50, t=0.0, w=None, aid="", double=False):
    return {
        "t": t,
        "type": "click",
        "x": x,
        "y": y,
        "button": "left",
        "double": double,
        "el": {"name": name, "ctype": ctype, "aid": aid, "rect": [x - 10, y - 5, x + 10, y + 5]},
        "win": w or win(),
    }


def chars(text, t=1.0, w=None, secret=False):
    return [
        {"t": t + i * 0.01, "type": "char", "ch": c, "secret": secret, "win": w or win()} for i, c in enumerate(text)
    ]


def key(*keys, t=2.0, w=None):
    return {"t": t, "type": "key", "keys": list(keys), "win": w or win()}


# ------------------------------------------------------------------ compile_demo


def test_demo_becomes_open_click_type_keys_steps():
    events = [click("Name box", "Edit"), *chars("Ali Khan"), key("enter"), key("ctrl", "s")]
    steps = skills.compile_demo(events)
    assert [s["kind"] for s in steps] == ["open", "click", "type", "keys", "keys"]
    assert steps[0]["app"] == "excel.exe" and steps[0]["exe"].endswith("excel.exe")
    assert steps[1]["name"] == "Name box" and steps[1]["ctype"] == "Edit"
    assert steps[1]["rel"] == [0.1, 0.0625]
    assert steps[2]["text"] == "Ali Khan"
    assert steps[4]["keys"] == ["ctrl", "s"]


def test_backspace_edits_the_typed_word_like_on_screen():
    events = [click("Search", "Edit"), *chars("hellp"), key("backspace"), *chars("o", t=3)]
    steps = skills.compile_demo(events)
    assert steps[-1] == {"kind": "type", "text": "hello"}


def test_taskbar_and_start_menu_clicks_become_one_open_step():
    shell = win("explorer.exe", "", cls="Shell_TrayWnd")
    search = win("searchhost.exe", "Search", cls="Windows.UI.Core.CoreWindow")
    events = [
        click("Start", w=shell),
        *chars("notepad", w=search),
        key("enter", w=search),
        *chars("hi there", t=5, w=win("notepad.exe", "Untitled - Notepad")),
    ]
    steps = skills.compile_demo(events)
    assert [s["kind"] for s in steps] == ["open", "type"]
    assert steps[0]["app"] == "notepad.exe"
    assert steps[1]["text"] == "hi there"


def test_password_box_typing_is_never_kept():
    login = win("chrome.exe", "Portal")
    events = [click("Password", "Edit", w=login), *chars("", w=login)]
    events += [{"t": 1.0, "type": "char", "secret": True, "win": login} for _ in range(8)]
    events += [key("enter", w=login)]
    steps = skills.compile_demo(events)
    assert [s["kind"] for s in steps] == ["open", "click", "secret", "keys"]
    assert '"ch"' not in json.dumps(steps)


def test_typed_secret_shapes_are_dropped_even_outside_password_boxes():
    s = skills.save("api", [{"kind": "type", "text": "sk-ant-api03-" + "a" * 90}])
    assert s.steps == [{"kind": "secret"}]


def test_switching_apps_inserts_open_and_long_pauses_become_waits():
    events = [click("A"), *chars("x", t=1), *chars("y", t=10, w=win("notepad.exe", "Notes"))]
    steps = skills.compile_demo(events)
    assert [s["kind"] for s in steps] == ["open", "click", "type", "open", "type"]
    events = [click("A"), *chars("x", t=6)]
    assert [s["kind"] for s in skills.compile_demo(events)] == ["open", "click", "wait", "type"]


def test_double_click_and_scroll_merge():
    events = [click("Cell", double=True), {"t": 1, "type": "scroll", "x": 5, "y": 5, "dy": -120, "win": win()}]
    events.append({"t": 1.1, "type": "scroll", "x": 5, "y": 5, "dy": -240, "win": win()})
    steps = skills.compile_demo(events)
    assert steps[1]["double"] is True
    assert steps[2] == {"kind": "scroll", "amount": -360, "rel": [0.005, pytest.approx(0.0062, abs=1e-3)]}


# ------------------------------------------------------------------ key events from the recorder


def test_key_events():
    assert recorder.key_event(None, "a", 0x41, set()) == {"type": "char", "ch": "a"}
    assert recorder.key_event(None, "A", 0x41, {"shift"}) == {"type": "char", "ch": "A"}
    assert recorder.key_event(None, "\x13", 0x53, {"ctrl"}) == {"type": "key", "keys": ["ctrl", "s"]}
    assert recorder.key_event(None, "\x13", 0x53, {"ctrl", "shift"}) == {"type": "key", "keys": ["ctrl", "shift", "s"]}
    assert recorder.key_event("enter", None, None, set()) == {"type": "key", "keys": ["enter"]}
    assert recorder.key_event("tab", None, None, {"shift"}) == {"type": "key", "keys": ["shift", "tab"]}
    assert recorder.key_event("space", None, None, set()) == {"type": "char", "ch": " "}
    assert recorder.key_event("ctrl_l", None, None, set()) is None
    assert recorder.key_event(None, "@", 0x32, {"altgr", "ctrl", "alt"}) == {"type": "char", "ch": "@"}


def test_recorder_skips_jarvis_and_password_managers():
    jar = SimpleNamespace(name="Jarvis.exe", exe="C:\\Jarvis\\Jarvis.exe", title="Jarvis")
    dev = SimpleNamespace(name="electron.exe", exe="D:\\transfer\\screen-agent\\frontend\\electron.exe", title="x")
    vault = SimpleNamespace(name="Bitwarden.exe", exe="", title="Vault")
    assert recorder._is_jarvis(jar) and recorder._is_jarvis(dev)
    assert recorder._private(vault)
    assert not recorder._private(SimpleNamespace(name="excel.exe", exe="", title=""))


def test_recorder_refuses_off_windows(monkeypatch):
    monkeypatch.setattr(recorder, "IS_WINDOWS", False)
    assert "Windows" in recorder.Recorder().start()


# ------------------------------------------------------------------ storage, names and parameters


def test_save_find_rename_delete():
    s = skills.save("Weekly Report!", [{"kind": "keys", "keys": ["ctrl", "s"]}], "saves it")
    assert s.name == "weekly report"
    assert skills.find("weekly report").id == s.id
    assert skills.find("the weekly report").id == s.id  # close enough
    assert skills.find(str(s.id)).id == s.id
    assert skills.find("something else entirely") is None
    assert skills.rename("weekly report", "friday report").name == "friday report"
    with pytest.raises(skills.SkillError):
        skills.save("friday report", [{"kind": "wait"}], replace=False)
    assert skills.delete("friday report") and skills.all_skills() == []


def test_bad_steps_are_refused():
    with pytest.raises(skills.SkillError):
        skills.save("x", [])
    with pytest.raises(skills.SkillError):
        skills.save("x", [{"kind": "launch_missiles"}])
    with pytest.raises(skills.SkillError):
        skills.save("x", [{"kind": "tool", "tool": "run_powershell", "args": {"command": "echo AKIAIOSFODNN7EXAMPLE"}}])


def test_generalize_finds_only_values_that_were_really_typed():
    steps = [{"kind": "open", "app": "outlook.exe"}, {"kind": "type", "text": "Hi Ali, the invoice is 5000 PKR"}]
    brain = FakeBrain(
        json.dumps(
            {
                "name": "Invoice Email",
                "description": "Emails an invoice.",
                "params": [
                    {"name": "client", "example": "Ali"},
                    {"name": "amount", "example": "5000"},
                    {"name": "made_up", "example": "Zubair"},
                ],
            }
        )
    )
    info = skills.generalize(brain, steps, "email ali the invoice")
    assert info["name"] == "invoice email"
    assert [p["name"] for p in info["params"]] == ["client", "amount"]
    templ = skills.templatize(steps, info["params"])
    assert templ[1]["text"] == "Hi {client}, the invoice is {amount} PKR"


def test_generalize_offline_falls_back():
    info = skills.generalize(None, [{"kind": "keys", "keys": ["f5"]}], "refresh the dashboard", "")
    assert info["name"] == "refresh the dashboard" and info["params"] == []
    bad = FakeBrain("sorry I can't")
    assert skills.generalize(bad, [{"kind": "keys", "keys": ["f5"]}], "x", "my name")["name"] == "my name"


def test_fill_only_touches_known_params():
    assert skills.fill("Hi {client}, {not_a_param} {}", {"client": "Sara"}) == "Hi Sara, {not_a_param} {}"
    assert skills.fill({"a": ["{x}"]}, {"x": "1"}) == {"a": ["1"]}


def test_resolve_params_uses_taught_example_or_complains():
    s = skills.save("mail", [{"kind": "type", "text": "{who}"}], params=[{"name": "who", "example": "Ali"}])
    assert skills.resolve_params(s, {}) == {"who": "Ali"}
    assert skills.resolve_params(s, {"who": "Sara"}) == {"who": "Sara"}
    s2 = skills.save("mail2", [{"kind": "type", "text": "{who}"}], params=[{"name": "who", "example": ""}])
    with pytest.raises(skills.SkillError, match="needs: who"):
        skills.resolve_params(s2, {})


def test_prompt_block_lists_skills_with_params():
    assert "start_recording" in skills.prompt_block()
    skills.save(
        "invoice", [{"kind": "type", "text": "{client}"}], "sends an invoice", [{"name": "client", "example": "Ali"}]
    )
    block = skills.prompt_block()
    assert "- invoice (needs: client): sends an invoice" in block and "run_skill" in block


# ------------------------------------------------------------------ replay


class FakeDesk:
    def __init__(self, missing=()):
        self.log = []
        self.missing = set(missing)

    def sleep(self, s):
        pass

    def open_app(self, app, exe, title):
        self.log.append(("open", app))
        return ""

    def ensure_front(self, app, title):
        self.log.append(("front", app))
        return ""

    def find_target(self, st, timeout):
        if st.get("name") in self.missing:
            return None
        return (10, 20)

    def click(self, x, y, button="left", double=False):
        self.log.append(("click", x, y, button, double))

    def type_text(self, text):
        self.log.append(("type", text))

    def keys(self, keys):
        self.log.append(("keys", tuple(keys)))

    def scroll(self, amount, rel):
        self.log.append(("scroll", amount))

    def drag(self, a, b):
        self.log.append(("drag",))
        return ""


def _demo_skill():
    return skills.save(
        "invoice",
        [
            {"kind": "open", "app": "excel.exe", "exe": "", "title": ""},
            {"kind": "click", "app": "excel.exe", "name": "Name", "ctype": "Edit"},
            {"kind": "type", "text": "{client}"},
            {"kind": "keys", "keys": ["enter"]},
            {"kind": "tool", "tool": "fake_tool", "args": {"to": "{client}"}},
        ],
        params=[{"name": "client", "example": "Ali"}],
    )


def test_replay_runs_every_step_with_params_and_no_model():
    _demo_skill()
    desk = FakeDesk()
    tools_run = []
    player = skills.Player(desk, lambda name, args: tools_run.append((name, args)) or ToolResult("ok"))
    out = skills.run("invoice", {"client": "Sara"}, player=player)
    assert out.ok and out.done == 5, out.text
    assert ("type", "Sara") in desk.log and ("keys", ("enter",)) in desk.log
    assert tools_run == [("fake_tool", {"to": "Sara"})]
    s = skills.find("invoice")
    assert s.runs == 1 and s.fails == 0


def test_replay_stops_at_a_missing_control_and_says_what_is_left():
    _demo_skill()
    out = skills.run("invoice", {}, player=skills.Player(FakeDesk(missing={"Name"}), lambda n, a: ToolResult("ok")))
    assert not out.ok and out.failed_step == 2
    assert "stopped at step 2 of 5" in out.text and "couldn't find 'Name'" in out.text
    assert '3. Type "Ali"' in out.text  # what's left, with the taught value filled in
    assert skills.find("invoice").fails == 1


def test_replay_stops_when_a_tool_step_fails():
    _demo_skill()
    out = skills.run("invoice", {}, player=skills.Player(FakeDesk(), lambda n, a: ToolResult("nope", ok=False)))
    assert not out.ok and out.failed_step == 5 and "nope" in out.text


def test_password_step_pauses_and_resumes_from_next_step():
    skills.save(
        "login", [{"kind": "open", "app": "chrome.exe"}, {"kind": "secret"}, {"kind": "keys", "keys": ["enter"]}]
    )
    desk = FakeDesk()
    out = skills.run("login", player=skills.Player(desk, lambda n, a: ToolResult("ok")))
    assert not out.ok and out.failed_step == 2 and "start_step=3" in out.text
    out = skills.run("login", start_step=3, player=skills.Player(desk, lambda n, a: ToolResult("ok")))
    assert out.ok and desk.log[-1] == ("keys", ("enter",))


def test_stop_cancels_a_replay():
    skills.save("long", [{"kind": "keys", "keys": ["a"]}, {"kind": "keys", "keys": ["b"]}])

    class StopDesk(FakeDesk):
        def keys(self, keys):
            super().keys(keys)
            skills.cancel()

    desk = StopDesk()
    out = skills.run("long", player=skills.Player(desk, lambda n, a: ToolResult("ok")))
    assert not out.ok and "said stop" in out.text and len([x for x in desk.log if x[0] == "keys"]) == 1


def test_unknown_skill_lists_what_exists():
    skills.save("alpha", [{"kind": "wait", "seconds": 1}])
    out = skills.run("zeta")
    assert not out.ok and "alpha" in out.text


def test_matching_prefers_automation_id_then_name_then_position():
    st = {"name": "Save", "ctype": "Button", "aid": "", "rel": [0.9, 0.1]}
    rect = (0, 0, 1000, 1000)
    near = uia.Element(1, "Save", "Button", (880, 90, 920, 110))
    far = uia.Element(2, "Save", "Button", (80, 890, 120, 910))
    other = uia.Element(3, "Open", "Button", (880, 90, 920, 110))
    assert skills._score(near, st, rect) > skills._score(far, st, rect) > 0
    assert skills._score(other, st, rect) == 0
    by_id = {"name": "Save as PDF", "ctype": "Button", "aid": "btnPdf", "rel": None}
    renamed = uia.Element(4, "Export PDF", "Button", (0, 0, 10, 10), "btnPdf")
    assert skills._score(renamed, by_id, rect) > 0  # the label changed, the AutomationId didn't


# ------------------------------------------------------------------ approvals


def _register_fake(monkeypatch, reason):
    from app.tools import REGISTRY, Tool

    t = Tool("fake_tool", "x", {"type": "object", "properties": {}}, lambda **k: "ok", confirm=lambda a: reason)
    monkeypatch.setitem(REGISTRY, "fake_tool", t)
    load_all()


def test_skill_asks_with_the_steps_own_approval(monkeypatch):
    _register_fake(monkeypatch, "This sends a message.")
    s = _demo_skill()
    reason = skills.approval_reason(s, {"client": "Sara"})
    assert "invoice" in reason and "fake_tool(to=Sara)" in reason and "sends a message" in reason
    assert not isinstance(reason, autonomy.HardConfirm)


def test_a_hard_step_makes_the_whole_skill_always_ask(monkeypatch):
    _register_fake(monkeypatch, autonomy.HardConfirm("Posts from your account."))
    s = _demo_skill()
    assert isinstance(skills.approval_reason(s, {"client": "x"}), autonomy.HardConfirm)
    # ...even in work-without-asking mode, through the run_skill tool's own gate
    monkeypatch.setattr(autonomy, "active", lambda: True)
    run_tool = load_all()["run_skill"]
    assert isinstance(run_tool.confirmation_reason({"name": "invoice"}), autonomy.HardConfirm)


def test_skill_without_risky_steps_needs_no_extra_approval(monkeypatch):
    _register_fake(monkeypatch, None)
    _demo_skill()
    assert skills.approval_reason(skills.find("invoice"), {"client": "x"}) is None


# ------------------------------------------------------------------ instant replay: traces of agent runs


def _tool(name, mutates=False, ui=False):
    return SimpleNamespace(name=name, mutates=mutates, ui_thread=ui)


def test_a_finished_run_keeps_its_successful_actions_only(monkeypatch):
    from app.tools import screen

    frame = SimpleNamespace(to_screen=lambda x, y: (x * 2, y * 2))
    monkeypatch.setattr(
        screen, "STATE", {"frame": frame, "elements": [uia.Element(7, "Send", "Button", (90, 40, 110, 60), "send")]}
    )
    monkeypatch.setattr(
        skills, "_window_now", lambda: {"app": "outlook.exe", "title": "Inbox", "rect": (0, 0, 1000, 500)}
    )
    skills.trace_begin(1, "email sara the report")
    calls = [
        (_tool("open_app", mutates=True), {"name": "outlook"}, True),
        (_tool("web_search"), {"query": "x"}, True),  # a look-up: not replayed
        (_tool("screenshot", ui=True), {}, True),
        (_tool("type_text", mutates=True, ui=True), {"text": "Hi Sara", "element_id": 7, "press_enter": True}, True),
        (_tool("click_element", mutates=True, ui=True), {"id": 99}, False),  # failed: dropped
        (_tool("click_element", mutates=True, ui=True), {"id": 7}, True),
        (_tool("press_keys", mutates=True, ui=True), {"keys": "ctrl+s"}, True),
    ]
    for tool, args, ok in calls:
        pending = skills.trace_step(1, tool, args)
        skills.trace_done(1, pending, ok)
    skills.trace_end(1, "completed")
    steps = skills.last_task()["steps"]
    assert [s["kind"] for s in steps] == ["tool", "click", "type", "keys", "click", "keys"]
    assert steps[0] == {"kind": "tool", "tool": "open_app", "args": {"name": "outlook"}}
    assert steps[1]["name"] == "Send" and steps[1]["aid"] == "send" and steps[1]["rel"] == [0.1, 0.1]
    assert steps[-1]["keys"] == ["ctrl", "s"]


def test_failed_or_question_runs_are_not_offered(monkeypatch):
    skills.trace_begin(2, "what's the weather")
    skills.trace_done(2, skills.trace_step(2, _tool("weather"), {}), True)
    skills.trace_end(2, "completed")
    assert skills.last_task() == {}
    skills.trace_begin(3, "do x")
    skills.trace_done(3, skills.trace_step(3, _tool("open_app", mutates=True), {"name": "x"}), True)
    skills.trace_end(3, "error")
    assert skills.last_task() == {}


def test_save_last_task_names_it_and_makes_params(monkeypatch):
    skills.trace_begin(4, "message hassan on slack that the build is green")
    tool = _tool("slack_send", mutates=True)
    skills.trace_done(4, skills.trace_step(4, tool, {"channel": "hassan", "text": "build is green"}), True)
    skills.trace_end(4, "completed")
    brain = FakeBrain(
        '{"name": "tell someone on slack", "description": "Slack message", "params": [{"name": "person", "example": "hassan"}]}'
    )
    s = skills.save_last_task(brain)
    assert s.name == "tell someone on slack" and s.source == "run"
    assert s.steps[0]["args"] == {"channel": "{person}", "text": "build is green"}
    with pytest.raises(skills.SkillError):
        skills._last_trace.clear()
        skills.save_last_task(brain)


def test_run_skill_inside_a_run_is_traced_as_its_steps():
    skills.save("hello", [{"kind": "type", "text": "hi {who}"}], params=[{"name": "who", "example": "Ali"}])
    skills.trace_begin(5, "say hi")
    pending = skills.trace_step(
        5, _tool("run_skill", mutates=True, ui=True), {"name": "hello", "params": {"who": "Sara"}}
    )
    skills.trace_done(5, pending, True)
    skills.trace_end(5, "completed")
    assert skills.last_task()["steps"] == [{"kind": "type", "text": "hi Sara"}]


def test_tracing_never_breaks_a_tool(monkeypatch):
    skills.trace_begin(6, "x")
    monkeypatch.setattr(skills, "_call_to_steps", lambda *a: 1 / 0)
    assert skills.trace_step(6, _tool("open_app", mutates=True), {}) is None


def test_agent_run_tool_traces_through_the_real_path(monkeypatch):
    from app import agent as agent_mod
    from app.tools import Tool

    t = Tool("fake_do", "x", {"type": "object", "properties": {}}, lambda **k: "done", mutates=True)
    skills.trace_begin(77, "do the thing")
    res, _ = agent_mod._run_tool(t, {"a": 1}, 77)
    assert res.ok
    skills.trace_end(77, "completed")
    assert skills.last_task()["steps"] == [{"kind": "tool", "tool": "fake_do", "args": {"a": 1}}]


# ------------------------------------------------------------------ the tools and the HUD


def test_tools_are_registered_and_grouped():
    from app import toolsets

    reg = load_all()
    for name in (
        "run_skill",
        "list_skills",
        "delete_skill",
        "start_recording",
        "stop_recording",
        "save_last_task_as_skill",
    ):
        assert name in reg
    assert reg["run_skill"].ui_thread and reg["run_skill"].mutates
    assert "run_skill" in toolsets.CORE
    assert "skills" in toolsets.keyword_groups("watch me do this", {"skills"})
    assert "skills" in toolsets.keyword_groups("save that as a skill", {"skills"})


def test_guard_treats_running_and_saving_skills_as_high_impact():
    from app import guard

    assert {"run_skill", "save_last_task_as_skill"} <= guard.HIGH_IMPACT


def test_save_last_tool_hands_off_to_main_hook():
    out = load_all()["save_last_task_as_skill"].run({"name": "my thing"})
    assert out.ui == {"type": "save_last_skill", "name": "my thing", "description": ""}


def test_hud_actions_are_allowed():
    from app.schemas import ActionMessage, parse_client_message

    for name in (
        "skill_list",
        "skill_run",
        "skill_delete",
        "skill_rename",
        "skill_save_last",
        "record_start",
        "record_stop",
    ):
        assert isinstance(parse_client_message({"type": "action", "name": name, "args": {}}), ActionMessage)


def test_main_hook_saves_the_last_task(monkeypatch):
    from app import main

    skills.trace_begin(9, "open notepad")
    skills.trace_done(9, skills.trace_step(9, _tool("open_app", mutates=True), {"name": "notepad"}), True)
    skills.trace_end(9, "completed")
    monkeypatch.setattr(main, "agent", SimpleNamespace(brain=FakeBrain('{"name": "notes", "params": []}')))
    sent = []

    async def fake_broadcast(p):
        sent.append(p)

    monkeypatch.setattr(main.hub, "broadcast", fake_broadcast)
    text = asyncio.run(main._hook_save_last_skill({"name": ""}))
    assert "Saved as the skill 'notes'" in text
    assert sent and sent[-1]["type"] == "skills" and sent[-1]["items"][0]["name"] == "notes"


def test_clicks_inside_a_big_pane_keep_the_position_not_the_pane():
    page = {"name": "Inbox - Gmail", "ctype": "Document", "aid": "", "rect": [0, 80, 1000, 800]}
    ev = click("x", x=300, y=400)
    ev["el"] = page
    steps = skills.compile_demo([ev])
    assert steps[1]["name"] == "" and steps[1]["rel"] == [0.3, 0.5]


def test_desktop_fast_path_finds_the_control_where_it_was(monkeypatch):
    desk = skills.Desktop()
    monkeypatch.setattr(desk, "_rect", lambda: (0, 0, 1000, 1000))
    monkeypatch.setattr(uia, "element_at", lambda x, y: uia.Element(0, "Export", "Text", (x - 5, y - 5, x + 5, y + 5)))
    monkeypatch.setattr(uia, "interactive_elements", lambda **k: [])
    st = {"name": "Export", "ctype": "Text", "aid": "", "rel": [0.5, 0.2]}
    assert desk.find_target(st, timeout=0.1) == (500, 200)
    st2 = {"name": "Import", "ctype": "Text", "aid": "", "rel": [0.5, 0.2]}
    monkeypatch.setattr(desk, "_find_text", lambda *a: None)
    assert desk.find_target(st2, timeout=0.1) is None
