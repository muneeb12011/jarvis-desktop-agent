"""Background mode (BACKGROUND.md): no mouse when it can be avoided, polite borrowing when not, own Chrome window."""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from app import actuator, background, bgchrome, config, guard, policy_engine, settings, toolsets
from app.tools import bg_web


@pytest.fixture
def bg_on(monkeypatch):
    monkeypatch.setattr(config, "BACKGROUND_MODE", "on", raising=False)
    background._said.clear()
    yield


def test_off_by_default_and_nothing_changes(monkeypatch):
    monkeypatch.setattr(config, "BACKGROUND_MODE", "off", raising=False)
    assert not background.on()
    assert background.press((0, 0, 10, 10), "OK", "Button") == ""
    assert background.fill((0, 0, 10, 10), "Name", "x") is False
    assert background.prompt_rule() == ""
    assert "Background mode is off" in bg_web.web_open("example.com").text
    assert "bgweb" not in toolsets.keyword_groups("open youtube", {"bgweb"})


def test_on_adds_web_tools_and_prompt_rule(bg_on):
    assert "bgweb" in toolsets.keyword_groups("open youtube", {"bgweb"})
    assert "web_open" in background.prompt_rule()


def test_setting_switch_validated(monkeypatch):
    saved = {}
    monkeypatch.setattr(settings, "_stored", lambda: dict(saved))
    monkeypatch.setattr(settings.memory, "kv_set", lambda k, v: saved.update(json.loads(v)), raising=False)
    monkeypatch.setattr(config, "BACKGROUND_MODE", "off", raising=False)
    settings.update({"background_mode": "maybe"})
    assert config.BACKGROUND_MODE == "off"
    settings.update({"background_mode": "on"})
    assert config.BACKGROUND_MODE == "on"
    assert settings.current()["background_mode"] == "on"
    monkeypatch.setattr(config, "BACKGROUND_MODE", "off", raising=False)


def test_wait_for_idle_waits_for_a_pause_and_says_so(bg_on, monkeypatch):
    said = []
    monkeypatch.setattr(background, "NOTIFY", said.append)
    background._borrow.update(at=0.0, ours=None, pos=None)
    seq = iter([0.1, 0.2, 0.3, 2.0])
    assert background.wait_for_idle(idle_fn=lambda: next(seq), sleep=lambda s: None)
    assert said and "need your screen" in said[0]


def test_wait_for_idle_stop_ends_it(bg_on, monkeypatch):
    monkeypatch.setattr(background, "STOPPED", lambda: True)
    background._borrow.update(at=0.0, ours=None)
    assert background.wait_for_idle(idle_fn=lambda: 0.0, sleep=lambda s: None) is False
    monkeypatch.setattr(background, "STOPPED", None)


def test_own_input_is_not_counted_as_yours(bg_on, monkeypatch):
    import time

    background._borrow.update(at=time.monotonic() - 0.3, ours=None)
    monkeypatch.setattr(background, "_cursor", lambda: (5, 5))
    assert background._user_idle(1.5, lambda: 0.3)  # the last input was Zuvo's own
    assert not background._user_idle(1.5, lambda: 0.0)  # something newer: that was you


def test_user_moved_and_cursor_given_back(bg_on, monkeypatch):
    moved = {"at": (100, 100)}
    monkeypatch.setattr(background, "_cursor", lambda: moved["at"])
    background._borrow.update(ours=(100, 100))
    assert not background.user_moved()
    moved["at"] = (300, 120)
    assert background.user_moved()


def test_actuator_borrows_only_when_on(monkeypatch):
    calls = []
    monkeypatch.setattr(background, "before_input", lambda: calls.append("before"))
    monkeypatch.setattr(background, "after_input", lambda: calls.append("after"))
    monkeypatch.setattr(background, "give_back", lambda: calls.append("back"))
    monkeypatch.setattr(actuator, "_place", lambda x, y, c, k: (x, y))
    gui = SimpleNamespace(moveTo=lambda *a, **k: calls.append("move"), click=lambda *a, **k: calls.append("click"),
                          press=lambda *a: calls.append("key"), FailSafeException=RuntimeError)
    monkeypatch.setattr(actuator, "pg", lambda: gui)
    actuator.click(10, 10)
    assert calls == ["before", "move", "click", "after", "back"]
    calls.clear()
    actuator.hotkey(["enter"])
    assert calls == ["before", "key", "after"]  # keys don't move the mouse, nothing to give back


def test_click_element_uses_ui_automation_first(bg_on, monkeypatch):
    from app.tools import screen

    el = SimpleNamespace(id=3, name="Save draft", control_type="Button", rect=(10, 10, 60, 30), aid="")
    monkeypatch.setitem(screen.STATE, "elements", [el])
    monkeypatch.setattr(screen.background, "press", lambda *a: "invoke")
    monkeypatch.setattr(screen, "_observe", lambda text: SimpleNamespace(text=text, ok=True))
    monkeypatch.setattr(screen.actuator, "click", lambda *a, **k: pytest.fail("the mouse was used"))
    assert "without the mouse" in screen.click_element(3).text


