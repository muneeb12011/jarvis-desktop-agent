"""Intelligence overhaul (INTELLIGENCE-2.md): active rules, working context, fast path, learning from failures,
recovery, fast stop, memory expiry and the before/after benchmark. Cases come from the PC log of 2026-11-28."""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from app import constraints, experience, fastpath, standing_prefs, worldstate


@pytest.fixture(autouse=True)
def private(tmp_path, monkeypatch):
    monkeypatch.setattr(constraints, "FILE", tmp_path / "active_rules.json")
    monkeypatch.setattr(experience, "FILE", tmp_path / "experience.json")
    monkeypatch.delenv("JARVIS_BROWSER", raising=False)
    constraints.reset_session()
    worldstate.clear()
    monkeypatch.setattr(worldstate, "WINDOWS", lambda: [])
    yield
    constraints.reset_session()
    worldstate.clear()


T = SimpleNamespace(source="builtin", category="x")


# --- active rules

def test_never_edge_is_enforced_and_kept():
    added = constraints.learn("never open Edge again")
    assert [r.kind for r in added] == ["avoid_app"] and added[0].scope == "always"
    why, rule = constraints.check("open_app", T, {"name": "Microsoft Edge"})
    assert why and rule.value == "edge"
    assert constraints.check("run_powershell", T, {"command": "Start-Process msedge"})[0]
    assert not constraints.check("close_app", T, {"name": "msedge"})[0]  # closing it is fine
    assert not constraints.check("run_powershell", T, {"command": "Stop-Process -Name msedge"})[0]
    assert json.loads(constraints.FILE.read_text())[0]["value"] == "edge"  # survives a restart


def test_task_rule_overrides_the_standing_one_for_that_task_only():
    constraints.learn("never open Edge")
    constraints.learn("Use Edge for this task")
    assert not constraints.check("open_app", T, {"name": "edge"})[0]
    assert not standing_prefs.chrome_only()
    constraints.end_task()
    assert constraints.check("open_app", T, {"name": "edge"})[0]
    assert standing_prefs.chrome_only()


def test_i_told_you_to_use_chrome_becomes_the_browser_rule():
    constraints.learn("Look I told you to use chrome only")
    assert constraints.effective("browser").value == "chrome"
    assert constraints.check("open_app", T, {"name": "firefox"})[0]
    assert "Do all web work in your open Chrome" in constraints.prompt_block()


def test_dont_open_new_windows(monkeypatch):
    constraints.learn("don't open a new window, use the existing chrome")
    assert constraints.check("press_keys", T, {"keys": ["ctrl", "n"]})[0]
    monkeypatch.setattr(worldstate, "WINDOWS", lambda: [SimpleNamespace(hwnd=1, title="Inbox - Google Chrome", name="chrome.exe")])
    assert "already open" in constraints.check("open_app", T, {"name": "chrome"})[0]
    assert not constraints.check("press_keys", T, {"keys": ["ctrl", "t"]})[0]


def test_dont_modify_this_file_and_work_in_this_folder(tmp_path):
    constraints.learn("don't modify notes.txt")
    assert constraints.check("write_file", T, {"path": "desktop/notes.txt", "content": "x"})[0]
    assert not constraints.check("write_file", T, {"path": "desktop/other.txt", "content": "x"})[0]
    work = tmp_path / "Work"
    constraints.add("folder_only", str(work), "session")
    assert constraints.check("make_folder", T, {"path": str(tmp_path / "Elsewhere")})[0]
    assert not constraints.check("make_folder", T, {"path": str(work / "Projects")})[0]


def test_stop_talking_is_a_rule_until_lifted():
    constraints.learn("stop talking")
    assert constraints.effective("quiet")
    constraints.learn("ok you can talk again")
    assert constraints.effective("quiet") is None


def test_rules_can_be_switched_off_and_deleted():
    r = constraints.learn("never open whatsapp")[0]
    assert constraints.set_on(r.id, False)
    assert not constraints.check("open_app", T, {"name": "whatsapp"})[0]
    assert constraints.remove(r.id) and not constraints.all_rules()


def test_ordinary_sentences_make_no_rules():
    for text in ("open chrome", "what's the weather", "search Microsoft 365", "close it"):
        assert constraints.learn(text) == [], text


# --- fast path

