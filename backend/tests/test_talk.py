import asyncio

import pytest

from app import config, talk


def chunks(pieces):
    p = talk.TalkParser()
    out = []
    for piece in pieces:
        out += p.feed(piece)
    rest, task = p.finish()
    return out + rest, task


def test_splits_into_sentences_as_text_streams_in():
    out, task = chunks(["Hey there. ", "I can ", "do that for you", ". It takes a sec", "ond!"])
    assert out == ["Hey there.", "I can do that for you.", "It takes a second!"]
    assert task is None


def test_first_chunk_breaks_early_at_a_comma():
    out, _ = chunks(["Well, that's a long one to think about, ", "but here we go. Done."])
    assert out[0].endswith("about,")


def test_decimals_and_abbreviations_do_not_split():
    out, _ = chunks(["Ask Dr. Khan about 3.5 apples e.g. green ones. Okay."])
    assert out == ["Ask Dr. Khan about 3.5 apples e.g. green ones.", "Okay."]


def test_task_marker_is_never_spoken_even_when_split_across_pieces():
    out, task = chunks(["On it. [", "[task: open the downloads", " folder]]"])
    assert out == ["On it."]
    assert task == "open the downloads folder"


def test_unfinished_marker_still_yields_the_task():
    out, task = chunks(["Give me a minute. [[task: find my invoices"])
    assert out == ["Give me a minute."]
    assert task == "find my invoices"


def test_single_bracket_in_speech_is_kept():
    out, _ = chunks(["Press the [ key. Fine."])
    assert out == ["Press the [ key.", "Fine."]


class FakeProvider:
    name = "groq"
    label = "Groq"
    model = "m"
    configured = True


class FakeBrain:
    providers = [FakeProvider()]


def fake_stream(pieces):
    def stream(provider, system, messages, stop):
        yield from pieces

    return stream


def run(pieces, synth=None):
    events = []

    async def emit(e):
        events.append(e)

    async def default_synth(text):
        return b"mp3:" + text.encode()

    session = talk.TalkSession()
    task = asyncio.run(talk.run_turn(FakeBrain(), session, "hello", emit, synth or default_synth, fake_stream(pieces)))
    return events, task, session


def test_turn_streams_chunks_in_order_and_remembers():
    events, task, session = run(["Hi. ", "How are you? ", "I'm here."])
    got = [e for e in events if e["type"] == "talk_chunk"]
    assert [e["seq"] for e in got] == [0, 1, 2]
    assert [e["text"] for e in got] == ["Hi.", "How are you?", "I'm here."]
    assert all(e["audio"] for e in got)
    assert events[0] == {"type": "talk_state", "state": "thinking"}
    assert events[-1]["type"] == "talk_done" and events[-1]["text"] == "Hi. How are you? I'm here."
    assert task is None
    assert list(session.turns)[-1]["text"] == "Hi. How are you? I'm here."


def test_turn_returns_task_for_the_agent():
    _events, task, _ = run(["On it. [[task: move my invoices to D:\\Work]]"])
    assert task == "move my invoices to D:\\Work"


def test_failed_speech_still_sends_the_text():
    async def broken(text):
        raise RuntimeError("no internet")

    events, _task, _ = run(["Hello there friend."], synth=broken)
    chunk = next(e for e in events if e["type"] == "talk_chunk")
    assert chunk["audio"] is None and chunk["text"] == "Hello there friend."


def test_model_failure_before_any_speech_is_reported():
    def boom(provider, system, messages, stop):
        raise RuntimeError("down")
        yield  # pragma: no cover

    events = []

    async def emit(e):
        events.append(e)

    asyncio.run(talk.run_turn(FakeBrain(), talk.TalkSession(), "hi", emit, None, boom))
    assert any(e["type"] == "talk_error" for e in events)


def test_barge_in_cancels_cleanly():
    import threading

    gate = threading.Event()

    def slow(provider, system, messages, stop):
        yield "First sentence here. "
        gate.wait(2)
        yield "Never spoken."

    async def main():
        async def emit(e):
            pass

        t = asyncio.create_task(talk.run_turn(FakeBrain(), talk.TalkSession(), "hi", emit, None, slow))
        await asyncio.sleep(0.2)
        t.cancel()
        with pytest.raises(asyncio.CancelledError):
            await t
        gate.set()

    asyncio.run(main())


