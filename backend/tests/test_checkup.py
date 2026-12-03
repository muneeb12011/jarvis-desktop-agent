"""Settings > Check everything: each part really checks, one broken part never hides the others."""

import os
import time

import pytest

from app import checkup, config, memory, onboarding, settings, talk, user_profile


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    monkeypatch.setattr(memory, "DB_PATH", tmp_path / "m.db")
    monkeypatch.setattr(config, "ENV_FILE", tmp_path / ".env")
    monkeypatch.setattr(config, "DATA_DIR", tmp_path)
    for attr in ("USER_NAME", "USER_TITLE", "HOME_CITY", "USER_ROLE", "USER_STACK", "USER_WORK", "USER_ABOUT"):
        monkeypatch.setattr(config, attr, "", raising=False)
    monkeypatch.setattr(settings, "set_startup", lambda _on: None)
    monkeypatch.setattr(os, "environ", os.environ.copy())


def test_profile_is_checked_inside_the_real_prompts():
    config.USER_NAME = "Sam"
    config.HOME_CITY = "Lahore"
    user_profile.update({"role": "Founder of a small agency", "work": "Zuvo desktop agent", "stack": "Python, Excel"})
    items = checkup.check_profile()
    reach = next(i for i in items if i["name"] == "Reaches the brain")
    assert reach["ok"] is True, reach
    assert "Lahore" in talk.system_prompt()  # Talk knows the city too now


def test_profile_missing_from_a_prompt_is_reported(monkeypatch):
    user_profile.update({"role": "Accountant at a shop"})
    monkeypatch.setattr(talk, "system_prompt", lambda who=None: "nothing about them")
    reach = next(i for i in checkup.check_profile() if i["name"] == "Reaches the brain")
    assert reach["ok"] is False and "Talk" in reach["detail"]


def test_empty_profile_needs_the_user():
    (item,) = checkup.check_profile()
    assert item["ok"] is False and "About you" in item["fix"]


def test_brain_checks_every_provider_with_a_key(monkeypatch):
    for spec in onboarding.PROVIDERS:
        if spec.get("key_attr"):
            monkeypatch.setattr(config, spec["key_attr"], "", raising=False)
    monkeypatch.setattr(config, "GROQ_API_KEY", "gsk_x", raising=False)
    monkeypatch.setattr(config, "GEMINI_API_KEY", "AIza_x", raising=False)
    monkeypatch.setattr(config, "LLM_OFF", [], raising=False)
    seen = []

    def fake(pid, *a, **k):
        seen.append(pid)
        return {"ok": pid == "groq", "message": "Working." if pid == "groq" else "Key rejected."}

    monkeypatch.setattr(onboarding, "check_provider", fake)
    items = checkup.check_brain()
    assert sorted(seen) == ["gemini", "groq"]
    by = {i["name"]: i for i in items}
    assert by["Groq"]["ok"] is True and by["Google Gemini"]["ok"] is False and by["Google Gemini"]["fix"]


def test_no_brain_at_all_is_a_problem(monkeypatch):
    for spec in onboarding.PROVIDERS:
        if spec.get("key_attr"):
            monkeypatch.setattr(config, spec["key_attr"], "", raising=False)
    monkeypatch.setattr(config, "LLM_OFF", ["ollama"], raising=False)
    (item,) = checkup.check_brain()
    assert item["ok"] is False


def test_connections_are_each_called(monkeypatch):
    from app import connectors

    class C:
        def __init__(self, name, up):
            self.name, self.up = name, up

        def connected(self):
            return self.up

    monkeypatch.setattr(connectors, "CONNECTORS", {"gmail": C("Gmail", True), "slack": C("Slack", True),
                                                   "github": C("GitHub", False)})
    res = {"gmail": {"ok": True, "status": "connected", "message": "Working (90 ms)."},
           "slack": {"ok": False, "status": "needs_sign_in", "message": "token expired"}}
    monkeypatch.setattr(connectors, "health", lambda cid: res[cid])
    by = {i["name"]: i for i in checkup.check_connections()}
    assert set(by) == {"Gmail", "Slack"}
    assert by["Gmail"]["ok"] and not by["Slack"]["ok"] and "Sign in again" in by["Slack"]["fix"]


def test_business_and_memory():
    from app.office import business

    assert checkup.check_business()[0]["ok"] is None
    business.update({"company": "Rehman Traders", "address": "Mall Road"})
    item = checkup.check_business()[0]
    assert item["ok"] is True and "address" in item["detail"]
    assert checkup.check_memory()[0]["ok"] is True


def test_one_broken_or_slow_check_never_hides_the_rest(monkeypatch):
    monkeypatch.setattr(checkup, "LIMIT", 0.2)

    def good():
        return [checkup._item("A", "a", True, "fine")]

    def boom():
        raise RuntimeError("x")

    def optional():
        return [checkup._item("C", "c", None, "not set up")]

    res = checkup.run([good, boom, optional])
    assert [i["ok"] for i in res["items"]] == [True, False, None]
    assert res["summary"] == "1 working, 1 needs you, 1 not set up (optional)"
    assert res["ok"] is False


def test_checkup_is_a_hud_action():
    from app import schemas

    m = schemas.parse_client_message({"type": "action", "name": "settings_checkup", "args": {}})
    assert m.name == "settings_checkup"
