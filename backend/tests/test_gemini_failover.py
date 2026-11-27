import pytest

from app import config, providers
from app.providers import ProviderUnavailable


class Ok:
    status_code = 200
    ok = True
    text = ""
    headers: dict = {}

    def json(self):
        return {"candidates": [{"content": {"role": "model", "parts": [{"text": "hi"}]}}]}


@pytest.fixture(autouse=True)
def isolated_memory(monkeypatch):
    """Benching is saved to memory; keep these tests away from the real database and from each other."""
    from app import memory

    store: dict[str, str] = {}
    monkeypatch.setattr(memory, "kv_get", lambda k, d=None: store.get(k, d))
    monkeypatch.setattr(memory, "kv_set", lambda k, v: store.__setitem__(k, v))
    return store


def make(monkeypatch, models, slow):
    monkeypatch.setattr(config, "GEMINI_API_KEY", "k")
    monkeypatch.setattr(config, "LLM_TIMEOUT_SECONDS", 60)
    monkeypatch.setattr(config, "LLM_FAST_FAIL_SECONDS", 20)
    p = providers.GeminiProvider()
    p._candidates, p._good = list(models), ""
    monkeypatch.setattr(p, "_remember_good", lambda m: None)
    seen = []

    def fake_post(url, payload, headers=None, timeout=None):
        model = url.split("/models/")[1].split(":")[0]
        seen.append((model, timeout))
        if model in slow:
            raise ProviderUnavailable("generativelanguage.googleapis.com timed out", cooldown=20)
        return Ok()

    monkeypatch.setattr(providers, "_post", fake_post)
    return p, seen


def test_a_hung_model_is_given_up_on_quickly_and_the_last_one_gets_the_full_time(monkeypatch):
    p, seen = make(monkeypatch, ["m1", "m2", "m3"], slow={"m1", "m2"})
    turn = p.complete("sys", [{"role": "user", "text": "hi"}], [])
    assert turn.text == "hi" and turn.model == "m3"
    assert seen == [("m1", 20), ("m2", 20), ("m3", 60)]  # two hung models cost 40s, not 120s


def test_a_timed_out_model_is_skipped_on_the_next_call(monkeypatch):
    p, seen = make(monkeypatch, ["m1", "m2"], slow={"m1"})
    p.complete("sys", [{"role": "user", "text": "a"}], [])
    seen.clear()
    p.complete("sys", [{"role": "user", "text": "b"}], [])
    assert seen == [("m2", 60)]


def test_the_only_model_left_always_gets_the_full_timeout(monkeypatch):
    p, seen = make(monkeypatch, ["m1"], slow=set())
    p.complete("sys", [{"role": "user", "text": "a"}], [])
    assert seen == [("m1", 60)]


def test_fast_fail_never_exceeds_the_overall_timeout(monkeypatch):
    p, seen = make(monkeypatch, ["m1", "m2"], slow={"m1"})
    monkeypatch.setattr(config, "LLM_TIMEOUT_SECONDS", 10)
    p.complete("sys", [{"role": "user", "text": "a"}], [])
    assert seen[0] == ("m1", 10)


def test_a_timed_out_model_stays_skipped_after_a_restart(monkeypatch, isolated_memory):
    store = isolated_memory
    p, seen = make(monkeypatch, ["m1", "m2"], slow={"m1"})
    p.complete("sys", [{"role": "user", "text": "a"}], [])
    assert "m1" in store["gemini_benched"]
    restarted, seen2 = make(monkeypatch, ["m1", "m2"], slow=set())  # a new process, same saved state
    restarted.complete("sys", [{"role": "user", "text": "b"}], [])
    assert seen2 == [("m2", 60)]  # m1 was not tried again


def test_expired_benching_is_forgotten(monkeypatch, isolated_memory):
    import json
    import time

    isolated_memory["gemini_benched"] = json.dumps({"m1": time.time() - 5})
    p, seen = make(monkeypatch, ["m1", "m2"], slow=set())
    p.complete("sys", [{"role": "user", "text": "a"}], [])
    assert seen[0][0] == "m1"


def test_when_every_model_is_benched_the_one_that_returns_soonest_is_still_tried(monkeypatch):
    import time

    p, seen = make(monkeypatch, ["m1", "m2"], slow=set())
    p._bench_loaded = True
    p._benched = {"m1": time.time() + 900, "m2": time.time() + 60}
    turn = p.complete("sys", [{"role": "user", "text": "a"}], [])
    assert turn.model == "m2" and seen == [("m2", 60)]


def test_a_remembered_bench_is_capped_at_ten_minutes(monkeypatch, isolated_memory):
    import json
    import time

    p, _ = make(monkeypatch, ["m1", "m2"], slow={"m1"})
    p.complete("sys", [{"role": "user", "text": "a"}], [])
    saved = json.loads(isolated_memory["gemini_benched"])
    assert saved["m1"] <= time.time() + 601
