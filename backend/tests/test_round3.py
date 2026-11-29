"""Round 3 (STEERING.md): the LinkedIn session log of 2026-11-28. Messages steer a running task instead of
stopping it, Nova ignores her own voice, the HUD steps aside for clicks, destructive and repeated clicks are refused,
the Send button is found, tricks are learned per site, people lists are ranked, the phone offers only real Wi-Fi
addresses and a trust page."""

from __future__ import annotations

import asyncio
import time
from types import SimpleNamespace

import pytest

from app import agent as agent_mod
from app import config, db, echo, experience, memory, peoplelist, uia, worldstate
from app.providers import AssistantTurn, ToolCall


@pytest.fixture(autouse=True)
def private(tmp_path, monkeypatch):
    monkeypatch.setattr(memory, "DB_PATH", tmp_path / "m.db")
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "a.db")
    monkeypatch.setattr(experience, "FILE", tmp_path / "experience.json")
    monkeypatch.setattr(config, "CONFIRM_LEVEL", "normal")
    worldstate.clear()
    monkeypatch.setattr(worldstate, "WINDOWS", lambda: [])
    echo.clear()
    yield
    worldstate.clear()
    echo.clear()


class SlowBrain:
    """The first answer takes a while (a model thinking); the rest come at once."""

    def __init__(self, turns, delay=0.6):
        self.turns, self.delay, self.seen = list(turns), delay, []
        self.current = SimpleNamespace(supports_vision=True)

    def complete(self, system, messages, tools):
        self.seen.append([dict(m) for m in messages])
        turn = self.turns.pop(0)
        if len(self.seen) == 1:
            time.sleep(self.delay)
        return turn

    def status(self):
        return []


async def _thinking(a, timeout=20.0):
    """Wait until the model is really being asked (on the PC, setup before the first call took over 0.15 s,
    so a fixed sleep let the message land before the first call and the test read the wrong turn)."""
    end = time.monotonic() + timeout
    while not a.brain.seen and time.monotonic() < end:
        await asyncio.sleep(0.01)
    assert a.brain.seen, "the model was never asked"


def _agent(turns, events, delay=1.5):
    async def emit(e):
        events.append(e)

    return agent_mod.Agent(emit, brain=SlowBrain(turns, delay))


# --- steering, not stopping

def test_a_message_while_working_steers_the_task_without_stopping_it():
    events = []

    async def go():
        a = _agent([AssistantTurn("(discarded: thought before the message)", provider="fake"),
                    AssistantTurn("Okay, I closed it and I'm scrolling on.", provider="fake")], events)
        await a.submit("find recruiters on my connections page")
        await _thinking(a)
        assert a.steer("don't message her, close it")
        await a.task
        return a

    a = asyncio.run(go())
    replies = [e for e in events if e["type"] == "reply"]
    assert [r["text"] for r in replies] == ["Okay, I closed it and I'm scrolling on."]
    assert replies[0]["status"] == "completed"
    assert not any("Stopped" in str(e.get("text", "")) for e in events)
    assert any("don't message her, close it" in m.get("text", "") for m in a.brain.seen[-1] if m["role"] == "user")
    assert "close it" in a.current_goal


def test_a_new_request_replaces_the_old_one_without_a_stopped_reply():
    events = []

    async def go():
        a = _agent([AssistantTurn("old", provider="fake"), AssistantTurn("New one done.", provider="fake")], events)
        await a.submit("first thing")
        await _thinking(a)
        await a.submit("second thing")
        await a.task
        await asyncio.sleep(1.6)

    asyncio.run(go())
    texts = [e["text"] for e in events if e["type"] == "reply"]
    assert "New one done." in texts and not any(t.startswith("Stopped") for t in texts)


def test_steer_needs_a_running_task():
    a = agent_mod.Agent(lambda e: None, brain=SlowBrain([]))
    assert a.steer("hello") is False


def test_stop_control_words_from_the_log(monkeypatch):
    from app import main

    monkeypatch.setattr(main, "agent", SimpleNamespace(busy=True))
    assert main._control_word("Hey Zuvo, stop the task.") == "stop"
    assert main._control_word("stop it now please") == "stop"
    assert main._control_word("No, Zuvo, don't stop. Don't stop. I'm not saying you to stop.") == ""
    assert main._control_word("Zuvo, don't message her. Close it.") == ""


def test_phone_message_while_busy_goes_to_steer(monkeypatch):
    from app import main

    got, sent = [], []

    class Busy:
        busy, last_reply, history, run_actions = True, "", [], []

        def steer(self, text):
            got.append(text)
            return True

        async def submit(self, *a, **k):  # must not be called
            raise AssertionError("submit while busy")

    async def send(ws, payload):
        sent.append(payload)

    monkeypatch.setattr(main, "agent", Busy())
    monkeypatch.setattr(main.hub, "send", send)
    asyncio.run(main._handle_user_text(None, "Yes, close the new message option and scroll down", False))
    assert got == ["Yes, close the new message option and scroll down"]