def test_pick_provider_prefers_fast_ones_and_respects_override(monkeypatch):
    class P:
        def __init__(self, name):
            self.name, self.configured = name, True

    brain = type("B", (), {"providers": [P("anthropic"), P("groq"), P("gemini")]})()
    assert talk.pick_provider(brain).name == "groq"
    monkeypatch.setattr(config, "_get", lambda k, d="": "gemini" if k == "JARVIS_TALK_PROVIDER" else d)
    assert talk.pick_provider(brain).name == "gemini"


def test_talk_messages_are_accepted_by_the_schema():
    from app import schemas

    assert isinstance(schemas.parse_client_message({"type": "talk", "text": "hi"}), schemas.TalkMessage)
    assert isinstance(schemas.parse_client_message({"type": "talk_stop"}), schemas.TalkStopMessage)


def test_talk_prompt_uses_the_configured_name(monkeypatch):
    monkeypatch.setattr(config, "ASSISTANT_NAME", "Mushir")
    prompt = talk.system_prompt()
    assert prompt.startswith("You are Mushir,") and "Jarvis" not in prompt


def test_name_settings_have_safe_defaults():
    assert config.ASSISTANT_NAME
    assert isinstance(config.WAKE_ALIASES, list)


# ------------------------------------------------------------------ faster, more personal talk


@pytest.fixture(autouse=True)
def _fresh_bench():
    talk._benched.clear()
    yield
    talk._benched.clear()


class NamedProvider:
    def __init__(self, name):
        self.name, self.label, self.model, self.configured = name, name, "m", True


def test_a_failing_model_hands_over_to_the_next_one_without_a_gap():
    brain = type("B", (), {"providers": [NamedProvider("groq"), NamedProvider("gemini")]})()
    used = []

    def stream(provider, system, messages, stop):
        used.append(provider.name)
        if provider.name == "groq":
            raise RuntimeError("401 invalid key")
        yield "Hello from the backup."

    events = []

    async def emit(e):
        events.append(e)

    async def synth(text):
        return b"x"

    asyncio.run(talk.run_turn(brain, talk.TalkSession(), "hi", emit, synth, stream))
    assert used == ["groq", "gemini"]
    assert not any(e["type"] == "talk_error" for e in events)
    assert events[-1]["text"] == "Hello from the backup."
    # The broken one goes to the back of the line for the next turns.
    assert talk.pick_provider(brain).name == "gemini"


def test_a_model_that_fails_mid_answer_does_not_start_a_second_answer():
    brain = type("B", (), {"providers": [NamedProvider("groq"), NamedProvider("gemini")]})()
    used = []

    def stream(provider, system, messages, stop):
        used.append(provider.name)
        yield "Half a thought. "
        raise RuntimeError("dropped")

    async def emit(e):
        pass

    async def synth(text):
        return b"x"

    asyncio.run(talk.run_turn(brain, talk.TalkSession(), "hi", emit, synth, stream))
    assert used == ["groq"]


def test_talk_prompt_knows_who_it_is_talking_to(monkeypatch):
    monkeypatch.setattr(config, "USER_NAME", "Sam")
    monkeypatch.setattr(config, "USER_TITLE", "boss")
    monkeypatch.setattr(config, "USER_STACK", "Python, FastAPI, Electron", raising=False)
    from app import memory

    monkeypatch.setattr(memory, "get_facts", lambda limit=40: ["Runs a small agency"])
    prompt = talk.system_prompt()
    assert "talking out loud with Sam" in prompt
    assert '"boss"' in prompt and "Python, FastAPI, Electron" in prompt and "Runs a small agency" in prompt


def test_talk_prompt_survives_a_broken_memory(monkeypatch):
    from app import memory

    def broken(limit=40):
        raise RuntimeError("db locked")

    monkeypatch.setattr(memory, "get_facts", broken)
    assert talk.system_prompt().startswith("You are ")


def test_a_long_first_clause_starts_speaking_before_the_full_stop():
    p = talk.TalkParser()
    out = p.feed("So the thing about building a voice agent that feels natural is mostly about how quickly it reacts ")
    assert out and len(out[0]) <= 90


