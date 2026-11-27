"""Model picker lists, the free/paid labels, and self-healing when a provider retires a model."""

import os

import pytest

from app import config, model_catalog, onboarding, providers

KEY = "k" * 30
_REAL_PROBE = onboarding._probe  # captured before conftest swaps it out


class _Resp:
    def __init__(self, status=200, body=None, text=""):
        self.status_code, self._body, self.text = status, body or {}, text
        self.ok = status < 400
        self.headers = {}

    def json(self):
        return self._body


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "ENV_FILE", tmp_path / ".env")
    monkeypatch.setattr(os, "environ", os.environ.copy())
    for attr in ("GROQ_API_KEY", "ANTHROPIC_API_KEY", "OPENROUTER_API_KEY"):
        monkeypatch.setattr(config, attr, "")


GROQ_LIST = {
    "data": [
        {"id": "whisper-large-v3", "active": True},
        {"id": "qwen/qwen3-32b", "active": True},
        {"id": "openai/gpt-oss-120b", "active": True},
        {"id": "old-model", "active": False},
    ]
}


def test_groq_list_skips_speech_and_inactive_and_ranks_tool_models_first():
    rows = model_catalog.parse("groq", GROQ_LIST)
    assert [r["id"] for r in rows] == ["openai/gpt-oss-120b", "qwen/qwen3-32b"]
    assert all(r["tier"] == "free" for r in rows)


def test_openrouter_splits_free_and_paid_and_needs_tools():
    body = {
        "data": [
            {"id": "a/paid", "pricing": {"prompt": "0.000001", "completion": "0.000002"}, "supported_parameters": ["tools"]},
            {"id": "b/free:free", "pricing": {"prompt": "0", "completion": "0"}, "supported_parameters": ["tools"]},
            {"id": "c/no-tools:free", "pricing": {"prompt": "0", "completion": "0"}, "supported_parameters": ["temperature"]},
        ]
    }
    rows = model_catalog.parse("openrouter", body)
    assert [(r["id"], r["tier"]) for r in rows] == [("b/free:free", "free"), ("a/paid", "paid")]


def test_gemini_flash_is_free_and_pro_is_paid():
    body = {
        "models": [
            {"name": "models/gemini-2.5-pro", "supportedGenerationMethods": ["generateContent"]},
            {"name": "models/gemini-2.5-flash", "supportedGenerationMethods": ["generateContent"]},
            {"name": "models/text-embedding-004", "supportedGenerationMethods": ["embedContent"]},
        ]
    }
    tiers = {r["id"]: r["tier"] for r in model_catalog.parse("gemini", body)}
    assert tiers == {"gemini-2.5-flash": "free", "gemini-2.5-pro": "paid"}


def test_anthropic_prefers_sonnet():
    body = {"data": [{"id": "claude-haiku-x", "display_name": "Haiku"}, {"id": "claude-sonnet-x", "display_name": "Sonnet"}]}
    assert model_catalog.best("anthropic", model_catalog.parse("anthropic", body)) == "claude-sonnet-x"


def test_parse_survives_junk():
    assert model_catalog.parse("groq", "nope") == []
    assert model_catalog.parse("groq", {}) == []


def test_catalog_without_a_key_offers_suggestions_without_network(monkeypatch):
    monkeypatch.setattr(onboarding.requests, "get", lambda *a, **k: (_ for _ in ()).throw(AssertionError("no network")))
    cat = onboarding.catalog("anthropic")
    assert not cat["live"] and cat["models"] and all(m["tier"] == "paid" for m in cat["models"])


def test_check_swaps_a_retired_groq_model_for_a_working_one(monkeypatch):
    monkeypatch.setattr(onboarding.requests, "get", lambda *a, **k: _Resp(200, GROQ_LIST))
    res = onboarding.check_provider("groq", KEY, "llama-3.3-70b-versatile")
    assert res["ok"] and res["model"] == "openai/gpt-oss-120b" and "isn't offered" in res["message"]
    assert res["catalog"]["live"] and res["catalog"]["models"][0]["id"] == "openai/gpt-oss-120b"


def test_save_adopts_the_working_model(monkeypatch):
    monkeypatch.setattr(onboarding.requests, "get", lambda *a, **k: _Resp(200, GROQ_LIST))
    monkeypatch.setattr(config, "GROQ_MODEL", "llama-3.1-8b-instant")
    res = onboarding.save_providers({"keys": {"groq": KEY}, "order": ["groq", "gemini"]})
    assert res["ok"] and config.GROQ_MODEL == "openai/gpt-oss-120b"
    assert "GROQ_MODEL=openai/gpt-oss-120b" in config.ENV_FILE.read_text()


def test_check_reports_an_anthropic_account_without_credit(monkeypatch):
    monkeypatch.setattr(onboarding.requests, "get", lambda *a, **k: _Resp(200, {"data": [{"id": "claude-sonnet-5-5"}]}))
    monkeypatch.setattr(onboarding, "_probe", lambda *a, **k: (False, "credit"))
    res = onboarding.check_provider("anthropic", KEY, "claude-sonnet-5-5")
    assert not res["ok"] and "credit" in res["message"]


