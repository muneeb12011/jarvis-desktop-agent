"""A fresh PC: someone pastes only a Groq key. Zuvo must think with it, not ask for Ollama."""

import pytest

from app import config, onboarding, providers


@pytest.fixture(autouse=True)
def _keep_env(monkeypatch):
    """Saving a key also sets it in the environment; put the environment back after each test."""
    for spec in onboarding.PROVIDERS:
        for name in (spec["key_env"], spec["model_env"]):
            if name:
                monkeypatch.setenv(name, "")
                monkeypatch.delenv(name)
    monkeypatch.setenv("LLM_PROVIDERS", "")
    monkeypatch.delenv("LLM_PROVIDERS")
    monkeypatch.setattr(config, "LLM_PROVIDERS", list(config.LLM_PROVIDERS))


def _no_keys(monkeypatch):
    for spec in onboarding.PROVIDERS:
        if spec["key_attr"]:
            monkeypatch.setattr(config, spec["key_attr"], "", raising=False)
        if spec.get("base_attr") and spec["id"] != "ollama":
            # A local address (LM Studio) counts as set up without a key; another test may have left one behind.
            monkeypatch.setattr(config, spec["base_attr"], "https://api.example.invalid/v1", raising=False)
    monkeypatch.setattr(config, "LLM_PROVIDERS", ["gemini", "ollama"])


def test_saved_key_used_even_when_its_switch_is_off(monkeypatch):
    _no_keys(monkeypatch)
    monkeypatch.setattr(config, "GROQ_API_KEY", "gsk_test_key_1234567890")
    b = providers.Brain()
    assert [p.name for p in b.providers][0] == "groq"
    assert b.current.name == "groq"


def test_listed_online_brain_with_key_keeps_the_order_and_other_keys_back_it_up(monkeypatch):
    _no_keys(monkeypatch)
    monkeypatch.setattr(config, "GEMINI_API_KEY", "AIza_test_key_1234567890")
    monkeypatch.setattr(config, "GROQ_API_KEY", "gsk_test_key_1234567890")
    # Gemini stays first; when its free quota runs out, Groq answers instead of "no AI provider is available".
    assert [p.name for p in providers.Brain().providers] == ["gemini", "groq", "ollama"]
    monkeypatch.setattr(config, "LLM_PROVIDERS", ["gemini"])
    assert [p.name for p in providers.Brain().providers] == ["gemini", "groq"]


def test_fixed_order_is_left_alone(monkeypatch):
    _no_keys(monkeypatch)
    monkeypatch.setattr(config, "GROQ_API_KEY", "gsk_test_key_1234567890")
    assert [p.name for p in providers.Brain(order=["ollama"]).providers] == ["ollama"]


def _fake_check(pid, key, model="", base=""):
    return {"ok": True, "message": "ok", "model": "", "installed": [], "catalog": {}}


def test_settings_save_switches_on_a_new_key(monkeypatch, tmp_path):
    _no_keys(monkeypatch)
    monkeypatch.setattr(onboarding, "check_provider", _fake_check)
    monkeypatch.setattr(onboarding, "write_env", lambda *a, **k: None)
    brain = providers.Brain()
    # The HUD always sends the order it shows; Groq's switch was never ticked.
    res = onboarding.save_providers({"keys": {"groq": "gsk_test_key_1234567890"}, "order": ["gemini", "ollama"]}, brain)
    assert res["ok"]
    assert res["order"] == ["groq", "gemini", "ollama"]
    assert "Switched on Groq" in res["message"]
    assert brain.current.name == "groq"


def test_wizard_brain_step_any_provider(monkeypatch):
    _no_keys(monkeypatch)
    monkeypatch.setattr(onboarding, "check_provider", _fake_check)
    monkeypatch.setattr(onboarding, "write_env", lambda *a, **k: None)
    brain = providers.Brain()
    res = onboarding.save({"brain_provider": "groq", "brain_key": "gsk_test_key_1234567890"}, brain)
    assert res["ok"], res
    assert res["state"]["has_key"] and res["state"]["brain"] == "groq"
    assert config.LLM_PROVIDERS[0] == "groq"
    assert brain.current.name == "groq"
    assert any(b["id"] == "groq" for b in res["state"]["brains"])


def test_switching_a_keyed_brain_off_sticks(monkeypatch, tmp_path):
    """Backups are automatic, but a brain the person switched off in Settings stays off (its key is kept)."""
    _no_keys(monkeypatch)
    monkeypatch.setattr(onboarding, "check_provider", _fake_check)
    monkeypatch.setattr(onboarding, "write_env", lambda updates: None)
    monkeypatch.setattr(config, "GEMINI_API_KEY", "AIza_test_key_1234567890")
    monkeypatch.setattr(config, "GROQ_API_KEY", "gsk_test_key_1234567890")
    st = onboarding.providers_state()
    assert st["order"][:2] == ["gemini", "groq"]  # the backup shows as on
    assert {r["id"]: r["enabled"] for r in st["providers"]}["groq"] is True
    res = onboarding.save_providers({"order": ["gemini", "ollama"]})
    assert res["ok"] and config.LLM_OFF == ["groq"]
    assert "groq" not in [p.name for p in providers.Brain().providers]
    assert {r["id"]: r["enabled"] for r in res["providers"]}["groq"] is False
    # Switching it on again (or pasting a new key) takes it off the list.
    res = onboarding.save_providers({"order": ["gemini", "groq", "ollama"]})
    assert config.LLM_OFF == [] and "groq" in [p.name for p in providers.Brain().providers]
