import asyncio
import os
import subprocess
import sys
import types
from pathlib import Path
from types import SimpleNamespace

import pytest

from app import config, languages, talk, voice

BACKEND = Path(__file__).parents[1]


# ------------------------------------------------------------------ cutting a sentence into Urdu and English


def test_a_mixed_sentence_is_cut_into_runs_by_script():
    runs = languages.split_by_script("ہاں جی، ہو گیا۔ Chrome کھل گیا ہے۔")
    assert [s for s, _ in runs] == ["ur", "en", "ur"]
    assert runs[1][1].strip() == "Chrome"
    assert "".join(t for _, t in runs) == "ہاں جی، ہو گیا۔ Chrome کھل گیا ہے۔"  # nothing is lost


def test_numbers_and_punctuation_stay_with_the_run_they_are_in():
    runs = languages.split_by_script("کل کا ٹوٹل 250 روپے ہے۔")
    assert [s for s, _ in runs] == ["ur"] and "250" in runs[0][1]
    assert languages.split_by_script("It's done.") == [("en", "It's done.")]


def test_text_with_no_letters_gives_nothing_to_speak_but_does_not_crash():
    assert languages.split_by_script("") == []
    assert languages.split_by_script("...") == [("en", "...")]


def test_has_urdu():
    assert languages.has_urdu("فولڈر بناؤ") and not languages.has_urdu("make a folder")


# ------------------------------------------------------------------ the instruction the model gets


def test_the_prompt_asks_for_urdu_script_when_the_reply_is_spoken(monkeypatch):
    monkeypatch.setattr(config, "LANGUAGE", "ur")
    spoken = languages.rules(spoken=True)
    assert "Urdu script" in spoken and "Never write Urdu in Roman letters" in spoken and "never translated" in spoken
    typed = languages.rules(spoken=False)
    assert "Urdu script" in typed and "Never write Urdu in Roman letters" in typed


def test_urdu_mode_asks_for_real_urdu_not_a_mix(monkeypatch):
    monkeypatch.setattr(config, "LANGUAGE", "ur")
    rule = languages.rules(spoken=True)
    assert "proper, natural Urdu" in rule and "not Hindi" in rule and "natural mix" not in rule


def test_short_english_inside_urdu_is_read_by_the_urdu_voice():
    assert languages.speech_runs("جی، ہو گیا۔ Chrome کھل گیا ہے۔") == [("ur", "جی، ہو گیا۔ Chrome کھل گیا ہے۔")]
    runs = languages.speech_runs("ٹھیک ہے، I will open the quarterly sales report now for you.")
    assert [s for s, _ in runs] == ["ur", "en"]
    assert languages.speech_runs("Opened Chrome.") == [("en", "Opened Chrome.")]


def test_english_only_mode_still_answers_urdu_in_kind(monkeypatch):
    monkeypatch.setattr(config, "LANGUAGE", "en")
    assert "Urdu" in languages.rules(spoken=True)


def test_talk_mode_carries_the_language_rule(monkeypatch):
    monkeypatch.setattr(config, "LANGUAGE", "ur")
    assert "Urdu script" in talk.system_prompt()


# ------------------------------------------------------------------ speaking each part with its own voice


class FakeEdge:
    """Stands in for edge_tts: records what was asked and returns the voice name as the 'audio'."""

    calls: list[tuple[str, str]] = []
    broken: set[str] = set()

    class Communicate:
        def __init__(self, text, voice, rate=None):
            self.text, self.voice = text, voice
            FakeEdge.calls.append((voice, text))

        async def stream(self):
            if self.voice in FakeEdge.broken:
                raise RuntimeError("no such voice")
            yield {"type": "audio", "data": f"<{self.voice}>".encode()}


@pytest.fixture
def edge(monkeypatch):
    FakeEdge.calls, FakeEdge.broken = [], set()
    monkeypatch.setitem(sys.modules, "edge_tts", types.SimpleNamespace(Communicate=FakeEdge.Communicate))
    monkeypatch.setattr(config, "TTS_VOICE", "en-IN-PrabhatNeural")
    monkeypatch.setattr(config, "TTS_VOICE_UR", "ur-PK-AsadNeural")
    return FakeEdge


def test_each_language_run_is_spoken_by_its_own_voice_in_order(edge):
    # A one-word app name stays with the Urdu voice; a whole English sentence gets the English voice.
    audio = asyncio.run(voice.synthesize("ہاں جی، Chrome کھل گیا ہے۔"))
    assert audio == b"<ur-PK-AsadNeural>"
    edge.calls.clear()
    audio = asyncio.run(voice.synthesize("ہاں جی، I opened the quarterly sales report for you. ٹھیک ہے؟"))
    assert audio == b"<ur-PK-AsadNeural><en-IN-PrabhatNeural><ur-PK-AsadNeural>"
    assert [v for v, _ in edge.calls] == ["ur-PK-AsadNeural", "en-IN-PrabhatNeural", "ur-PK-AsadNeural"]


