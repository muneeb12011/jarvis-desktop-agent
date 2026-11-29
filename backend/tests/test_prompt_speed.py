"""The system prompt stays fast: a stable, cacheable part first; long how-to sections only when the request needs them."""

from __future__ import annotations

from app import config, prompts, providers


def test_stable_part_does_not_change_between_steps():
    a = prompts.system_prompt(False, "open notepad")
    head, tail = prompts.split(a)
    assert "Now:" in tail and "Now:" not in head and "MEMORY" in tail
    assert prompts.split(prompts.system_prompt(False, "open notepad"))[0] == head
    assert prompts.CACHE_BREAK == providers.CACHE_BREAK
    assert prompts.CACHE_BREAK not in prompts.plain(a)


def test_long_sections_only_when_needed():
    simple = prompts.system_prompt(False, "open notepad")
    assert "BATCH WORK" not in simple and "YOUR USER'S CODE" not in simple and "PICTURES AND FORMS" not in simple
    assert "THE WORK LOOP" in simple and "SAFETY" in simple and "HOW YOU WORK" in simple
    assert "BATCH WORK" in prompts.system_prompt(False, "comment on 10 facebook posts")
    assert "SOCIAL MEDIA, LEADS AND OUTREACH" in prompts.system_prompt(False, "message these recruiters on linkedin")
    assert "YOUR USER'S CODE" in prompts.system_prompt(False, "fix the bug in my repo")
    assert "POWERSHELL" in prompts.system_prompt(False, "run this powershell command")
    assert "PICTURES AND FORMS" in prompts.system_prompt(False, "fill this form from the picture")
    full = prompts.system_prompt(False, "")
    assert all(x in full for x in ("BATCH WORK", "YOUR USER'S CODE", "PICTURES AND FORMS"))
    assert len(simple) < len(full) * 0.8


def test_anthropic_caches_the_stable_part(monkeypatch):
    monkeypatch.setattr(config, "ANTHROPIC_API_KEY", "sk-ant-test")
    seen = {}

    class Resp:
        status_code, ok, headers, text = 200, True, {}, ""

        def json(self):
            return {"model": "m", "content": [{"type": "text", "text": "ok"}]}

    monkeypatch.setattr(providers, "_post", lambda url, payload, headers=None, timeout=None: seen.update(payload=payload) or Resp())
    system = prompts.system_prompt(False, "open notepad")
    providers.AnthropicProvider().complete(system, [{"role": "user", "text": "open notepad"}], [])
    blocks = seen["payload"]["system"]
    assert blocks[0]["cache_control"] == {"type": "ephemeral"} and "Now:" in blocks[1]["text"]
    assert seen["payload"]["messages"][-1]["content"][-1]["cache_control"] == {"type": "ephemeral"}


def test_other_providers_get_plain_text():
    msgs = providers.OpenAIProvider()._messages("a" + providers.CACHE_BREAK + "b", [])
    assert msgs[0]["content"] == "a\n\nb"