def test_prewarm_never_raises(monkeypatch):
    brain = type("B", (), {"providers": [NamedProvider("groq")]})()
    brain.providers[0].base = "https://127.0.0.1:9"
    talk._last_warm.clear()
    talk.prewarm(brain)  # runs in the background; must not raise
    talk.prewarm(brain)  # throttled


def test_fast_stt_falls_back_to_local_when_groq_fails(monkeypatch):
    import io
    import wave

    from app import voice

    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(16000)
        w.writeframes(b"\0\0" * 16000)
    wav = buf.getvalue()
    monkeypatch.setattr(config, "GROQ_API_KEY", "gsk_test", raising=False)
    monkeypatch.setattr(voice, "_groq_failed_at", -1e9)

    def groq_down(_wav):
        raise RuntimeError("503")

    monkeypatch.setattr(voice, "_groq_transcribe", groq_down)
    monkeypatch.setattr(voice, "transcribe", lambda _wav: "local words")
    assert voice.transcribe_fast(wav) == "local words"
    assert voice.fast_stt_name() == "local"  # stays local for a while after a failure
    monkeypatch.setattr(voice, "_groq_transcribe", lambda _wav: "Thank you.")
    monkeypatch.setattr(voice, "_groq_failed_at", -1e9)
    assert voice.transcribe_fast(wav) == ""  # a Whisper hallucination on silence is dropped


# ------------------------------------------------------------------ streamed speech


def run_streamed(pieces, synth_stream):
    events = []

    async def emit(e):
        events.append(e)

    asyncio.run(
        talk.run_turn(FakeBrain(), talk.TalkSession(), "hi", emit, None, fake_stream(pieces), synth_stream=synth_stream)
    )
    return events


def test_speech_is_streamed_in_pieces_in_order():
    async def synth_stream(text):
        for i in range(3):
            await asyncio.sleep(0)
            yield (text[:1] * 2000) .encode() + bytes([i]) * 2000

    events = run_streamed(["One. ", "Two."], synth_stream)
    audio = [e for e in events if e["type"] in ("talk_chunk", "talk_audio")]
    seqs = [e["seq"] for e in audio]
    assert seqs == sorted(seqs)  # sentence 0 finishes before sentence 1 starts
    firsts = [e for e in audio if e["type"] == "talk_chunk"]
    assert [e["text"] for e in firsts] == ["One.", "Two."] and all(e["stream"] for e in firsts)
    finals = [e for e in audio if e.get("final")]
    assert [e["seq"] for e in finals] == [0, 1]
    assert any(e["type"] == "talk_audio" and e["audio"] for e in audio)  # more than one piece per sentence
    assert events[-1]["type"] == "talk_done"


def test_streamed_speech_that_fails_falls_back_to_the_system_voice():
    async def synth_stream(text):
        raise RuntimeError("offline")
        yield b""  # pragma: no cover

    events = run_streamed(["Hello there."], synth_stream)
    chunk = next(e for e in events if e["type"] == "talk_chunk")
    assert chunk["audio"] is None and not chunk.get("stream")
    assert not any(e["type"] == "talk_audio" for e in events)


def test_talk_prompt_uses_the_tone_from_setup(monkeypatch):
    from app import user_profile

    monkeypatch.setattr(user_profile, "get", lambda: {"tone": "brief"})
    assert user_profile.TONES["brief"] in talk.system_prompt()


# ------------------------------------------------------------------ busy Gemini models, slow voices, mixed speech


def test_talk_walks_the_gemini_rotation_when_a_model_is_busy(monkeypatch):
    class G:
        name, label, model, configured = "gemini", "Gemini", "gemini-busy", True
        _dead = set()

        def candidates(self):
            return ["gemini-busy", "gemini-x-flash-lite", "gemini-x-flash"]

    tried = []

    class Resp:
        def __init__(self, code, lines=()):
            self.status_code, self._lines, self.text, self.ok = code, lines, "", code == 200

        def close(self):
            pass

        def iter_lines(self, decode_unicode=True):
            yield from self._lines

        def __enter__(self):
            return self

        def __exit__(self, *a):
            pass

    def post(url, **kw):
        model = url.split("/models/")[1].split(":")[0]
        tried.append(model)
        if model == "gemini-busy":
            return Resp(503)
        return Resp(200, ['data: {"candidates":[{"content":{"parts":[{"text":"Hi there."}]}}]}'])

    monkeypatch.setattr(talk._http, "post", post)
    talk._gemini_busy.clear()
    talk._gemini_good[0] = ""
    import threading

    out = list(talk.stream_deltas(G(), "sys", [{"role": "user", "text": "hi"}], threading.Event()))
    assert out == ["Hi there."]
    assert tried[0] == "gemini-busy" and tried[1] == "gemini-x-flash-lite"
    # next time the working model goes first and the busy one last
    assert talk.gemini_models(G(), "gemini-busy")[0] == "gemini-x-flash-lite"
    assert talk.gemini_models(G(), "gemini-busy")[-1] == "gemini-busy"