def test_plain_english_uses_one_call_and_the_voice_you_picked(edge):
    asyncio.run(voice.synthesize("It's done.", voice="en-GB-SoniaNeural"))
    assert edge.calls == [("en-GB-SoniaNeural", "It's done.")]


def test_a_voice_that_does_not_exist_falls_back_instead_of_going_silent(edge):
    edge.broken = {"ur-PK-AsadNeural"}
    audio = asyncio.run(voice.synthesize("ہو گیا۔"))
    assert audio == b"<ur-PK-UzmaNeural>"  # the other Urdu voice: an English voice can't read Urdu script


def test_punctuation_alone_is_not_sent_to_the_voice(edge):
    assert asyncio.run(voice.synthesize("...")) == b""
    assert edge.calls == []


# ------------------------------------------------------------------ hearing Urdu


class FakeModel:
    def __init__(self, detected, probs=()):
        self.info = SimpleNamespace(language=detected, all_language_probs=list(probs))
        self.languages = []

    def transcribe(self, audio, language=None, **kw):
        self.languages.append(language)
        return [SimpleNamespace(text=f"[{language}]")], self.info


def test_english_mode_is_forced_to_english_as_before(monkeypatch):
    monkeypatch.setattr(config, "LANGUAGE", "en")
    m = FakeModel("en")
    assert voice._whisper_text(m, b"") == "[en]" and m.languages == ["en"]


def test_urdu_mode_is_forced_to_urdu(monkeypatch):
    monkeypatch.setattr(config, "LANGUAGE", "ur")
    m = FakeModel("ur")
    voice._whisper_text(m, b"")
    assert m.languages == ["ur"]


def test_there_is_no_mixed_mode_speech_is_heard_as_the_language_picked(monkeypatch):
    monkeypatch.setattr(config, "LANGUAGE", "en")
    m = FakeModel("ur", [("ur", 0.6), ("en", 0.4)])  # short English the model would have guessed as Urdu
    voice._whisper_text(m, b"")
    assert m.languages == ["en"]


def test_an_english_only_whisper_model_is_not_used_for_urdu(monkeypatch):
    src = (BACKEND / "app" / "voice.py").read_text(encoding="utf-8")
    assert 'name.endswith(".en")' in src and "name[:-3]" in src


# ------------------------------------------------------------------ settings


def env_result(**env):
    code = (
        # The developer's own backend/.env must not decide what the defaults are (it did on the PC).
        "import dotenv; dotenv.load_dotenv = lambda *a, **k: False; "
        "from app import config; print(config.LANGUAGE, config.WHISPER_MODEL, config.TTS_VOICE, repr(config.address()))"
    )
    out = subprocess.run(
        [sys.executable, "-c", code],
        cwd=BACKEND,
        # conftest already loaded backend/.env into os.environ, so its JARVIS_* keys are dropped here too.
        env={**{k: v for k, v in os.environ.items() if not k.startswith("JARVIS_")},
             "JARVIS_DATA_DIR": str(BACKEND / "tests"), **env},
        capture_output=True,
        text=True,
        check=True,
    )
    return out.stdout.split()


def test_defaults_stay_english_with_a_warmer_voice():
    lang, model, voice_name, _ = env_result(JARVIS_LANGUAGE="", JARVIS_USER_NAME="", JARVIS_USER_TITLE="")
    assert (lang, model, voice_name) == ("en", "base.en", "en-US-AndrewNeural")


def test_the_address_is_never_empty_because_other_code_builds_sentences_with_it():
    assert (
        env_result(JARVIS_USER_NAME="", JARVIS_USER_TITLE="")[3] == "'sir'"
    )  # the old fallback, only when no name is set
    assert env_result(JARVIS_USER_NAME="Sam", JARVIS_USER_TITLE="")[3] == "'Sam'"
    assert env_result(JARVIS_USER_NAME="Sam", JARVIS_USER_TITLE="boss")[3] == "'boss'"


def test_urdu_switches_to_a_multilingual_model_and_an_indian_english_voice():
    lang, model, voice_name, _ = env_result(JARVIS_LANGUAGE="ur")
    assert (lang, model, voice_name) == ("ur", "small", "en-IN-PrabhatNeural")


def test_an_old_mixed_setting_becomes_english():
    assert env_result(JARVIS_LANGUAGE="mix")[0] == "en"


def test_an_unknown_language_falls_back_to_english():
    assert env_result(JARVIS_LANGUAGE="klingon")[0] == "en"
