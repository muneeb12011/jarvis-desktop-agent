"""Speech-to-text by purpose: dictation gets a punctuated hint and drops YouTube outros; the user's own words
(Settings > Listening > Words I use) are added to every hint."""

from __future__ import annotations

from app import config, voice


def test_dictation_uses_punctuated_hint_and_vocab(monkeypatch):
    seen = []
    monkeypatch.setattr(config, "STT_WORDS", "Muneeb, Shopify\nLahore", raising=False)
    monkeypatch.setattr(voice, "transcribe_fast", lambda wav: seen.append(voice._prompt_for("en")) or "Send it to Ali. Thanks for watching!")
    assert voice.transcribe_for(b"x", "dictate") == "Send it to Ali."
    assert seen[0].startswith(voice._DICTATE_PROMPTS["en"]) and seen[0].endswith(" Muneeb, Shopify, Lahore.")
    # outside dictation the normal hint comes back, and talk keeps its words untouched
    assert voice._prompt_for("en").startswith(voice._PROMPTS["en"])
    assert voice.transcribe_for(b"x", "talk").endswith("Thanks for watching!")


def test_no_vocab_means_plain_hints(monkeypatch):
    monkeypatch.setattr(config, "STT_WORDS", "", raising=False)
    assert voice._prompt_for("ur") == voice._PROMPTS["ur"]


def test_settings_store_stt_words(monkeypatch):
    from app import settings

    store = {}
    monkeypatch.setattr(config, "STT_WORDS", "", raising=False)  # restored afterwards, so other tests see no words
    monkeypatch.setattr(settings.memory, "kv_get", lambda k, d=None: store.get(k, d))
    monkeypatch.setattr(settings.memory, "kv_set", lambda k, v: store.__setitem__(k, v))
    cur = settings.update({"stt_words": "  Jarvis, Nova  "})
    assert cur["stt_words"] == "Jarvis, Nova" and config.STT_WORDS == "Jarvis, Nova"
