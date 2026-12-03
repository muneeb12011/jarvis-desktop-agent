"""Speed and token engine (SPEED-ENGINE.md): model tiers, escalation, the planner, the meter, text-first looks,
parallel file builders, and that the providers use a picked model for one call only."""

from __future__ import annotations

import asyncio

import pytest

from app import config, meter, providers, router, screentext
from app.providers import AssistantTurn, ToolCall


class FakeProvider:
    def __init__(self, name, model):
        self.name, self.model, self.configured = name, model, True


class FakeBrain:
    def __init__(self, providers_=None):
        self.providers = providers_ or [FakeProvider("gemini", "gemini-2.5-flash")]
        self.calls = []

    def complete(self, system, messages, tools):
        self.calls.append(providers.MODEL_PICK.get())
        return AssistantTurn("1. Read the orders [together]\n2. Build the report [careful]", provider="gemini",
                             model="gemini-2.5-flash-lite", usage={"in": 1000, "out": 50, "cached": 600})


@pytest.fixture(autouse=True)
def _router_on(monkeypatch):
    monkeypatch.setattr(config, "SPEED_ROUTER", "on", raising=False)
    monkeypatch.setattr(config, "FAST_MODEL", "", raising=False)
    monkeypatch.setattr(config, "STRONG_MODEL", "", raising=False)
    monkeypatch.setattr(config, "TEXT_FIRST", "on", raising=False)


def test_fast_tier_picks_the_cheaper_sibling_and_strong_keeps_the_configured_model():
    b = FakeBrain([FakeProvider("gemini", "gemini-2.5-flash"), FakeProvider("anthropic", "claude-sonnet-5-5")])
    fast = router.pick(b, "fast")
    assert fast["models"] == {"gemini": "gemini-2.5-flash-lite", "anthropic": "claude-haiku-4-5"}
    assert router.pick(b, "strong") is None  # the configured brain is the strong tier


def test_no_fast_tier_when_already_cheap_or_router_off(monkeypatch):
    assert router.fast_model_for("gemini", "gemini-2.5-flash-lite") == ""
    assert router.fast_model_for("deepseek", "deepseek-chat") == ""
    monkeypatch.setattr(config, "SPEED_ROUTER", "off")
    assert router.pick(FakeBrain(), "fast") is None


def test_strong_model_on_another_provider(monkeypatch):
    monkeypatch.setattr(config, "STRONG_MODEL", "anthropic:claude-opus-5-5")
    pick = router.pick(FakeBrain([FakeProvider("gemini", "gemini-2.5-flash"), FakeProvider("anthropic", "x")]), "strong")
    assert pick == {"tier": "strong", "provider": "anthropic", "models": {"anthropic": "claude-opus-5-5"}}


def test_pick_lives_for_one_call_only():
    b = FakeBrain()
    router.complete(b, {"tier": "fast", "provider": "", "models": {"gemini": "m"}}, "s", [], [])
    assert b.calls[0]["models"] == {"gemini": "m"}
    assert providers.MODEL_PICK.get() is None
    assert providers.picked_model("gemini", "default") == "default"


def test_failed_pick_is_never_used_again():
    tok = providers.MODEL_PICK.set({"models": {"groq": "gone-model"}})
    try:
        assert providers.picked_model("groq") == "gone-model"
        providers.pick_failed("groq", "gone-model")
        assert providers.picked_model("groq", "cfg") == "cfg"
    finally:
        providers.MODEL_PICK.reset(tok)


def test_brain_tries_the_preferred_provider_first():
    order = []

    class P:
        def __init__(self, name):
            self.name, self.model, self.configured, self.label = name, "m", True, name

        def complete(self, system, messages, tools):
            order.append(self.name)
            return AssistantTurn("ok", provider=self.name)

    b = providers.Brain.__new__(providers.Brain)
    b.providers, b._benched_until, b.last_provider = [P("gemini"), P("anthropic")], {}, ""
    tok = providers.MODEL_PICK.set({"tier": "strong", "provider": "anthropic", "models": {}})
    try:
        b.complete("s", [], [])
    finally:
        providers.MODEL_PICK.reset(tok)
    assert order == ["anthropic"]


def test_step_policy_routes_hard_steps_to_the_strong_model():
    p = router.StepPolicy("open the orders sheet and enter them")
    assert p.kind == "routine"
    assert p.tier(1, [{"role": "user", "text": "go"}])[0] == "fast"
    hist = [{"role": "assistant", "text": ""}, {"role": "tool", "content": "ERROR: not found"}]
    assert p.tier(2, hist) == ("strong", "recovering from a failed step")
    assert router.StepPolicy("fix the bug in my code").tier(1, [])[0] == "strong"
    assert router.StepPolicy("enter this", pictures=True).tier(1, [])[0] == "strong"
    p2 = router.StepPolicy("click save")
    p2.after_tools("fast", [False])
    p2.after_tools("fast", [False])
    assert p2.tier(3, [])[0] == "strong"


def test_escalation_when_the_fast_model_writes():
    p = router.StepPolicy("write an email to Ali about the late order")
    long_body = "x" * 400
    assert p.escalate(AssistantTurn("", [ToolCall("1", "gmail_draft", {"body": long_body})]))
    assert not p.escalate(AssistantTurn("", [ToolCall("1", "enter_rows", {"rows": [{"a": long_body}]})]))
    assert not p.escalate(AssistantTurn("", [ToolCall("1", "click_element", {"id": 3})]))
    assert p.escalate(AssistantTurn("y" * 800))
    assert not router.StepPolicy("open notepad").escalate(AssistantTurn("y" * 800))