def test_a_slow_online_voice_falls_back_to_the_system_voice(monkeypatch):
    monkeypatch.setattr(config, "_get", lambda k, d="": "0.5" if k == "JARVIS_TALK_TTS_WAIT" else d)

    async def slow(text):
        await asyncio.sleep(2)
        yield b"late"

    events = run_streamed(["Hello there."], slow)
    chunk = next(e for e in events if e["type"] == "talk_chunk")
    assert chunk["audio"] is None  # the HUD reads it with the computer's voice
    assert events[-1]["type"] == "talk_done"


def test_hosted_speech_is_always_told_the_language_picked(monkeypatch):
    from app import voice

    calls = []
    monkeypatch.setattr(voice, "_groq_call", lambda w, l, m: calls.append((l, m)) or {"text": "ok"})
    monkeypatch.setattr(config, "LANGUAGE", "en")
    voice._groq_transcribe(b"x")
    monkeypatch.setattr(config, "LANGUAGE", "ur")
    voice._groq_transcribe(b"x")
    assert calls == [("en", "whisper-large-v3-turbo"), ("ur", "whisper-large-v3")]


def test_saying_just_undo_is_recognised():
    for said in ["Undo", "undo.", "Undo that", "Okay, undo it", "Nova, undo", "واپس کر دو", "ان ڈو"]:
        assert talk.is_undo(said), said
    for said in ["How do I undo in Word?", "open notepad", "undo the folder and then open chrome please now"]:
        assert not talk.is_undo(said), said


def test_english_mistaken_for_urdu_comes_out_as_english(monkeypatch):
    from app import voice

    def fake_call(wav, language, model):
        if language == "en":
            return {"text": "Hello Nova.", "language": "english", "segments": [{"avg_logprob": -0.2}]}
        return {"text": "ایمید نوید۔", "language": "urdu", "segments": [{"avg_logprob": -0.9}]}

    monkeypatch.setattr(voice, "_groq_call", fake_call)
    monkeypatch.setattr(config, "LANGUAGE", "mix")
    assert voice._groq_transcribe(b"x") == "Hello Nova."
    # The mixed-language hint names only Zuvo now: an old name ("Hey Nova") in it is a word Whisper may write for "Zuvo".
    assert "Nova" not in voice._prompt_for(None) and "Zuvo" in voice._prompt_for(None)
    assert voice._prompt_for("ur") == voice._PROMPTS["ur"]


def test_streamed_urdu_replies_are_read_as_utf8_not_latin1():
    class R:
        encoding = "ISO-8859-1"

        def iter_lines(self, decode_unicode=False):
            yield 'data: {"t": "ٹھیک ہے"}'.encode("utf-8")

    assert list(talk._lines(R())) == ['data: {"t": "ٹھیک ہے"}']


def test_switching_to_urdu_moves_off_the_english_only_model(monkeypatch, tmp_path):
    from app import onboarding, voice

    saved = {}
    monkeypatch.setattr(onboarding, "write_env", lambda u, path=None: saved.update(u))
    monkeypatch.setattr(voice, "preload", lambda: None)
    monkeypatch.setattr(config, "LANGUAGE", "en")
    monkeypatch.setattr(config, "WHISPER_MODEL", "base.en")
    monkeypatch.setattr(config, "_get", lambda k, d="": "" if k == "JARVIS_WHISPER_MODEL" else d)
    assert voice.set_language("ur")
    assert config.LANGUAGE == "ur" and config.WHISPER_MODEL == "small" and saved == {"JARVIS_LANGUAGE": "ur"}
    assert voice.set_language("mix") and config.LANGUAGE == "en"
    assert not voice.set_language("klingon")