# --- Nova's own voice

def test_own_voice_is_an_echo_and_real_speech_is_not():
    echo.note("I'll close the message box and then scroll down to find recruiters for you.")
    assert echo.is_echo("close the message box and then scroll down")
    assert echo.is_echo("scroll down to find recruiters for you")
    assert not echo.is_echo("open notepad and type hello")
    assert not echo.is_echo("no don't message her")
    echo.note("Okay, stopping here.", now=time.time())
    assert echo.is_echo("stopping")


def test_old_words_are_not_an_echo():
    echo.note("I opened LinkedIn for you", now=time.time() - 60)
    assert not echo.is_echo("I opened LinkedIn for you")


def test_spoken_replies_are_noted_from_what_is_sent():
    echo.note_payload({"type": "reply", "text": "Your message to Volodymyr is sent.", "speak": True})
    echo.note_payload({"type": "reply", "text": "Shown only, not spoken.", "speak": False})
    assert echo.is_echo("your message to Volodymyr is sent")
    assert not echo.is_echo("shown only not spoken")


# --- clicks

def test_the_hud_steps_to_the_farthest_corner():
    from app import grounding

    hud = (1500, 600, 1900, 1060)  # bottom right of a 1920x1080 screen
    spot = grounding.aside_spot(hud, (1700, 1000), (0, 0, 1920, 1040))
    assert spot == (16, 16)
    assert grounding.aside_spot((0, 0, 1900, 1000), (50, 50), (0, 0, 1920, 1040)) is None  # too big: minimize


def test_destructive_buttons_need_the_users_words():
    from app.tools import screen

    assert "Not clicked" in screen.destructive_refusal("Remove connection", "find recruiters and message them")
    assert screen.destructive_refusal("Remove connection", "remove my connection with Ali") == ""
    assert screen.destructive_refusal("Send", "message them") == ""
    assert "Not clicked" in screen.destructive_refusal("Unfollow Ana", "scroll down")
    assert "Not clicked" in screen.destructive_refusal("Sign out", "close the tab")


def test_the_same_spot_isnt_clicked_a_third_time():
    from app.tools import screen

    screen.STATE["clicks"] = [(772.0, 283.0), (771.0, 282.0)]
    assert "Not clicked" in screen.repeat_refusal(772, 283)
    assert screen.repeat_refusal(400, 500) == ""
    screen.STATE["clicks"] = []


def test_busy_pages_keep_the_send_button_numbered():
    found = [uia.Element(i + 1, f"Hyperlink {i}", "Hyperlink", (0, i, 10, i + 5)) for i in range(250)]
    found.insert(120, uia.Element(0, "Send", "Button", (700, 680, 760, 700)))
    found.insert(60, uia.Element(0, "Search your connections", "Edit", (10, 10, 300, 30)))
    kept = uia.prioritise(found, 110)
    names = [e.name for e in kept]
    assert len(kept) == 110 and "Send" in names and "Search your connections" in names
    assert [e.id for e in kept] == list(range(1, 111))
    assert names[-1] == "Hyperlink 249"  # the end of the page (pop-ups) stays


# --- tricks per site

def test_site_names():
    assert experience.site_key("https://www.linkedin.com/mynetwork/invite-connect/connections/") == "linkedin"
    assert experience.site_key("Connections | LinkedIn - Google Chrome") == "linkedin"
    assert experience.site_key("(18) Feed | LinkedIn - Google Chrome") == "linkedin"
    assert experience.site_key("mail.google.com") == "google"
    assert experience.site_key("New Tab - Google Chrome") == ""


def test_what_worked_is_described_from_the_steps():
    steps = [("click", {"x": 735, "y": 685}, False, "Not clicked: on Zuvo's own window"),
             ("press_keys", {"keys": ["tab", "tab", "tab", "tab", "tab", "enter"]}, True, "Pressed tab+...+enter."),
             ("scroll", {"amount": -5}, True, "Scrolled -5.")]
    assert experience.describe_steps(steps) == "press tab+tab+tab+tab+tab+enter"


def test_a_trick_is_kept_and_shown_on_that_site(monkeypatch):
    t = experience.note_trick("linkedin", "what worked: press tab+tab+tab+tab+tab+enter", source="you")
    assert t and t["site"] == "linkedin"
    monkeypatch.setattr(experience, "current_site", lambda: "linkedin")
    block = experience.prompt_block([], None, "message the recruiters")
    assert "On linkedin: what worked: press tab" in block and "you taught me" in block
    monkeypatch.setattr(experience, "current_site", lambda: "gmail")
    assert "linkedin" not in experience.prompt_block([], None, "write an email")
    assert experience.note_trick("linkedin", "password is hunter2 then enter") is None  # never a secret
    assert any(x["id"] == t["id"] for x in experience.public()["tricks"])
    assert experience.set_status(t["id"], "off") and not experience.tricks_for("linkedin")
    assert experience.forget(t["id"]) == 1


