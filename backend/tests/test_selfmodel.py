import asyncio
from types import SimpleNamespace

from app import autonomy, config, selfmodel
from app.agent import Agent
from app.providers import ToolCall
from app.tools import Tool, ToolResult


def fake_agent(**kw):
    status = [{"name": "groq", "label": "Groq", "model": "llama-x", "configured": True, "benched_for": 0}]
    base = dict(
        brain=SimpleNamespace(status=lambda: status),
        tools={"a": object(), "b": object()},
        enabled_groups={"files"},
        last_status="completed",
        run_actions=[("find_files", True), ("move_path", False)],
    )
    base.update(kw)
    return SimpleNamespace(**base)


def test_brief_states_live_facts_and_limits():
    text = selfmodel.brief(fake_agent())
    assert config.ASSISTANT_NAME in text and selfmodel.VERSION in text
    assert "Groq (llama-x)" in text and "files" in text
    assert "move_path (failed)" in text
    assert "screenshot" in text  # the honest limits are included
    assert len(text.split()) < 220  # sent on every step: keep it small


def test_brief_follows_the_approval_state(monkeypatch):
    monkeypatch.setattr(autonomy, "active", lambda: True)
    assert "acting without asking" in selfmodel.brief(fake_agent())
    monkeypatch.setattr(autonomy, "active", lambda: False)
    assert "asking before changes" in selfmodel.brief(fake_agent())


def test_describe_answers_from_the_agent(monkeypatch):
    monkeypatch.setattr(autonomy, "active", lambda: False)
    out = selfmodel.describe(fake_agent())
    assert "2 tools" in out and "Groq" in out and "completed" in out and "What I can't do" in out


def test_no_brain_is_said_plainly():
    a = fake_agent(brain=SimpleNamespace(status=lambda: []))
    assert "no model reachable" in selfmodel.brief(a)


def agent_with(tools: dict[str, Tool]) -> Agent:
    a = object.__new__(Agent)
    a.tools = tools
    return a


def tool(name, mutates=False, ui=False, confirm=None):
    return Tool(name, "", {}, lambda **k: "", mutates=mutates, ui_thread=ui, confirm=confirm)


def calls(*names):
    return [ToolCall(id=f"c{i}", name=n, args={}) for i, n in enumerate(names)]


def test_independent_lookups_run_together():
    a = agent_with({"web_search": tool("web_search"), "list_dir": tool("list_dir"), "weather": tool("weather")})
    assert a._can_run_together(calls("web_search", "list_dir", "weather"))


def test_one_call_or_any_change_keeps_the_old_one_at_a_time_order():
    a = agent_with(
        {
            "web_search": tool("web_search"),
            "move_path": tool("move_path", mutates=True),
            "click": tool("click", ui=True),
            "open_app": tool("open_app"),
            "read_file": tool("read_file", confirm=lambda args: "this reads a private file"),
        }
    )
    assert not a._can_run_together(calls("web_search"))
    assert not a._can_run_together(calls("web_search", "move_path"))
    assert not a._can_run_together(calls("web_search", "click"))
    assert not a._can_run_together(calls("web_search", "open_app"))  # not a known look-up
    assert not a._can_run_together(calls("web_search", "enable_tools"))
    assert not a._can_run_together(calls("web_search", "read_file"))  # needs approval first
    assert not a._can_run_together(calls("web_search", "unknown_tool"))


def test_tool_results_keep_their_order_when_run_together():
    async def go():
        order = []

        async def execute(call, run_id, step):
            await asyncio.sleep(0.05 if call.id == "c0" else 0)
            order.append(call.id)
            return ToolResult(call.id)

        done = await asyncio.gather(*(execute(c, 1, 1) for c in calls("web_search", "weather")))
        return order, [r.text for r in done]

    order, texts = asyncio.run(go())
    assert order == ["c1", "c0"] and texts == ["c0", "c1"]  # gather returns results in the order asked


def test_the_prompt_carries_the_do_exactly_what_was_asked_rules():
    from pathlib import Path

    src = (Path(__file__).parents[1] / "app" / "prompts.py").read_text(encoding="utf-8")
    assert "EXACTLY WHAT WAS ASKED" in src
    for must in ("nothing else", "literally", "ask one short question", "act now", "about_me"):
        assert must in src
    assert src.index("EXACTLY WHAT WAS ASKED") < src.index("HOW YOU WORK")


def test_the_prompt_is_not_changed_on_every_step():
    """Per-step text in the system prompt breaks provider prompt caching and adds tokens to every call."""
    from pathlib import Path

    src = (Path(__file__).parents[1] / "app" / "agent.py").read_text(encoding="utf-8")
    assert "selfmodel.brief" not in src


def test_the_installed_build_is_reported(tmp_path, monkeypatch):
    stamp = tmp_path / "BUILD.txt"
    stamp.write_text("20261119-0900\n", encoding="utf-8")
    monkeypatch.setattr(selfmodel, "BUILD_FILE", stamp)
    assert selfmodel.build_id() == "20261119-0900"
    assert "build 20261119-0900" in selfmodel.describe(fake_agent())
    monkeypatch.setattr(selfmodel, "BUILD_FILE", tmp_path / "missing.txt")
    assert selfmodel.build_id() == "unknown"


def test_the_new_look_is_the_default():
    import os
    import subprocess
    import sys
    from pathlib import Path

    backend = Path(__file__).parents[1]
    out = subprocess.run(
        [sys.executable, "-c", "from app import config; print(config.UI_STYLE)"],
        cwd=backend,
        env={**os.environ, "JARVIS_DATA_DIR": str(backend / "tests"), "JARVIS_UI": ""},
        capture_output=True,
        text=True,
        check=True,
    )
    assert out.stdout.strip() == "characters"