def test_background_voices_and_guesses_are_dropped(monkeypatch):
    from app import voice

    monkeypatch.setattr(config, "LANGUAGE", "en")
    out = {"text": "x", "segments": [
        {"text": " Open Chrome.", "avg_logprob": -0.2, "no_speech_prob": 0.05, "compression_ratio": 1.1},
        {"text": " I'm going to play the game.", "avg_logprob": -1.3, "no_speech_prob": 0.4, "compression_ratio": 1.2},
        {"text": " hmm", "avg_logprob": -0.7, "no_speech_prob": 0.9, "compression_ratio": 1.0},
    ]}
    assert voice._confident_text(out) == "Open Chrome."
    monkeypatch.setattr(config, "LANGUAGE", "ur")  # Urdu is heard less surely, so it gets more room
    assert voice._segment_ok({"avg_logprob": -1.1, "no_speech_prob": 0.1, "compression_ratio": 1.3})
    assert voice._confident_text({"text": "kept as is"}) == "kept as is"


def test_urdu_speech_falls_back_to_other_urdu_voices_and_waits_longer():
    from app import voice

    assert voice._fallbacks("ٹھیک ہے")[0].startswith("ur-") and voice._fallbacks("okay")[0].startswith("en-")
    assert talk.tts_deadline(0, urdu=True) >= 8 and talk.tts_deadline(0) < 8


def test_groq_rate_limit_pauses_for_as_long_as_it_says(monkeypatch):
    """A 429 from hosted Whisper skips Groq for the time it asks (not a fixed 2 minutes) and warms local Whisper."""
    from app import voice

    class R:
        status_code = 429
        ok = False
        headers = {}
        text = '{"error":{"message":"Rate limit reached ... Please try again in 6m12s."}}'

    warmed = []
    monkeypatch.setattr(voice.config, "GROQ_API_KEY", "k", raising=False)
    monkeypatch.setattr(voice, "_groq_failed_at", -1e9)
    monkeypatch.setattr(voice._stt_http, "post", lambda *a, **k: R())
    monkeypatch.setattr(voice, "warm", lambda: warmed.append(1))
    monkeypatch.setattr(voice, "transcribe", lambda wav: "local words")
    monkeypatch.setattr(voice, "_wav_duration", lambda wav: 1.0)
    assert voice.transcribe_fast(b"x") == "local words"
    assert voice._groq_pause == 372 and warmed
    assert voice.fast_stt_name() == "local"
    assert voice.retry_after_seconds({"retry-after": "5"}, "") == 30  # never retried sooner than 30 s


def test_a_voice_that_gave_no_audio_is_skipped_from_then_on(monkeypatch):
    import sys, types
    from app import voice

    tried = []

    class Comm:
        def __init__(self, text, name, rate=None):
            self.name = name
            tried.append(name)

        async def stream(self):
            if self.name != "ur-PK-AsadNeural":
                yield {"type": "audio", "data": b"ok"}

    monkeypatch.setitem(sys.modules, "edge_tts", types.SimpleNamespace(Communicate=Comm))
    monkeypatch.setattr(voice, "_voice_swap", {})
    assert asyncio.run(voice._speak_run("ٹھیک ہے", "ur-PK-AsadNeural", None)) == b"ok"
    tried.clear()
    assert asyncio.run(voice._speak_run("ٹھیک ہے", "ur-PK-AsadNeural", None)) == b"ok"
    assert tried == ["ur-PK-UzmaNeural"]


def test_urdu_noise_words_are_not_speech():
    from app import voice

    assert voice._clean_heard("موسیقی") == "" and voice._clean_heard("شکریہ۔") == ""
    assert voice._clean_heard("فولڈر بنا دو") == "فولڈر بنا دو"


# ------------------------------------------------------------------ answering early (talk_prefetch)


def _collect():
    events = []

    async def emit(e):
        events.append(e)

    async def synth(text):
        return b"mp3:" + text.encode()

    return events, emit, synth