def test_probe_reads_billing_and_model_errors(monkeypatch):
    calls = iter(
        [
            _Resp(400, text='{"error":{"message":"Your credit balance is too low to access the Anthropic API."}}'),
            _Resp(404, text='{"error":{"code":"model_not_found"}}'),
            _Resp(200, {"choices": []}),
        ]
    )
    monkeypatch.setattr(onboarding.requests, "post", lambda *a, **k: next(calls))
    assert _REAL_PROBE("anthropic", KEY, "m", "") == (False, "credit")
    assert _REAL_PROBE("groq", KEY, "m", "https://x/v1") == (False, "model")
    assert _REAL_PROBE("groq", KEY, "m", "https://x/v1") == (True, "")


def test_runtime_heals_a_retired_groq_model_and_retries(monkeypatch):
    monkeypatch.setattr(config, "GROQ_API_KEY", KEY)
    monkeypatch.setattr(config, "GROQ_MODEL", "llama-3.3-70b-versatile")
    sent: list[str] = []
    ok_body = {"choices": [{"message": {"content": "hi"}}]}

    def post(url, payload, headers=None, timeout=None):
        sent.append(payload["model"])
        if payload["model"] == "llama-3.3-70b-versatile":
            return _Resp(404, text='{"error":{"message":"The model does not exist","code":"model_not_found"}}')
        return _Resp(200, ok_body)

    monkeypatch.setattr(providers, "_post", post)
    monkeypatch.setattr(model_catalog.requests, "get", lambda *a, **k: _Resp(200, GROQ_LIST))
    turn = providers.GroqProvider().complete("s", [{"role": "user", "text": "hi"}], [])
    assert turn.text == "hi" and sent == ["llama-3.3-70b-versatile", "openai/gpt-oss-120b"]
    assert config.GROQ_MODEL == "openai/gpt-oss-120b"


def test_claude_without_credit_hands_over_to_the_next_brain(monkeypatch):
    monkeypatch.setattr(config, "ANTHROPIC_API_KEY", KEY)
    monkeypatch.setattr(
        providers, "_post", lambda *a, **k: _Resp(400, text='{"error":{"message":"Your credit balance is too low"}}')
    )
    with pytest.raises(providers.ProviderUnavailable, match="credit"):
        providers.AnthropicProvider().complete("s", [{"role": "user", "text": "hi"}], [])


def test_brain_moves_on_after_a_hard_error():
    from app.providers import AssistantTurn, Brain, ProviderError

    class Fake:
        def __init__(self, name, out):
            self.name, self.out, self.configured, self.model = name, out, True, "m"

        def complete(self, *a):
            if isinstance(self.out, Exception):
                raise self.out
            return AssistantTurn(self.out, provider=self.name)

    brain = Brain(["ollama"])
    brain.providers = [Fake("groq", ProviderError("400 bad")), Fake("gemini", "ok")]
    assert brain.complete("s", [], []).text == "ok"
    brain.providers = [Fake("groq", ProviderError("400 bad"))]
    brain._benched_until.clear()
    with pytest.raises(ProviderError, match="400 bad"):
        brain.complete("s", [], [])


def test_claude_gets_the_right_image_type_for_pasted_pngs():
    msgs = providers.AnthropicProvider()._messages([{"role": "user", "text": "x", "image_b64": "iVBORw0KGgo="}])
    assert msgs[0]["content"][0]["source"]["media_type"] == "image/png"


def test_new_providers_are_registered_and_listed():
    brain = providers.Brain(["mistral", "cerebras", "grok", "together"])
    assert [p.name for p in brain.providers] == ["mistral", "cerebras", "xai", "together"]
    ids = {p["id"] for p in onboarding.providers_state()["providers"]}
    assert {"mistral", "cerebras", "xai", "together"} <= ids


def test_together_list_is_a_bare_array_with_free_models():
    body = [
        {"id": "meta-llama/Llama-3.3-70B-Instruct-Turbo-Free", "type": "chat"},
        {"id": "Qwen/Qwen2.5-72B-Instruct-Turbo", "type": "chat"},
        {"id": "BAAI/bge-large-en", "type": "embedding"},
    ]
    rows = model_catalog.parse("together", body)
    assert [(r["id"], r["tier"]) for r in rows] == [
        ("meta-llama/Llama-3.3-70B-Instruct-Turbo-Free", "free"),
        ("Qwen/Qwen2.5-72B-Instruct-Turbo", "paid"),
    ]


def test_mistral_drops_models_that_cannot_call_tools():
    body = {"data": [{"id": "mistral-medium-latest", "capabilities": {"function_calling": True}},
                     {"id": "old-thing", "capabilities": {"function_calling": False}}]}
    assert [r["id"] for r in model_catalog.parse("mistral", body)] == ["mistral-medium-latest"]


def test_the_tested_model_is_marked(monkeypatch):
    monkeypatch.setattr(onboarding.requests, "get", lambda *a, **k: _Resp(200, GROQ_LIST))
    res = onboarding.check_provider("groq", KEY, "qwen/qwen3-32b")
    checked = [r["id"] for r in res["catalog"]["models"] if r.get("checked")]
    assert res["ok"] and checked == ["qwen/qwen3-32b"]
