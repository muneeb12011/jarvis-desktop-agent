"""audio_front: the optional Rust audio front end and its pass-through fallback."""

import io
import wave

import pytest

from app import audio_front


def _wav(pcm: bytes = b"\x10\x00" * 8000, rate: int = 16000, channels: int = 1) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(channels)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(pcm)
    return buf.getvalue()


class FakeNative:
    def __init__(self, accepted=True, level=-20.0, fail=False):
        self.accepted, self.level, self.fail, self.calls = accepted, level, fail, []

    def process(self, pcm, rate, user_level_db=None, **kw):
        if self.fail:
            raise RuntimeError("boom")
        self.calls.append((rate, user_level_db, kw))
        return {
            "accepted": self.accepted,
            "reason": "ok" if self.accepted else "far_speech",
            "pcm": pcm[: len(pcm) // 2] if self.accepted else b"",
            "speech_ms": 500.0,
            "near_ms": 400.0 if self.accepted else 0.0,
            "noise_db": -50.0,
            "level_db": self.level,
            "speech_level_db": self.level,
        }


@pytest.fixture(autouse=True)
def _reset(monkeypatch):
    monkeypatch.delenv("JARVIS_AUDIO_FRONT", raising=False)
    monkeypatch.delenv("JARVIS_NEAR_DB", raising=False)
    audio_front.reset_for_tests()
    yield
    audio_front.reset_for_tests()


def test_without_native_module_audio_passes_through(monkeypatch):
    monkeypatch.setattr(audio_front, "_native", None)
    wav = _wav()
    assert audio_front.clean(wav, "talk") == (wav, True)
    assert not audio_front.available()
    assert audio_front.status().startswith("python")


def test_far_only_clip_is_dropped(monkeypatch):
    monkeypatch.setattr(audio_front, "_native", FakeNative(accepted=False))
    assert audio_front.clean(_wav(), "talk") == (b"", False)


def test_kept_clip_is_rewrapped_as_wav_and_level_is_learned(monkeypatch):
    fake = FakeNative(level=-20.0)
    monkeypatch.setattr(audio_front, "_native", fake)
    out, heard = audio_front.clean(_wav(), "command")
    assert heard
    with wave.open(io.BytesIO(out)) as w:
        assert (w.getnchannels(), w.getsampwidth(), w.getframerate(), w.getnframes()) == (1, 2, 16000, 4000)
    assert fake.calls[0][1] is None  # nothing learned before the first clip
    audio_front.clean(_wav(), "talk")
    assert fake.calls[1][1] == -20.0


def test_learning_moves_slowly(monkeypatch):
    monkeypatch.setattr(audio_front, "_native", FakeNative(level=-20.0))
    audio_front.clean(_wav(), "talk")
    monkeypatch.setattr(audio_front, "_native", FakeNative(level=-60.0))
    audio_front.clean(_wav(), "talk")
    assert audio_front._user_level == -26.0  # one clip moves it at most 6 dB


def test_dictation_and_switch_off_skip_the_gate(monkeypatch):
    fake = FakeNative(accepted=False)
    monkeypatch.setattr(audio_front, "_native", fake)
    wav = _wav()
    assert audio_front.clean(wav, "dictate") == (wav, True)
    monkeypatch.setenv("JARVIS_AUDIO_FRONT", "0")
    assert audio_front.clean(wav, "talk") == (wav, True)
    assert fake.calls == []


def test_failure_or_odd_format_falls_back(monkeypatch):
    monkeypatch.setattr(audio_front, "_native", FakeNative(fail=True))
    wav = _wav()
    assert audio_front.clean(wav, "talk") == (wav, True)
    stereo = _wav(channels=2)
    monkeypatch.setattr(audio_front, "_native", FakeNative(accepted=False))
    assert audio_front.clean(stereo, "talk") == (stereo, True)
    assert audio_front.clean(b"not a wav", "talk") == (b"not a wav", True)


def test_near_db_setting_is_clamped(monkeypatch):
    fake = FakeNative()
    monkeypatch.setattr(audio_front, "_native", fake)
    monkeypatch.setenv("JARVIS_NEAR_DB", "99")
    audio_front.clean(_wav(), "talk")
    assert fake.calls[0][2]["near_db"] == 40.0


def test_real_native_module_if_built():
    native = pytest.importorskip("jarvis_audio")
    silence = _wav(b"\x00\x00" * 16000)
    with wave.open(io.BytesIO(silence)) as w:
        out = native.process(w.readframes(w.getnframes()), 16000, None)
    assert out["accepted"] is False and out["reason"] == "no_speech"
