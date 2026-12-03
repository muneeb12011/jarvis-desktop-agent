import asyncio
import time
from types import SimpleNamespace

import pytest

from app import config, leads, outreach, toolsets
from app.agent import Agent
from app.autonomy import HardConfirm
from app.providers import AssistantTurn, ToolCall
from app.tools import load_all

TODAY = time.strftime("%Y-%m-%d")
COMMENT = "Idempotency keys on every Fastify payments route stopped our double charges after retries."


@pytest.fixture(autouse=True)
def fresh(tmp_path, monkeypatch):
    from app import db, memory

    monkeypatch.setattr(leads, "DB_PATH", tmp_path / "leads.db")
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "agent_log.db")
    monkeypatch.setattr(memory, "DB_PATH", tmp_path / "memory.db")
    monkeypatch.setattr(config, "COMMENT_REVIEW", True)
    monkeypatch.setattr(config, "COMMENT_GAP", "0,0")
    leads.save_profile(offer="build backends", keywords="fastify")


def seed_one():
    with leads._conn() as c:
        cur = c.execute(
            "INSERT INTO leads(fingerprint,source,title,company,url,posted,summary,score,created) VALUES(?,?,?,?,?,?,?,?,?)",
            (
                "a",
                "t",
                "Need Fastify payments help",
                "Acme",
                "https://news.ycombinator.com/item?id=9",
                TODAY,
                "Fastify payments API with retries.",
                90,
                1.0,
            ),
        )
    return cur.lastrowid


def test_every_comment_tool_is_registered_in_the_leads_group():
    tools = load_all()
    names = [n for n in toolsets.BUILTIN_GROUPS["leads"] if n.endswith("comment") or "comment" in n]
    assert {
        "plan_comments",
        "save_comments",
        "approve_comments",
        "next_comment",
        "finish_comment",
        "skip_comment",
        "comment_report",
        "show_comment_drafts",
    } <= set(names)
    assert all(n in tools and toolsets.group_of(tools[n]) == "leads" for n in names)


def test_planning_with_nothing_saved_says_what_to_do_first():
    r = load_all()["plan_comments"].run({"count": 10})
    assert not r.ok and "find_leads" in r.text


def test_the_plan_hands_the_model_the_rules_and_the_posts():
    pid = seed_one()
    r = load_all()["plan_comments"].run({"count": 5})
    assert r.ok and f"[{pid}]" in r.text and "different in wording" in r.text and "save_comments" in r.text


def test_rejected_comments_come_back_with_the_reason_and_good_ones_are_kept():
    pid = seed_one()
    tools = load_all()
    tools["plan_comments"].run({"count": 1})
    bad = tools["save_comments"].run({"items": [{"id": pid, "comment": "Great post!"}]})
    assert not bad.ok and f"[{pid}] rewrite" in bad.text and "too short" in bad.text
    good = tools["save_comments"].run({"items": [{"id": pid, "comment": COMMENT}], "instruction": "no emojis"})
    assert good.ok and "ask to post them" in good.text


def test_approving_is_a_hard_confirmation_that_shows_the_comments():
    pid = seed_one()
    tools = load_all()
    tools["plan_comments"].run({"count": 1})
    tools["save_comments"].run({"items": [{"id": pid, "comment": COMMENT}]})
    reason = tools["approve_comments"].confirmation_reason({})
    assert isinstance(reason, HardConfirm) and "Post 1 comment" in reason and "Idempotency keys" in reason


def test_review_can_be_switched_off_and_nothing_to_approve_needs_no_question(monkeypatch):
    pid = seed_one()
    tools = load_all()
    assert tools["approve_comments"].confirmation_reason({}) is None  # no drafts yet
    tools["plan_comments"].run({"count": 1})
    tools["save_comments"].run({"items": [{"id": pid, "comment": COMMENT}]})
    monkeypatch.setattr(config, "COMMENT_REVIEW", False)
    assert tools["approve_comments"].confirmation_reason({}) is None


def test_posting_is_refused_until_approved_and_the_instruction_never_says_to_beat_a_captcha():
    pid = seed_one()
    tools = load_all()
    tools["plan_comments"].run({"count": 1})
    tools["save_comments"].run({"items": [{"id": pid, "comment": COMMENT}]})
    assert "No approved comments" in tools["next_comment"].run({}).text
    tools["approve_comments"].run({})
    text = tools["next_comment"].run({}).text
    assert COMMENT in text and "paste it exactly" in text.lower() and "Hacker News" in text
    assert "Never try to get around a captcha" in text
    assert "recorded: posted" in tools["finish_comment"].run({"id": pid, "ok": True, "note": "visible"}).text.lower()
    assert "1 posted" in tools["comment_report"].run({}).text


# ------------------------------------------------------------------ a long run is not cut off at 30 steps


class Scripted:
    providers: list = []
    current = SimpleNamespace(supports_vision=False, name="scripted")

    def __init__(self, turns):
        self.turns = list(turns)

    def status(self):
        return []

    def complete(self, system, messages, specs):
        return self.turns.pop(0)


def test_a_long_batch_runs_past_the_usual_step_cap(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "VERIFY", "off")
    monkeypatch.setattr(config, "MAX_AGENT_STEPS", 3)
    monkeypatch.setattr(outreach, "step_allowance", lambda: 12)
    turns = [
        AssistantTurn(
            text="",
            tool_calls=[ToolCall(id=f"c{i}", name="make_folder", args={"path": str(tmp_path / f"f{i}")})],
            provider="s",
            model="s",
        )
        for i in range(6)
    ]
    turns.append(AssistantTurn(text="All six done.", tool_calls=[], provider="s", model="s"))
    agent = Agent(lambda e: asyncio.sleep(0), brain=Scripted(turns), persist=False, allow_gui=False)
    asyncio.run(agent._run("make six folders", False))
    assert agent.last_reply == "All six done." and len([p for p in tmp_path.iterdir() if p.name.startswith("f")]) == 6


def test_without_a_batch_the_normal_cap_still_applies(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "VERIFY", "off")
    monkeypatch.setattr(config, "MAX_AGENT_STEPS", 3)
    monkeypatch.setattr(outreach, "step_allowance", lambda: 0)
    monkeypatch.setenv("JARVIS_TASKSTATE", "off")  # progress-earned steps are tested in test_autonomy_core.py
    turns = [
        AssistantTurn(
            text="",
            tool_calls=[ToolCall(id=f"c{i}", name="make_folder", args={"path": str(tmp_path / f"g{i}")})],
            provider="s",
            model="s",
        )
        for i in range(6)
    ]
    agent = Agent(lambda e: asyncio.sleep(0), brain=Scripted(turns), persist=False, allow_gui=False)
    asyncio.run(agent._run("make folders", False))
    assert "3 steps" in agent.last_reply
