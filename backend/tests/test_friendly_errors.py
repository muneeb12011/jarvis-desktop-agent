"""Plain-language replies when the AI brain can't be reached."""

from app import friendly_errors as fe

ONLINE = lambda: True  # noqa: E731
OFFLINE = lambda: False  # noqa: E731


def test_offline_is_said_plainly():
    msg = ("No AI provider is available right now. gemini: Can't reach generativelanguage.googleapis.com"
           " | ollama: localhost:11434 timed out")
    out = fe.explain(msg, online=OFFLINE)
    assert "internet" in out and "googleapis" not in out


def test_online_but_service_down():
    out = fe.explain("No AI provider is available right now. gemini: generativelanguage.googleapis.com timed out",
                     online=ONLINE)
    assert out.startswith("Gemini isn't answering")


def test_quota_points_to_settings():
    out = fe.explain("No AI provider is available right now. gemini: Gemini busy (429)", online=ONLINE)
    assert "usage limit on Gemini" in out and "Settings" in out


def test_bad_key_wins_over_other_failures():
    msg = ("No AI provider is available right now. gemini: Gemini busy (429) | groq: Groq error 401: "
           '{"error":{"message":"Invalid API Key"}}')
    out = fe.explain(msg, online=ONLINE)
    assert out.startswith("Groq rejected my API key")


def test_single_provider_errors_without_prefix():
    out = fe.explain('Groq error 404: {"error":{"message":"The model `llama-3.1-8b-instant` does not exist",'
                     '"code":"model_not_found"}}', online=ONLINE)
    assert "no longer exists" in out and "Groq" in out
    out = fe.explain('Claude error 400: {"error":{"message":"Your credit balance is too low"}}', online=ONLINE)
    assert "no credit" in out and "Claude" in out


def test_only_local_ollama_down(monkeypatch):
    monkeypatch.setattr(fe, "_any_online_key", lambda: True)
    out = fe.explain("No AI provider is available right now. ollama: localhost:11434 timed out", online=ONLINE)
    assert "Ollama" in out and "isn't running" in out


def test_fresh_install_without_any_key_asks_for_one(monkeypatch):
    monkeypatch.setattr(fe, "_any_online_key", lambda: False)
    out = fe.explain("No AI provider is available right now. ollama: localhost:11434 timed out", online=ONLINE)
    assert "AI key" in out and "Settings, Brain" in out and "Ollama" not in out


def test_unknown_error_keeps_a_short_detail_without_json():
    out = fe.explain('Gemini returned nothing (SAFETY) {"huge": "json"}', online=ONLINE)
    assert out.startswith("I can't reach my language model right now.")
    assert "{" not in out and len(out) < 220


def test_two_different_problems_are_both_named():
    from app import friendly_errors as fe

    msg = ("No AI provider is available right now. gemini: gemini-3.5-flash-lite busy (429, retry in 37s) | "
           "groq: Groq error 401: Invalid API Key")
    out = fe.explain(msg, online=lambda: True)
    assert "Groq rejected my API key" in out and "Gemini has used up its free limit" in out