def _wait_done(pf, secs=2.0):
    import time as _t

    end = _t.monotonic() + secs
    while not pf.done and _t.monotonic() < end:
        _t.sleep(0.01)


def test_an_early_answer_is_used_when_the_final_words_match():
    calls = []

    def early(provider, system, messages, stop):
        calls.append(messages[-1]["text"])
        yield from ["Sure. ", "It's sunny."]

    def late(provider, system, messages, stop):  # must not be asked again
        calls.append("late")
        yield "Wrong."

    session = talk.TalkSession()
    pf = talk.prefetch_start(FakeBrain(), session, "What's the weather today", streamer=early)
    assert pf is not None
    _wait_done(pf)
    events, emit, synth = _collect()
    asyncio.run(talk.run_turn(FakeBrain(), session, "what's the weather today?", emit, synth, late))
    assert calls == ["What's the weather today"]
    assert [e["text"] for e in events if e["type"] == "talk_chunk"] == ["Sure.", "It's sunny."]
    assert talk._prefetch[0] is None


def test_an_early_answer_for_different_words_is_thrown_away():
    def early(provider, system, messages, stop):
        yield "Old answer."

    session = talk.TalkSession()
    pf = talk.prefetch_start(FakeBrain(), session, "open my email", streamer=early)
    _wait_done(pf)
    events, emit, synth = _collect()
    asyncio.run(talk.run_turn(FakeBrain(), session, "open my email and the calendar", emit, synth, fake_stream(["New answer."])))
    assert [e["text"] for e in events if e["type"] == "talk_chunk"] == ["New answer."]
    assert pf.stop.is_set()


def test_an_early_answer_made_on_older_history_is_not_used():
    def early(provider, system, messages, stop):
        yield "Stale."

    session = talk.TalkSession()
    pf = talk.prefetch_start(FakeBrain(), session, "and then what", streamer=early)
    _wait_done(pf)
    session.remember("hi", "hello")  # a turn finished in between
    assert talk.prefetch_take(session, "and then what") is None


def test_a_failed_early_answer_falls_back_to_asking_normally():
    def early(provider, system, messages, stop):
        raise RuntimeError("busy")
        yield  # pragma: no cover

    session = talk.TalkSession()
    pf = talk.prefetch_start(FakeBrain(), session, "tell me a joke", streamer=early)
    _wait_done(pf)
    events, emit, synth = _collect()
    asyncio.run(talk.run_turn(FakeBrain(), session, "tell me a joke", emit, synth, fake_stream(["Here's one."])))
    assert [e["text"] for e in events if e["type"] == "talk_chunk"] == ["Here's one."]


def test_an_early_answer_still_streaming_is_followed_live():
    import threading as _th

    gate = _th.Event()

    def early(provider, system, messages, stop):
        yield "First part. "
        gate.wait(2)
        yield "Second part."

    session = talk.TalkSession()
    talk.prefetch_start(FakeBrain(), session, "explain the plan", streamer=early)
    events, emit, synth = _collect()
    _th.Timer(0.15, gate.set).start()
    asyncio.run(talk.run_turn(FakeBrain(), session, "explain the plan", emit, synth, fake_stream(["no"])))
    assert [e["text"] for e in events if e["type"] == "talk_chunk"] == ["First part.", "Second part."]


def test_cancel_and_switch_off(monkeypatch):
    def early(provider, system, messages, stop):
        yield "x."

    session = talk.TalkSession()
    pf = talk.prefetch_start(FakeBrain(), session, "hello there", streamer=early)
    talk.prefetch_cancel()
    assert pf.stop.is_set() and talk._prefetch[0] is None
    monkeypatch.setenv("JARVIS_TALK_PREFETCH", "0")
    assert talk.prefetch_start(FakeBrain(), session, "hello there", streamer=early) is None
    monkeypatch.delenv("JARVIS_TALK_PREFETCH")
    assert talk.prefetch_start(FakeBrain(), session, "undo", streamer=early) is None  # undo goes to the agent


def test_talk_prefetch_message_is_accepted_by_the_schema():
    from app import schemas

    m = schemas.parse_client_message({"type": "talk_prefetch", "text": "what time is it"})
    assert isinstance(m, schemas.TalkPrefetchMessage)
    assert schemas.parse_client_message({"type": "talk_prefetch"}).text == ""
