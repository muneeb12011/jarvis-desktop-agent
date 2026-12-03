"""A free plan's per-request token limit (Groq): a key that passes Test must still answer real messages."""

import json

from app import config, friendly_errors, providers


class R:
    def __init__(self, code, body):
        self.status_code, self._b, self.headers = code, body, {}
        self.text = json.dumps(body)
        self.ok = code < 400

    def json(self):
        return self._b


def _big_tools(n=50):
    return [providers.ToolSpec(name=f"tool_{i}", description=("Does a useful thing on the PC. " * 12),
                               parameters={"type": "object", "properties": {"a": {"type": "string", "description": "x" * 200}}})
            for i in range(n)]


def test_too_big_request_is_shrunk_to_the_limit_and_answered(monkeypatch):
    monkeypatch.setattr(config, "GROQ_API_KEY", "gsk_test_1234567890")
    providers._SIZE_LIMITS.clear()
    sent = []

    def post(url, payload, headers=None, timeout=None):
        sent.append(payload)
        need = providers._tokens({k: payload[k] for k in ("messages", "tools") if k in payload}) + int(payload.get("max_tokens") or 8192)
        if need > 8000:
            return R(413, {"error": {"message": f"Request too large for model `m` on tokens per minute (TPM): Limit 8000, Requested {need}, please reduce your message size and try again."}})
        return R(200, {"model": "m", "choices": [{"message": {"role": "assistant", "content": "hi"}}], "usage": {}})

    monkeypatch.setattr(providers, "_post", post)
    p = providers.GroqProvider()
    turn = p.complete("You are Zuvo. " * 600, [{"role": "user", "text": "hello"}], _big_tools())
    assert turn.text == "hi" and len(sent) == 2
    # The limit is remembered: the next request is shrunk before it is sent.
    sent.clear()
    p.complete("You are Zuvo. " * 600, [{"role": "user", "text": "hello"}], _big_tools())
    assert len(sent) == 1


def test_a_request_that_fits_is_not_changed():
    payload = {"model": "m", "messages": [{"role": "system", "content": "short"}, {"role": "user", "content": "hi"}]}
    out = providers.fit_payload(payload, 8000)
    assert out["messages"] == payload["messages"]


def test_plain_words_for_a_plan_that_is_too_small():
    msg = "No AI provider is available right now. groq: Groq: request too big for the plan (m allows 6000 tokens a request)."
    out = friendly_errors.explain(msg, online=lambda: True)
    assert "Groq" in out and "free plan" in out and "Settings, Brain" in out
