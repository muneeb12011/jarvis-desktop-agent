from app import latency


def setup_function():
    latency.reset()


def test_full_voice_turn_is_summarised():
    latency.mark("stt_start", 10.0)
    latency.mark("stt_done", 10.8)
    latency.mark("text_in", 10.81)
    latency.mark("reply", 13.2)
    latency.mark("tts_start", 13.25)
    latency.mark("tts_first", 13.85)
    latency.mark("tts_done", 15.0)
    turn = latency.recent()[-1]
    assert turn["stt_ms"] == 800
    assert turn["think_ms"] == 2390
    assert turn["tts_first_ms"] == 600
    assert turn["to_first_sound_ms"] == 3850
    assert turn["tts_total_ms"] == 1750


def test_typed_turn_has_no_stt():
    latency.mark("text_in", 1.0)
    latency.mark("reply", 2.0)
    latency.mark("tts_start", 2.0)
    latency.mark("tts_first", 2.5)
    turn = latency.recent()[-1]
    assert turn["stt_ms"] is None
    assert turn["to_first_sound_ms"] == 1500


def test_new_turn_does_not_inherit_old_marks():
    latency.mark("stt_start", 1.0)
    latency.mark("stt_done", 2.0)
    latency.mark("stt_start", 50.0)
    latency.mark("stt_done", 50.5)
    latency.mark("text_in", 50.5)
    latency.mark("reply", 51.0)
    latency.mark("tts_start", 51.0)
    latency.mark("tts_first", 51.2)
    assert latency.recent()[-1]["stt_ms"] == 500


def test_unknown_stage_is_ignored():
    latency.mark("banana")
    assert latency.recent() == []


def test_typed_turn_after_a_voice_turn_does_not_inherit_stt():
    latency.mark("stt_start", 1.0)
    latency.mark("stt_done", 1.5)
    latency.mark("text_in", 1.5)
    latency.mark("text_in", 20.0)
    latency.mark("reply", 21.0)
    latency.mark("tts_start", 21.0)
    latency.mark("tts_first", 21.4)
    assert latency.recent()[-1]["stt_ms"] is None


def test_reply_spoken_in_pieces_is_one_turn():
    latency.mark("text_in", 1.0)
    latency.mark("reply", 1.5)
    for t in (1.5, 2.5, 3.5):
        latency.mark("tts_start", t)
        latency.mark("tts_first", t + 0.3)
    assert len(latency.recent()) == 1
    assert latency.recent()[0]["tts_first_ms"] == 300