# --- people on a list page

def _linkedin_rows():
    rows = [("Volodymyr Proskurovskyi", "Founder | Creative Production & Operations at a SaaS startup"),
            ("Stefhanie Cristina", "Analista de Gente e Gestão Pleno | Tech Recruiter"),
            ("Anatolii Liubich", "Growth Marketing Specialist | QA Engineer"),
            ("Hadeer Ashraf", "No agency in B2B SaaS makes this offer"),
            ("Maria Lopez", "Pastry chef at Dulce")]
    nodes = []
    for i, (name, headline) in enumerate(rows):
        y = 200 + i * 120
        nodes += [("ListItem", "", (300, y, 1000, y + 110)),
                  ("Hyperlink", name, (420, y + 10, 600, y + 30)),
                  ("Text", "Member’s occupation", (420, y + 35, 500, y + 50)),
                  ("Text", headline, (420, y + 35, 900, y + 55)),
                  ("Text", "Connected on November 2, 2026", (420, y + 60, 700, y + 75)),
                  ("Hyperlink", f"Send a message to {name}", (850, y + 30, 940, y + 60)),
                  ("Button", f"More actions for {name}", (950, y + 30, 990, y + 60))]
    return nodes


def test_people_are_read_with_their_headlines():
    people = peoplelist.parse(_linkedin_rows())
    assert [p.name for p in people][:2] == ["Volodymyr Proskurovskyi", "Stefhanie Cristina"]
    v = people[0]
    assert v.headline.startswith("Founder") and v.anchor == "Send a message to Volodymyr Proskurovskyi"


def test_recruiters_and_founders_in_it_rank_first():
    people = peoplelist.parse(_linkedin_rows())
    want = "recruiters and founders in IT"
    ranked = sorted(people, key=lambda p: -peoplelist.score(p.headline, want)[0])
    top = [p.name for p in ranked[:2]]
    assert set(top) == {"Volodymyr Proskurovskyi", "Stefhanie Cristina"}
    assert peoplelist.score("Pastry chef at Dulce", want)[0] == 0


# --- phone

def test_only_the_real_wifi_address_is_offered():
    from app import mobile

    found = [{"ip": "172.20.48.1", "kind": "lan", "iface": "vEthernet (WSL)"},
             {"ip": "172.17.0.1", "kind": "lan", "iface": "docker0"},
             {"ip": "192.168.1.23", "kind": "lan", "iface": "Wi-Fi"},
             {"ip": "100.101.1.2", "kind": "tailscale", "iface": "Tailscale"}]
    out = mobile.pick_lan(found, "192.168.1.23")
    assert [a["ip"] for a in out] == ["192.168.1.23", "100.101.1.2"]
    # A 172.x that really is the Wi-Fi (some offices) stays when it's the only one.
    only = mobile.pick_lan([{"ip": "172.16.5.9", "kind": "lan", "iface": "Ethernet"}], "172.16.5.9")
    assert [a["ip"] for a in only] == ["172.16.5.9"]


def test_trust_page_explains_and_links(monkeypatch):
    from app import mobile, phone_tls

    monkeypatch.setattr(mobile, "GATEWAY", SimpleNamespace(tls_running=True, tls_port=8788))
    monkeypatch.setattr(phone_tls, "fingerprint", lambda: "AB:CD")
    req = SimpleNamespace(headers={"host": "192.168.1.23:8787"})
    body = mobile.trust_page(req).body.decode()
    assert "https://192.168.1.23:8788/" in body and "/zuvo-ca.crt" in body and "AB:CD" in body
    assert "CA certificate" in body


def test_live_pc_list_problems_are_fixed():
    # From the live test on the PC (2026-11-29): the name repeated in the headline, a VP tagged founder, a page.
    nodes = [("ListItem", "", (0, 100, 1000, 200)),
             ("Hyperlink", "Zeeshan Khakwani Technical Recruiter at Systems Ltd", (10, 110, 600, 140)),
             ("Hyperlink", "Send a message to Zeeshan Khakwani", (800, 120, 900, 150)),
             ("ListItem", "", (0, 200, 1000, 300)),
             ("Hyperlink", "Send a message to PromptLab Hub", (800, 220, 900, 250))]
    people = peoplelist.parse(nodes)
    assert [p.name for p in people] == ["Zeeshan Khakwani"]
    assert people[0].headline == "Technical Recruiter at Systems Ltd"
    assert peoplelist.score(people[0].headline, "recruiters in IT")[0] == 90
    assert "founder" not in peoplelist.score("Vice President of Technology @ Z.ro Bank", "founders in IT")[1]