def test_type_text_fills_without_keyboard_but_not_for_sends(bg_on, monkeypatch):
    from app.tools import screen

    el = SimpleNamespace(id=2, name="Subject", control_type="Edit", rect=(10, 10, 200, 30), aid="")
    monkeypatch.setitem(screen.STATE, "elements", [el])
    monkeypatch.setattr(screen.background, "fill", lambda *a: True)
    monkeypatch.setattr(screen, "_observe", lambda text: SimpleNamespace(text=text, ok=True))
    monkeypatch.setattr(screen.actuator, "type_text", lambda *a: pytest.fail("typed for real"))
    assert "without the keyboard" in screen.type_text("Hello", element_id=2).text


# ------------------------------------------------------------------ Zuvo's Chrome window (protocol mocked)


class _FakeWS:
    def __init__(self, log, values):
        self.log, self.values, self.out = log, values, []

    def send(self, data):
        msg = json.loads(data)
        self.log.append(msg["method"])
        value = None
        if msg["method"] == "Runtime.evaluate":
            exp = msg["params"]["expression"]
            value = next((v for k, v in self.values.items() if k in exp), "complete")
        self.out.append(json.dumps({"id": msg["id"], "result": {"result": {"value": value}, "windowId": 1}}))

    def recv(self, timeout=None):
        return self.out.pop(0)

    def close(self):
        pass


@pytest.fixture
def fake_chrome(monkeypatch):
    log: list = []
    values = {
        "location.href})": json.dumps({"t": "Example", "u": "https://example.com/"}),
        "data-zuvo-id]').forEach": json.dumps({"t": "Inbox", "u": "https://mail.example.com/", "text": "Hello",
                                               "controls": ['[1] button "Send"', '[2] textbox "Message"']}),
        "scrollIntoView": json.dumps({"x": 5, "y": 6, "label": "Send", "tag": "button", "edit": False}),
    }
    monkeypatch.setattr(bgchrome, "start", lambda: 9222)
    monkeypatch.setattr(bgchrome, "HTTP", lambda m, u: [{"type": "page", "id": "A", "webSocketDebuggerUrl": "ws://x"}])
    monkeypatch.setattr(bgchrome, "CONNECT", lambda url: _FakeWS(log, values))
    monkeypatch.setattr(bgchrome.time, "sleep", lambda s: None)
    bgchrome._state.update(target="", sent=[], title="", url="")
    return log


def test_open_read_click_type_go_to_the_page_only(bg_on, fake_chrome):
    assert "example.com" in bg_web.web_open("example.com").text
    assert "Page.navigate" in fake_chrome
    page = bg_web.web_read().text
    assert "[1] button" in page and "Inbox" in page
    fake_chrome.clear()
    bg_web.web_click("1")
    assert fake_chrome.count("Input.dispatchMouseEvent") == 3  # protocol events, not the real mouse
    fake_chrome.clear()
    bg_web.web_type("2", "hi there", press_enter=True)
    assert "Input.insertText" in fake_chrome and "Input.dispatchKeyEvent" in fake_chrome


def test_only_web_pages_open():
    with pytest.raises(bgchrome.WebError):
        bgchrome._url("file:///C:/Users/me/secrets.txt")
    assert bgchrome._url("weather lahore").startswith("https://www.google.com/search?q=")
    assert bgchrome._url("github.com/x") == "https://github.com/x"


def test_destructive_buttons_refused(bg_on, fake_chrome, monkeypatch):
    monkeypatch.setattr(bgchrome, "label_of", lambda t: "Delete account")
    r = bg_web.web_click("Delete account")
    assert not r.ok and "Input.dispatchMouseEvent" not in fake_chrome


def _tool(name):
    return SimpleNamespace(name=name, mutates=True, source="builtin", confirm=None, ui_thread=False)


def test_web_sends_always_ask_with_the_exact_text(bg_on, monkeypatch):
    from app import capabilities

    monkeypatch.setattr(config, "POLICY_ENGINE", True, raising=False)
    cap = capabilities.derive("message Sara on LinkedIn that I'll see her at 5")
    bgchrome._state.update(sent=[], title="Sara Khan | LinkedIn", url="https://www.linkedin.com/messaging/")
    d = policy_engine.decide(_tool("web_type"), {"target": "2", "text": "Thanks, see you at 5", "press_enter": True},
                             None, taint=guard.Taint(), ledger=None, cap=cap)
    assert d.action == policy_engine.APPROVE and "Thanks, see you at 5" in str(d.reason) and d.klass == "send"
    bgchrome.remember_sent("Thanks, see you at 5")
    d = policy_engine.decide(_tool("web_type"), {"target": "2", "text": "Thanks, see you at 5", "press_enter": True},
                             None, taint=guard.Taint(), ledger=None, cap=cap)
    assert d.rule == "web.duplicate"
    monkeypatch.setattr(bgchrome, "label_of", lambda t: "Send")
    d = policy_engine.decide(_tool("web_click"), {"target": "7"}, None, taint=guard.Taint(), ledger=None, cap=cap)
    assert d.action == policy_engine.APPROVE and "Send" in str(d.reason)
    d = policy_engine.decide(_tool("web_type"), {"target": "q", "text": "weather"}, None, taint=guard.Taint(), ledger=None, cap=cap)
    assert d.action == policy_engine.ALLOW


def test_page_text_is_outside_content_and_files_protected():
    assert "web_read" in guard.UNTRUSTED_TOOLS
    assert {"background.py", "bgchrome.py", "bg_web.py"} <= policy_engine.SAFETY_FILES
