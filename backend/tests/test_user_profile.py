"""The user's profile: what setup asks, what the agent is told, and the update_profile tool."""

import os

import pytest

from app import config, memory, onboarding, prompts, settings, user_profile
from app.tools import load_all


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    monkeypatch.setattr(memory, "DB_PATH", tmp_path / "m.db")
    monkeypatch.setattr(config, "ENV_FILE", tmp_path / ".env")
    for attr in ("USER_NAME", "USER_TITLE", "HOME_CITY", "USER_ROLE", "USER_STACK", "USER_WORK", "USER_ABOUT"):
        monkeypatch.setattr(config, attr, "", raising=False)
    monkeypatch.setattr(settings, "set_startup", lambda _on: None)
    monkeypatch.setattr(os, "environ", os.environ.copy())


def test_empty_profile_has_every_field():
    p = user_profile.get()
    assert p["role"] == "" and p["stack"] == [] and p["tone"] == "friendly"
    assert user_profile.is_empty()
    assert "what they do" in user_profile.missing()


def test_update_cleans_and_dedupes():
    p = user_profile.update({"role": "  Founder\n of an agency ", "stack": "Python, python, React;  Figma", "tone": "BRIEF"})
    assert p["role"] == "Founder of an agency"
    assert p["stack"] == ["Python", "React", "Figma"]
    assert p["tone"] == "brief"
    assert user_profile.update({"tone": "rude"})["tone"] == "brief"  # unknown tone ignored
    p = user_profile.update({"stack": ["Go", "React"]}, merge_lists=True)
    assert p["stack"] == ["Python", "React", "Figma", "Go"]
    assert user_profile.remove_from("stack", ["react"])["stack"] == ["Python", "Figma", "Go"]
    assert user_profile.update({"stack": []})["stack"] == []


def test_profile_reaches_config_for_talk():
    user_profile.update({"role": "Developer", "stack": ["Python", "FastAPI"], "work": "Jarvis", "focus": ["Coding"]})
    assert config.USER_ROLE == "Developer"
    assert config.USER_STACK == "Python, FastAPI"
    assert config.USER_WORK == "Jarvis"
    assert "coding" in config.USER_ABOUT


def test_agent_prompt_uses_the_profile(monkeypatch):
    monkeypatch.setattr(config, "USER_NAME", "Muneeb")
    monkeypatch.setattr(config, "USER_TITLE", "boss")
    user_profile.update(
        {"role": "Founder of a web agency", "work": "Getting clients for the agency", "stack": ["Next.js", "Figma"]}
    )
    text = prompts.system_prompt(voice=False, request="write a comment")
    assert "ABOUT THE USER" in text
    assert "Founder of a web agency" in text and "Next.js, Figma" in text
    assert "Getting clients for the agency" in text
    assert "update_profile" in text


def test_prompt_asks_for_gaps_only_when_missing(monkeypatch):
    assert "You don't yet know" in user_profile.prompt_block()
    monkeypatch.setattr(config, "USER_NAME", "Sara")
    user_profile.update({"role": "Student", "work": "Thesis", "stack": ["Word"]})
    assert "You don't yet know" not in user_profile.prompt_block()


def test_wizard_saves_profile_and_state_reports_it():
    res = onboarding.save({"user_name": "Ali", "profile": {"role": "Designer", "focus": ["Design", "Email"]}})
    assert res["ok"]
    st = res["state"]["profile"]
    assert st["role"] == "Designer" and st["focus"] == ["Design", "Email"]
    assert st["name"] == "Ali"
    assert st["tones"] and st["stack_suggestions"]


def test_summary_line():
    assert user_profile.summary_line() == ""
    config.USER_NAME = "Ali"
    user_profile.update({"role": "designer", "work": "a logo pack", "stack": ["Figma"]})
    assert user_profile.summary_line() == "Ali is a designer, currently working on a logo pack, using Figma."


def test_update_profile_tool_adds_and_reads():
    tools = load_all()
    t = tools["update_profile"]
    res = t.func(role="Freelance developer", stack=["Python"], call_me="boss")
    assert "Profile updated." in res.text
    assert config.USER_TITLE == "boss"
    res = t.func(stack=["Docker"])
    assert user_profile.get()["stack"] == ["Python", "Docker"]  # added, not replaced
    res = t.func()
    assert res.text.startswith("Profile:") and "Freelance developer" in res.text
    assert res.ui["type"] == "profile"


def test_update_profile_is_always_available():
    from app import toolsets

    assert "update_profile" in toolsets.CORE
