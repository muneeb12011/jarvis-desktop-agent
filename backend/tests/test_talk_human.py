"""Talk sounds and looks like a person: the voice and the face follow how each sentence feels."""

import asyncio
import base64

from app import config, talk


def test_emotion_cues():
    assert talk.emotion("Oh no, I'm sorry to hear that.") == "concerned"
    assert talk.emotion("Wow, really?") == "surprised"
    assert talk.emotion("Haha, that's a good one.") == "amused"
    assert talk.emotion("That's great news!") == "happy"
    assert talk.emotion("What time works for you?") == "curious"
    assert talk.emotion("The file is in Downloads.") == "neutral"


def test_prosody_builds_on_the_chosen_speed(monkeypatch):
    monkeypatch.setattr(config, "TTS_RATE", "+8%")
    assert talk.prosody("That's great news!") == {"rate": "+12%", "pitch": "+6Hz"}
    assert talk.prosody("Oh no, I'm sorry.") == {"rate": "+0%", "pitch": "-5Hz"}
    assert talk.prosody("Okay.") == {"rate": "+8%", "pitch": "+0Hz"}


def test_persona_is_humanlike_but_honest():
    p = talk.system_prompt("Ali")
    assert "personality" in p and "AI assistant" in p and "earlier in this conversation" in p
