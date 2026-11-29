"""Round 4 (2026-11-29): problems the live PC test found. Message drafts are checked in code, a refused click
isn't reported as a failed step, the people list reads Chrome (never the app in front), and a damaged trace file
is closed before it is moved aside."""

from __future__ import annotations

import asyncio
import sqlite3
from types import SimpleNamespace

import pytest

from app import agent as agent_mod
from app import config, contracts, db, experience, memory, msgcheck, worldstate
from app.providers import AssistantTurn

# The three drafts Zuvo wrote on the PC (2026-11-29): every one ends with a "connect" line and none asks anything.
PC_REPLY = """Here are 3 personal message drafts:
1. Volodymyr Proskurovskyi (Founder | Creative Production & Operations) — "Hi Volodymyr, noticed you're leading \
creative production and operations as a founder. I build high-performance TypeScript/Node.js systems and AI \
architectures—let's connect if you ever need senior engineering depth for your projects."
2. Abhijit Nayak (Director) — "Hi Abhijit, saw your work leading Agentic AI initiatives and Google AI practices. \
I specialize in senior-level TypeScript, Node.js, and systems architecture. Would love to stay connected as you \
scale advanced AI solutions."
3. Azamat Juranbayev (AI Engineer) — "Hi Azamat, great to see your work on LLM agents and automation. I focus on \
scalable backend architecture and full-stack systems—always great to connect with fellow builders in the AI space."
"""

GOOD_REPLY = """1. "Hi Zeeshan, you recruit technical people for Systems Ltd. I've built Node.js and TypeScript \
backends for six years. Are you hiring senior backend engineers this quarter?"
2. "Hi Sara, as founder of PromptLab you're shipping LLM tools fast. I build agent backends that hold up in \
production. Would a part-time senior engineer help your team right now?"
"""


def test_the_pc_drafts_are_caught():
    issues = msgcheck.review(PC_REPLY)
    assert "draft 1" in issues and "draft 2" in issues and "draft 3" in issues
    assert "let's connect" in issues.lower() and "stay connected" in issues.lower()
    assert "no clear question" in issues


def test_good_drafts_pass():
    assert msgcheck.drafts(GOOD_REPLY) and msgcheck.review(GOOD_REPLY) == ""


def test_same_opening_twice_is_caught():
    text = ('"Hi A, saw your work at X on payments. I build Node.js APIs. Are you hiring?" '
            '"Hi B, saw your work at Y on search. I build Node.js APIs. Are you hiring?"')
    assert "open the same way" in msgcheck.review(text)


def test_a_reply_without_drafts_is_left_alone():
    assert msgcheck.review("I opened Notepad.") == ""
    assert msgcheck.review('The button says "Send".') == ""


def test_a_question_then_a_connect_line_is_caught():
    p = msgcheck.problems("Hi A, you hire for X. I build APIs. Are you hiring? Let's connect.")
    assert any("filler" in x for x in p)


# --- the agent asks once for better drafts


@pytest.fixture
def private(tmp_path, monkeypatch):
    monkeypatch.setattr(memory, "DB_PATH", tmp_path / "m.db")
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "a.db")
    monkeypatch.setattr(experience, "FILE", tmp_path / "experience.json")
    monkeypatch.setattr(config, "CONFIRM_LEVEL", "normal")
    worldstate.clear()
    monkeypatch.setattr(worldstate, "WINDOWS", lambda: [])
    yield
    worldstate.clear()


class Brain:
    def __init__(self, turns):
        self.turns, self.seen = list(turns), []
        self.current = SimpleNamespace(supports_vision=True)

    def complete(self, system, messages, tools):
        self.seen.append([dict(m) for m in messages])
        return self.turns.pop(0)

    def status(self):
        return []


def _run(turns):
    events = []

    async def emit(e):
        events.append(e)

    async def go():
        a = agent_mod.Agent(emit, brain=Brain(turns))
        await a.submit("write 3 messages to recruiters, nothing generic")
        await a.task
        return a

    a = asyncio.run(go())
    return a, [e["text"] for e in events if e["type"] == "reply"]


def test_bad_drafts_are_rewritten_once(private):
    a, replies = _run([AssistantTurn(PC_REPLY, provider="fake"), AssistantTurn(GOOD_REPLY, provider="fake")])
    assert replies == [GOOD_REPLY.strip()] or replies[-1].startswith("1.")
    notes = [m["text"] for m in a.brain.seen[-1] if m["role"] == "user" and "Checked in code" in m.get("text", "")]
    assert notes and "question" in notes[0]


def test_second_try_is_shown_even_if_still_weak(private):
    a, replies = _run([AssistantTurn(PC_REPLY, provider="fake"), AssistantTurn(PC_REPLY, provider="fake")])
    assert len(a.brain.seen) == 2 and replies and "Volodymyr" in replies[-1]


# --- a refused click changed nothing


def test_refused_click_is_not_a_failed_step():
    ev = contracts._click_post(None, {}, SimpleNamespace(ok=False, text="Not clicked: The window 'LinkedIn' is gone"))
    assert ev.status == contracts.FAILED and ev.source == "pre"
    rec = contracts.Record("click", "k", ev.status, ev.source, ev.detail)
    assert contracts.summary([rec]) == ""
    missed = contracts._click_post(None, {}, SimpleNamespace(ok=False, text="ERROR: click failed"))
    assert missed.source == "tool"


# --- people_on_page reads Chrome


def test_people_list_uses_the_browser_not_the_front_window(monkeypatch):
    from app import winapi
    from app.tools import peoplelist_tools

    monkeypatch.setattr(winapi, "bring_work_window_forward", lambda: pytest.fail("must not read the front app"))
    monkeypatch.setattr(winapi, "bring_browser_forward", lambda: None)
    r = peoplelist_tools.people_on_page("recruiters")
    assert not r.ok and "Chrome" in r.text


# --- a damaged trace file


def test_damaged_trace_file_connection_is_closed(tmp_path, monkeypatch):
    from app import trace_store

    bad = tmp_path / "t.db"
    bad.write_bytes(b"this is not a database at all" * 100)
    closed = []
    real = sqlite3.connect

    class Con:
        def __init__(self, *a, **k):
            self.c = real(*a, **k)

        def execute(self, *a):
            return self.c.execute(*a)

        def close(self):
            closed.append(True)
            self.c.close()

    monkeypatch.setattr(trace_store.sqlite3, "connect", Con)
    st = trace_store.TraceStore.__new__(trace_store.TraceStore)
    st.path = bad
    with pytest.raises(sqlite3.DatabaseError):
        st._connect()
    assert closed