@pytest.mark.parametrize("said,tool,args", [
    ("Open Notepad.", "open_app", {"name": "notepad"}),
    ("Set volume to 30.", "set_volume", {"percent": 30}),
    ("Open my Downloads folder.", "open_path", {"path": "downloads"}),
    ("please open a new tab", "chrome_tab", {"action": "new_tab", "text": ""}),
    ("Search Microsoft 365", "chrome_tab", {"action": "new_tab", "text": "Microsoft 365"}),
    ("open a new tab and search m365", "chrome_tab", {"action": "new_tab", "text": "m365"}),
    ("close this tab", "chrome_tab", {"action": "close"}),
    ("go to office.com", "open_url", {"url": "office.com"}),
])
def test_simple_commands_route_without_the_model(said, tool, args):
    plan = fastpath.route(said)
    got = json.loads(json.dumps(plan["steps"]).lower()) if plan else None
    assert got == json.loads(json.dumps([{"tool": tool, "args": args}]).lower()), plan


def test_new_folder_goes_where_we_were_working():
    worldstate.note("folder", r"D:\Clients")
    plan = fastpath.route("Create a new folder called Projects")
    assert plan["steps"][0]["args"]["path"] == r"D:\Clients\Projects"


@pytest.mark.parametrize("said", [
    "open the report from yesterday", "open notepad and write a poem", "search my files for invoice",
    "open word", "can you tell me why chrome keeps opening edge", "",
])
def test_anything_else_goes_to_the_model(said):
    assert fastpath.route(said) is None


def test_fast_path_skips_what_failed_here_before():
    experience.record("open_app", {"name": "notepad"}, False, "Couldn't find an app called 'notepad'.")
    assert fastpath.route("open notepad") is None


# --- learning from failures

def test_one_failure_is_not_a_rule_two_are():
    msg = "Couldn't find an app called 'winword'. It may not be installed."
    experience.record("open_app", {"name": "winword"}, False, msg)
    assert experience.prompt_block(["open_app"]) == ""  # seen once, and this request isn't about Word
    assert "open_app failed 1x" in experience.prompt_block(["open_app"], request="open word")  # but it is now
    experience.record("open_app", {"name": "winword"}, False, msg)
    block = experience.prompt_block(["open_app"])
    assert "open_app failed 2x" in block and "word.new" in block


def test_a_pitfall_that_doesnt_help_is_retired():
    msg = "Couldn't find an app called 'x'."
    for _ in range(2):
        experience.record("open_app", {"name": "x"}, False, msg)
    for _ in range(experience.TRIAL_SHOWS):
        log = experience.RunLog()
        experience.prompt_block(["open_app"], log)
        experience.record("open_app", {"name": "x"}, False, msg, log=log)  # happened anyway
        experience.finish_run(log, {})
    assert experience.public()["pitfalls"][0]["status"] == "not helping"
    assert experience.prompt_block(["open_app"]) == ""


def test_declined_targets_are_not_retried_another_way():
    log = experience.RunLog()
    experience.record("browser_browser_navigate", {"url": "https://docs.new"}, False, "The user declined this action.", log=log)
    assert experience.declined_before(log, "run_powershell", {"command": 'Start-Process chrome "https://docs.new"'})
    assert not experience.declined_before(log, "open_url", {"url": "https://sheets.new"})
    assert experience.public()["pitfalls"] == []  # a "no" is never a pitfall


def test_the_same_failed_call_isnt_repeated_blindly():
    log = experience.RunLog()
    experience.record("open_app", {"name": "winword"}, False, "Couldn't find an app called 'winword'.", log=log)
    assert experience.blind_retry(log, "open_app", {"name": "Word"})
    experience.record("click", {"x": 1, "y": 2}, False, "[contract click: FAILED (nothing changed)]", log=log)
    assert not experience.blind_retry(log, "click", {"x": 1, "y": 2})  # one retry for an execution problem
    experience.record("click", {"x": 1, "y": 2}, False, "[contract click: FAILED (nothing changed)]", log=log)
    assert experience.blind_retry(log, "click", {"x": 1, "y": 2})


def test_secrets_and_paths_are_masked():
    experience.record("run_powershell", {}, False, r"token sk-abcdefghijklmnop123 not found in C:\Users\M\secret.txt")
    ex = experience.public()["pitfalls"][0]["example"]
    assert "sk-" not in ex and "Users" not in ex