def test_planner_only_for_big_requests_and_parses_steps():
    assert not router.is_big("open notepad")
    big = ("read today's order emails in outlook, enter every order into SalesPro, then build the Excel report by "
           "customer and make a PDF summary and email it to my manager")
    assert router.is_big(big)
    steps = router.make_plan(FakeBrain(), big)
    assert steps == ["Read the orders [together]", "Build the report [careful]"]
    assert "[together]" in router.plan_note(steps)


def test_meter_counts_tokens_cache_cost_and_savings(tmp_path, monkeypatch):
    monkeypatch.setattr(meter, "_path", lambda: tmp_path / "meter.json")
    m = meter.RunMeter("x")
    m.add(AssistantTurn("", provider="gemini", model="gemini-2.5-flash-lite", usage={"in": 1000, "out": 100, "cached": 800}), "fast", 1.2)
    m.note("image_skipped", 2)
    ev = m.event()
    assert ev["tokens_in"] == 1000 and ev["cached"] == 800 and ev["calls"]["fast"] == 1
    assert ev["saved_tokens"] == 2 * meter.IMAGE_TOKENS
    assert ev["cost"] == pytest.approx((200 * 0.10 + 800 * 0.10 * 0.25 + 100 * 0.40) / 1e6)
    today = meter.record(m)
    assert today["requests"] == 1 and today["tokens"] == 1100
    assert meter.summary()["today"]["requests"] == 1


def test_unknown_model_cost_is_none_not_a_guess():
    m = meter.RunMeter()
    m.add(AssistantTurn("", provider="mystery", model="who-knows", usage={"in": 10, "out": 1}), "default", 0.1)
    assert m.event()["cost"] is None


def test_text_first_decisions(monkeypatch):
    rich = "\n".join(f"[{i}] Button 'Save {i}' at (1,1)" for i in range(1, 10))
    assert screentext.wants_image("enter the orders", "click_element", rich, False, 0) == (False, "the controls list is enough")
    assert screentext.wants_image("enter the orders", "screenshot", rich, False, 0)[0]
    assert screentext.wants_image("enter the orders", "click_element", rich, True, 0)[0]
    assert screentext.wants_image("what colour is the logo", "click_element", rich, False, 0)[0]
    assert screentext.wants_image("x", "click_element", "[1] Button 'a'", False, 0)[0]
    assert screentext.wants_image("x", "click_element", rich + "\n[10] text on screen 'Hi' at (2,2)", False, 0)[0]
    assert screentext.wants_image("x", "click_element", rich, False, screentext.EVERY_NTH - 1)[0]
    monkeypatch.setattr(config, "TEXT_FIRST", "off")
    assert screentext.wants_image("x", "click_element", rich, False, 0)[0]


def test_usage_reads_cached_tokens_from_each_provider():
    assert providers._usage(10, 2, 7) == {"in": 10, "out": 2, "cached": 7}
    assert providers._usage(10, None) == {"in": 10}


def test_agent_meter_and_text_first_end_to_end(monkeypatch, tmp_path):
    from app import agent as agent_mod
    from app.tools import Tool, ToolResult

    monkeypatch.setattr(meter, "_path", lambda: tmp_path / "meter.json")
    monkeypatch.setattr(config, "VERIFY", "off")
    rich = "Clickable controls:\n" + "\n".join(f"[{i}] Edit 'Field {i}' at (1,1)" for i in range(1, 12))
    turns = [AssistantTurn("", [ToolCall("c1", "fake_look", {})], provider="fake", usage={"in": 100, "out": 5}),
             AssistantTurn("All done.", provider="fake", usage={"in": 120, "out": 3})]
    seen = []

    class Brain:
        providers: list = []
        current = type("P", (), {"supports_vision": True})()

        def complete(self, system, messages, tools):
            seen.append([m for m in messages if m.get("image_b64")])
            return turns.pop(0)

        def status(self):
            return []

    events = []

    async def emit(e):
        events.append(e)

    async def main():
        a = agent_mod.Agent(emit, Brain(), persist=False)
        a.tools["fake_look"] = Tool("fake_look", "t", {"type": "object", "properties": {}},
                                    lambda: ToolResult(rich, image_b64="aW1n"))
        await a.submit("enter the orders")
        await a.task
        return a

    a = asyncio.run(main())
    assert a.last_reply.startswith("All done")
    assert seen[1] == []  # the second call got no picture
    meters = [e for e in events if e.get("type") == "meter"]
    assert meters and meters[-1]["state"] == "done"
    assert meters[-1]["images_skipped"] == 1 and meters[-1]["tokens_in"] == 220
    assert any(e.get("type") == "screenshot" for e in events)  # the HUD still shows it


def test_parallel_safe_builders_run_together(monkeypatch):
    from app import agent as agent_mod
    from app.tools import Tool, ToolResult

    class Brain:
        providers: list = []
        current = type("P", (), {"supports_vision": False})()

    a = agent_mod.Agent(lambda e: None, Brain(), persist=False)
    mk = lambda n: Tool(n, "t", {"type": "object", "properties": {}}, lambda **k: ToolResult("ok"), mutates=True, parallel_safe=True)  # noqa: E731
    a.tools["b1"], a.tools["b2"] = mk("b1"), mk("b2")
    a._proof_wanted = False
    monkeypatch.setattr(agent_mod.proofwork, "mode", lambda: "off")
    assert a._can_run_together([ToolCall("1", "b1", {"path": "a.xlsx"}), ToolCall("2", "b2", {"path": "b.pdf"})])
    assert not a._can_run_together([ToolCall("1", "b1", {"path": "a.xlsx"}), ToolCall("2", "b2", {"path": "a.xlsx"})])
    assert not a._can_run_together([ToolCall("1", "b1", {"path": "a.xlsx"}), ToolCall("2", "click", {})])
