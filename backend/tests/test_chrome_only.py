"""Chrome-only preference, clean replies, noise gating and Office lookup (CHROME-ONLY.md). Fixes from the PC log of
2026-11-28: the separate Playwright browser and Edge kept opening, leaked thinking and Chinese replies, misheard
words stopped tasks, "Done" next to "(Not done...)", and Word/Excel weren't found."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from app import chrome, contracts, reply_clean, speechcheck, standing_prefs


@pytest.fixture(autouse=True)
def prefs(tmp_path, monkeypatch):
    monkeypatch.setattr(standing_prefs, "FILE", tmp_path / "standing_prefs.json")
    monkeypatch.delenv("JARVIS_BROWSER", raising=False)
    monkeypatch.delenv("JARVIS_REPLY_LANGUAGE", raising=False)
    monkeypatch.delenv("JARVIS_CHROME_PROFILE", raising=False)
    yield


# --- the preference, from the user's own words

@pytest.mark.parametrize("said", [
    "Dont ever use now this browser only do work on chrome",
    "Look i said you strictly too use chrome",
    "I expect you to work on the existing Chrome open on the screen right now.",
    "why tf u again opened that e browser i said use chrome",
    "never open edge again",
])
def test_chrome_words_set_the_preference(said):
    standing_prefs.set("browser", "any")
    notes = standing_prefs.learn(said)
    assert standing_prefs.chrome_only(), said
    assert notes


def test_chrome_only_is_the_default_and_env_can_turn_it_off(monkeypatch):
    assert standing_prefs.chrome_only()
    monkeypatch.setenv("JARVIS_BROWSER", "any")
    assert not standing_prefs.chrome_only()


def test_talk_in_english_is_remembered():
    standing_prefs.learn("Talk in English with me also now open word file new one")
    assert standing_prefs.english_only()
    from app import languages

    assert "only in English" in languages.rules(False)
    standing_prefs.learn("urdu mein baat karo")
    assert not standing_prefs.english_only()


def test_profile_name_is_remembered():
    standing_prefs.learn("Open the muneeb chrome")
    assert standing_prefs.get("chrome_profile") == "muneeb"
    assert not standing_prefs.learn("open the existing chrome") or standing_prefs.get("chrome_profile") == "muneeb"


# --- blocking

def _tool(source="builtin", category="web"):
    return SimpleNamespace(source=source, category=category)


def test_playwright_tools_are_refused_and_hidden():
    t = _tool("mcp:browser", "mcp:browser")
    assert "separate browser" in chrome.blocked("browser_browser_navigate", t, {"url": "https://docs.new"})
    assert chrome.is_playwright_tool("browser_browser_tabs", t)
    assert not chrome.is_playwright_tool("open_url", _tool())


def test_edge_is_refused_but_closing_it_is_fine():
    assert chrome.blocked("open_app", _tool(), {"name": "Microsoft Edge"})
    assert chrome.blocked("run_powershell", _tool(), {"command": "Start-Process msedge https://office.com"})
    assert chrome.blocked("run_powershell", _tool(), {"command": 'Start-Process "https://sheets.new"'})
    assert not chrome.blocked("run_powershell", _tool(), {"command": "Stop-Process -Name msedge -Force"})
    assert not chrome.blocked("run_powershell", _tool(), {"command": 'Start-Process chrome "https://sheets.new"'})
    assert not chrome.blocked("open_app", _tool(), {"name": "chrome"})


def test_nothing_is_blocked_when_the_user_allows_any_browser():
    standing_prefs.set("browser", "any")
    assert not chrome.blocked("browser_browser_navigate", _tool("mcp:browser"), {})
    assert chrome.prompt_rule() == ""


def test_prompt_carries_the_rule():
    from app import prompts

    text = prompts.system_prompt(False, "open excel")
    assert "own Chrome window" in text and "never open Edge" in text


def test_agent_does_not_offer_playwright_tools(monkeypatch):
    from app import agent as agent_mod

    tools = {"open_url": SimpleNamespace(source="builtin", category="web", ui_thread=False),
             "browser_browser_navigate": SimpleNamespace(source="mcp:browser", category="mcp:browser", ui_thread=False)}
    seen = {}
    monkeypatch.setattr(agent_mod.toolsets, "select", lambda t, *a, **k: seen.setdefault("names", sorted(t)) or [])
    fake = SimpleNamespace(tools=tools, enabled_groups=set(), allow_gui=True)
    agent_mod.Agent._current_specs(fake)
    assert seen["names"] == ["open_url"]


# --- opening in the user's Chrome

class _Win(SimpleNamespace):
    pass


def test_open_url_types_into_the_blank_new_tab(monkeypatch):
    typed = []
    monkeypatch.setattr(chrome, "WINDOWS", lambda: [_Win(hwnd=1, title="(3) New Tab - Google Chrome", name="chrome.exe")])
    monkeypatch.setattr(chrome, "_type_into_blank_tab", lambda w, u: typed.append(u) or True)
    out = chrome.open_url("https://www.office.com")
    assert typed == ["https://www.office.com"] and "new tab" in out.lower()


def test_open_url_adds_a_tab_to_the_open_chrome(monkeypatch):
    launched = []
    monkeypatch.setattr(chrome, "WINDOWS", lambda: [_Win(hwnd=1, title="Inbox - Gmail - Google Chrome", name="chrome.exe")])
    monkeypatch.setattr(chrome, "chrome_exe", lambda: r"C:\Chrome\chrome.exe")
    monkeypatch.setattr(chrome, "LAUNCH", lambda args: launched.append(args))
    import app.winapi as winapi

    monkeypatch.setattr(winapi, "focus", lambda h: True)
    out = chrome.open_url("https://sheets.new")
    assert launched == [[r"C:\Chrome\chrome.exe", "https://sheets.new"]]
    assert "open Chrome" in out


def test_open_url_tool_uses_chrome(monkeypatch):
    from app.tools import web

    calls = []
    monkeypatch.setattr(chrome, "open_url", lambda u: calls.append(u) or f"Opened {u} in your Chrome.")
    web.open_url(r"C:\Users\USER\Downloads\pythonguide.pdf")
    web.open_url("sheets.new")
    assert calls == ["file:///C:/Users/USER/Downloads/pythonguide.pdf", "https://sheets.new"]


def test_chrome_scope_allows_open_url():
    from app import capabilities

    cap = capabilities.derive("only use chrome and open office.com")
    tool = SimpleNamespace(source="builtin", category="web", mutates=True, ui_thread=False)
    assert capabilities._scope_check(cap.cap if hasattr(cap, "cap") else cap, "open_url", tool,
                                     {"url": "https://office.com"}, False) == ""


# --- contracts

def test_file_url_contract_reads_the_title_not_the_host(monkeypatch):
    monkeypatch.setattr(contracts, "WINDOW", lambda: "pythonguide.pdf - Google Chrome")
    ctx = contracts.Context(tool="open_url", args={"url": "file:///C:/Users/USER/Downloads/pythonguide.pdf"}, goal="")
    ev = contracts._url_post(ctx, {}, SimpleNamespace(ok=True, text="Opened"))
    assert ev.status == contracts.MET


def test_done_claims_are_replaced_not_contradicted():
    assert contracts.claims_done("Done, Muneeb. I've opened the PDF in Chrome for you.")
    assert contracts.claims_done("CSV file Chrome mein khol di hai, Muneeb.")
    assert not contracts.claims_done("I couldn't open it, sorry.")


# --- clean replies

def test_leaked_thinking_is_dropped():
    leaked = ("吉thought\nThe user has a Chrome window open with many tabs.\n\nPlan:\n1. Click the address bar [6].\n"
              "2. Type docs.new and press Enter.I see the Chrome window now, Muneeb. I'll use this tab.")
    assert reply_clean.clean(leaked) == "I see the Chrome window now, Muneeb. I'll use this tab."


def test_stray_tokens_and_foreign_replies():
    assert reply_clean.clean_narration("श्रेष्ठ") == ""
    assert reply_clean.wrong_language("下一步，我会直接在你的这个 Chrome 窗口里操作。你想要我帮你搜索什么？")
    assert not reply_clean.wrong_language("ہاں جی، ہو گیا۔ Chrome کھل گیا ہے۔")
    assert not reply_clean.wrong_language("Naya tab khol diya hai, Muneeb.")
    assert reply_clean.clean("Done. Opened it.") == "Done. Opened it."


# --- hearing

@pytest.mark.parametrize("heard", [
    "Glóðist ef, Zuvo.",
    "I'm alone, alone, who is the sun, who is the sun, who is the sun.",
    "下一步",
])
def test_noise_is_not_a_request(heard):
    assert speechcheck.looks_like_noise(heard)


@pytest.mark.parametrize("heard", ["Open the new tab", "Close it. Close the Microsoft Edge.", "stop", "folder bana do"])
def test_real_requests_pass(heard):
    assert not speechcheck.looks_like_noise(heard)


def test_only_stops_and_corrections_interrupt_a_running_task():
    from app import main

    assert main._interrupts("stop")
    assert main._interrupts("no, not Edge")
    assert not main._interrupts("I'm here with you")
    assert not main._interrupts("Of the step Zuvo?")


# --- Office lookup

def test_winword_is_treated_as_word_and_points_to_word_new(monkeypatch):
    from app.tools import system

    monkeypatch.setattr(system, "IS_WINDOWS", True)
    monkeypatch.setattr(system, "_app_path", lambda exe: None)
    monkeypatch.setattr(system, "_start_menu_shortcuts", lambda: {})
    monkeypatch.setattr(system, "_start_apps", lambda: [])
    monkeypatch.setattr(system, "startfile", lambda t: (_ for _ in ()).throw(OSError("nope")))
    monkeypatch.setattr(system.shutil, "which", lambda n: None)
    out = system.open_app("winword")
    assert "word.new" in out.text and not out.ok


def test_installed_office_is_found_by_app_paths(monkeypatch):
    from app.tools import system

    launched = []
    monkeypatch.setattr(system, "IS_WINDOWS", True)
    monkeypatch.setattr(system, "_app_path", lambda exe: rf"C:\Office\{exe}")
    monkeypatch.setattr(system.subprocess, "Popen", lambda a, **k: launched.append(a))
    assert system.open_app("Excel") == "Launched Excel."
    assert launched == [[r"C:\Office\EXCEL.EXE"]]