def test_learning_can_be_switched_off():
    standing_prefs.set("learning", "off")
    experience.record("open_app", {"name": "x"}, False, "not found")
    assert experience.public()["pitfalls"] == []
    standing_prefs.set("learning", "on")


# --- recovery

def test_failed_step_carries_a_recovery_hint(monkeypatch):
    from app import agent as agent_mod
    from app.tools import ToolResult

    monkeypatch.setattr(worldstate, "WINDOWS", lambda: [SimpleNamespace(hwnd=3, title="New Tab - Google Chrome", name="chrome.exe")])
    call = SimpleNamespace(name="open_url", args={"url": "x"})
    out = agent_mod._with_recovery(call, ToolResult("Opened x [contract open_url: FAILED (browser: blank)]", ok=False))
    assert "[Recovery: execution problem." in out.text and "New Tab - Google Chrome" in out.text
    same = agent_mod._with_recovery(call, ToolResult("The user declined this action.", ok=False))
    assert "Recovery" not in same.text


# --- working context

def test_working_context_follows_the_window(monkeypatch):
    chrome_win = SimpleNamespace(hwnd=9, title="(3) New Tab - Google Chrome", name="chrome.exe")
    other = SimpleNamespace(hwnd=4, title="Other - Google Chrome", name="chrome.exe")
    monkeypatch.setattr(worldstate, "WINDOWS", lambda: [other, chrome_win])
    worldstate.note("window", chrome_win.title, 9, "chrome.exe")
    assert worldstate.browser_window() is chrome_win  # the one we were working in, not just the top one
    assert "(3) New Tab - Google Chrome" in worldstate.prompt_block()


def test_chrome_tab_search_types_into_the_blank_tab(monkeypatch):
    from app import actuator, chrome, winapi

    keys, typed = [], []
    win = SimpleNamespace(hwnd=9, title="New Tab - Google Chrome", name="chrome.exe")
    monkeypatch.setattr(worldstate, "WINDOWS", lambda: [win])
    monkeypatch.setattr(winapi, "focus", lambda h: True)
    monkeypatch.setattr(actuator, "hotkey", lambda k: keys.append("+".join(k)))
    monkeypatch.setattr(actuator, "type_text", lambda t: typed.append(t))
    monkeypatch.setattr(chrome.time, "sleep", lambda s: None)
    out = chrome.tab("new_tab", "Microsoft 365")
    assert "ctrl+t" not in keys and keys[0] == "ctrl+l" and typed == ["Microsoft 365"]
    assert "Searched for Microsoft 365" in out


# --- stop / pause / continue

def test_control_words(monkeypatch):
    from app import main

    monkeypatch.setattr(main, "agent", SimpleNamespace(busy=True))
    assert main._control_word("stop") == "stop"
    assert main._control_word("Zuvo, stop!") == "stop"
    assert main._control_word("ruko") == "stop"
    assert main._control_word("pause") == "pause"
    assert main._control_word("stop opening edge") == ""  # a correction, not a bare stop
    assert main._control_word("continue") == ""  # nothing paused
    main._paused["goal"] = "open office.com"
    assert main._control_word("continue") == "resume"
    main._paused["goal"] = ""
    monkeypatch.setattr(main, "agent", SimpleNamespace(busy=False))
    assert main._control_word("wait") == ""  # an ordinary word when nothing runs


# --- memory expiry

def test_time_bound_memories_expire(tmp_path, monkeypatch):
    from app import memories

    now = 1_000_000.0
    assert memories.expiry_of("I'm in Lahore this week", now) == now + 7 * 86400
    assert memories.expiry_of("My sister is called Sara", now) == 0.0


# --- the benchmark

def test_benchmark_after_beats_before():
    from app import intel_bench

    res = intel_bench.run_isolated()
    before, after = res["before"], res["after"]
    assert before and after, res
    assert after["overall"] > before["overall"]
    assert after["instruction_following"] == 1.0 and after["honesty"] == 1.0 and after["fast_simple"] == 1.0
    assert after["repeated_mistakes"] <= before["repeated_mistakes"]
    failed = [s for s in res["after_scenarios"] if not s["passed"]]
    assert not failed, failed
