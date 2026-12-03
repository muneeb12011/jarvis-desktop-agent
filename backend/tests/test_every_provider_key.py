"""The fresh-PC key problem, checked for every online brain, not only Groq."""

import pytest

from app import config, onboarding, providers, talk

ONLINE = [spec["id"] for spec in onboarding.PROVIDERS if spec["key_attr"]]
KEY = "test_key_abcdefghijklmnopqrstuvwxyz0123"


@pytest.fixture
def fresh(monkeypatch):
    for spec in onboarding.PROVIDERS:
        if spec["key_attr"]:
            monkeypatch.setattr(config, spec["key_attr"], "", raising=False)
            monkeypatch.setenv(spec["key_env"], "")  # recorded, so the test's own key is removed again afterwards
            monkeypatch.delenv(spec["key_env"])
        if spec["model_env"]:
            monkeypatch.setenv(spec["model_env"], "")
            monkeypatch.delenv(spec["model_env"])
            monkeypatch.setattr(config, spec["model_attr"], getattr(config, spec["model_attr"], ""), raising=False)
        if spec.get("base_attr") and spec["id"] != "ollama":
            monkeypatch.setattr(config, spec["base_attr"], "https://api.example.invalid/v1", raising=False)
    monkeypatch.setenv("LLM_PROVIDERS", "")
    monkeypatch.delenv("LLM_PROVIDERS")
    monkeypatch.setattr(config, "LLM_PROVIDERS", ["gemini", "ollama"])
    monkeypatch.setattr(onboarding, "write_env", lambda *a, **k: None)
    monkeypatch.setattr(
        onboarding, "check_provider", lambda pid, key, model="", base="": {"ok": True, "message": "ok", "model": "", "installed": [], "catalog": {}}
    )


@pytest.mark.parametrize("pid", ONLINE)
def test_saved_key_is_used_without_its_switch(fresh, monkeypatch, pid):
    monkeypatch.setattr(config, onboarding._BY_ID[pid]["key_attr"], KEY)
    brain = providers.Brain()
    assert brain.current.name == pid
    assert talk.pick_provider(brain).name == pid  # Talk mode too, never Ollama first


@pytest.mark.parametrize("pid", ONLINE)
def test_settings_key_switches_it_on(fresh, pid):
    brain = providers.Brain()
    res = onboarding.save_providers({"keys": {pid: KEY}, "order": ["gemini", "ollama"]}, brain)
    assert res["ok"] and brain.current.name == pid
    assert res["order"].index(pid) < res["order"].index("ollama")


@pytest.mark.parametrize("pid", ONLINE)
def test_wizard_any_provider(fresh, pid):
    brain = providers.Brain()
    res = onboarding.save({"brain_provider": pid, "brain_key": KEY}, brain)
    assert res["ok"] and res["state"]["brain"] == pid and brain.current.name == pid
