"""'Zuvo' must not be misheard: spellings, the opening-name fix, hints, and that nothing else is rewritten."""

import pytest

from app import config, voice, wakeword


@pytest.mark.parametrize(
    "heard,fixed",
    [
        ("Hey Zoovo, open Chrome", "Hey Zuvo, open Chrome"),
        ("zubo stop", "Zuvo stop"),
        ("Zu vo kya haal hai", "Zuvo kya haal hai"),
        ("Zoo-vo, what time is it?", "Zuvo, what time is it?"),
        ("okay zoo vo what time", "okay Zuvo what time"),
        ("Suvo", "Zuvo"),
        ("Juvo open notepad", "Zuvo open notepad"),
        ("ZUVU!", "Zuvo!"),
        ("zuvo's back", "Zuvo's back"),
        ("زُوو کروم کھولو", "Zuvo کروم کھولو"),
        ("ارے ذوو سنو", "ارے Zuvo سنو"),
        ("سنو زوو، فولڈر بناؤ", "سنو Zuvo، فولڈر بناؤ"),
        ("  Hey, Zuvva.", "  Hey, Zuvo."),
    ],
)
def test_misheard_name_at_the_start_becomes_zuvo(heard, fixed):
    assert wakeword.canonical(heard) == fixed


@pytest.mark.parametrize(
    "text",
    [
        "subah bakhair",  # good morning
        "The zoo was closed",
        "So what",
        "Java is great",
        "open the zoo video",
        "I told Zuvo yesterday",  # not at the start: left alone
        "send it to zubo@example.com later",
        "",
        "سب ٹھیک ہے",
        "Zuvo open",  # already right
    ],
)
def test_other_words_are_never_rewritten(text):
    assert wakeword.canonical(text) == text


def test_flag_off_passes_text_through(monkeypatch):
    monkeypatch.setenv("JARVIS_WAKE_FIX", "off")
    assert wakeword.canonical("Hey Zoovo") == "Hey Zoovo"


def test_aliases_include_spellings_and_your_own(monkeypatch):
    monkeypatch.setattr(config, "WAKE_ALIASES", ["zuuvo bhai"])
    a = wakeword.aliases()
    assert a[0] == "zuuvo bhai" and "zoovo" in a and "زوو" in a and len(a) == len(set(a))


def test_every_listed_spelling_is_recognised():
    for s in wakeword.LATIN + wakeword.URDU:
        assert wakeword.is_name(s), s


def test_hints_name_zuvo_in_both_scripts(monkeypatch):
    monkeypatch.setattr(config, "LANGUAGE", "mix")
    monkeypatch.setattr(config, "GEMINI_API_KEY", "")
    assert "زوو" in wakeword.hint() and "Zuvo" in wakeword.hint()
    assert "Zuvo" in voice._gemini_prompt() and "زوو" in voice._gemini_prompt()
    for lang in (None, "en", "ur"):
        assert "Zuvo" in voice._prompt_for(lang) or "زوو" in voice._prompt_for(lang)
        assert "Nova" not in voice._prompt_for(lang)


def test_the_name_survives_a_long_words_i_use_list(monkeypatch):
    monkeypatch.setattr(config, "STT_WORDS", ", ".join(f"word{i}" for i in range(60)))
    hint = voice._vocab_hint()
    assert hint.strip().startswith("Zuvo,") and hint.count(",") <= 29


def test_stt_endpoint_fixes_the_name_but_not_dictation(monkeypatch):
    from fastapi.testclient import TestClient

    from app import audio_front, main

    monkeypatch.setattr(audio_front, "clean", lambda audio, mode: (audio, True))
    monkeypatch.setattr(voice, "transcribe_for", lambda audio, mode: "Hey Zoovo, open Chrome")
    monkeypatch.setattr(voice, "transcribe", lambda audio: "Zoovo stop")
    client = TestClient(main.app)
    h = {"X-Jarvis-Token": config.AUTH_TOKEN}
    assert client.post("/stt?mode=command", content=b"RIFF", headers=h).json()["text"] == "Hey Zuvo, open Chrome"
    assert client.post("/stt?mode=wake", content=b"RIFF", headers=h).json()["text"] == "Zuvo stop"
    assert client.post("/stt?mode=dictate", content=b"RIFF", headers=h).json()["text"] == "Hey Zoovo, open Chrome"


def test_hud_wake_list_still_has_the_zuvo_spellings():
    from pathlib import Path

    src = (Path(__file__).resolve().parents[2] / "frontend" / "src" / "renderer.ts")
    if not src.exists():
        pytest.skip("front-end sources not present")
    text = src.read_text(encoding="utf-8")
    assert "WAKE_ZUVO" in text and "applyName(m.name, m.wake_aliases)" in text


def test_another_assistant_name_is_not_rewritten_to_zuvo(monkeypatch):
    monkeypatch.setattr(config, "ASSISTANT_NAME", "Jarvis")
    assert wakeword.canonical("Hey Zoovo, open Chrome") == "Hey Zoovo, open Chrome"
    assert "Jarvis" in wakeword.hint()
