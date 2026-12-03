"""
Voice I/O.

Speech-to-text:
  - faster-whisper running locally (pip install -r requirements-voice.txt).
    Private, works offline, ~0.5-1.5s per sentence on a normal CPU with base.en.
  - Gemini audio transcription as a fallback when whisper isn't installed.
  Chromium's webkitSpeechRecognition (what v2 used) does NOT work inside
  Electron - it needs Google API keys only Chrome ships with - which is why
  the mic in v2 never really worked.

Text-to-speech:
  - edge-tts neural voices (free, needs internet). A conversational English voice by default; in Urdu/English
    mode each sentence is cut into Urdu and English runs and each run is spoken by its own voice. The HUD falls
    back to the OS voice if this fails.
"""

from __future__ import annotations

import asyncio
import base64
import contextvars
import gc
import io
import logging
import os
import re
import threading
import time
import wave

import requests

from . import config, languages

logger = logging.getLogger(__name__)

_whisper_model = None
_whisper_lock = threading.Lock()
_whisper_failed = False
_last_used = 0.0
_janitor: threading.Timer | None = None
JANITOR_SECONDS = 60.0  # how often an idle model is checked for release


def whisper_available() -> bool:
    if config.STT_ENGINE == "gemini" or _whisper_failed:
        return False
    try:
        import faster_whisper  # noqa: F401

        return True
    except ImportError:
        return False


def _threads() -> int:
    """Transcription threads: a share of the CPU, never all of it (a sentence shouldn't freeze your PC)."""
    if config.WHISPER_THREADS:
        return config.WHISPER_THREADS
    return max(2, min(4, (os.cpu_count() or 4) // 2))


def _load_whisper():
    global _whisper_model, _whisper_failed, _last_used
    with _whisper_lock:
        if _whisper_model is None and not _whisper_failed:
            try:
                from faster_whisper import WhisperModel

                name = config.WHISPER_MODEL
                if config.LANGUAGE != "en" and name.endswith(".en"):
                    name = name[:-3]  # the ".en" models only know English
                    if name in ("tiny", "base"):
                        name = "small"  # tiny and base barely understand Urdu
                    logger.warning("JARVIS_WHISPER_MODEL is English-only; using '%s' for Urdu.", name)
                logger.info("Loading Whisper model '%s' (first run downloads it)...", name)
                _whisper_model = WhisperModel(name, device="cpu", compute_type="int8", cpu_threads=_threads())
                logger.info("Whisper ready.")
                _arm_janitor()
            except Exception:
                logger.exception("Couldn't load faster-whisper; falling back to Gemini STT")
                _whisper_failed = True
        _last_used = time.time()
    return _whisper_model


def _arm_janitor() -> None:
    """While the model is loaded, look in now and then and release it once it has sat unused for a while."""
    global _janitor
    if config.WHISPER_UNLOAD_MIN <= 0:
        return
    _janitor = threading.Timer(JANITOR_SECONDS, _janitor_tick)
    _janitor.daemon = True
    _janitor.start()


def _janitor_tick() -> None:
    global _whisper_model, _janitor
    with _whisper_lock:
        if _whisper_model is None:
            _janitor = None
            return
        if time.time() - _last_used >= config.WHISPER_UNLOAD_MIN * 60:
            logger.info(
                "Releasing the speech model after %d idle minutes (it reloads when you speak).",
                config.WHISPER_UNLOAD_MIN,
            )
            _whisper_model = None
            _janitor = None
            gc.collect()
            return
    _arm_janitor()


def loaded() -> bool:
    return _whisper_model is not None


def warm() -> None:
    """Someone has started talking: make sure the speech model is (being) loaded, in the background."""
    global _last_used
    _last_used = time.time()
    if whisper_available() and _whisper_model is None:
        threading.Thread(target=_load_whisper, daemon=True).start()


def preload() -> None:
    if whisper_available():
        threading.Thread(target=_load_whisper, daemon=True).start()


def stt_engine_name() -> str:
    if whisper_available():
        return f"whisper:{config.WHISPER_MODEL}"
    if config.GEMINI_API_KEY:
        return "gemini"
    if getattr(config, "GROQ_API_KEY", ""):
        return "groq"
    return "none"


def _wav_duration(wav_bytes: bytes) -> float:
    try:
        with wave.open(io.BytesIO(wav_bytes)) as w:
            return w.getnframes() / float(w.getframerate())
    except Exception:
        return 0.0


# Whisper hallucinates these on silence/noise; never treat them as speech.
_HALLUCINATIONS = {
    "",
    "you",
    "thank you",
    "thanks for watching",
    "thank you for watching",
    "bye",
    "subtitles by the amara.org community",
    # What Whisper writes in Urdu when it hears only noise, music or a far-off voice.
    "شکریہ",
    "موسیقی",
    "سبسکرائب کریں",
    "براہ کرم سبسکرائب کریں",
    "ناظرین",
    ".",
    "okay",
}


def transcribe(wav_bytes: bytes) -> str:
    if _wav_duration(wav_bytes) < 0.3:
        return ""
    text = ""
    if whisper_available():
        model = _load_whisper()
        if model is not None:
            text = _whisper_text(model, wav_bytes)
            globals()["_last_used"] = time.time()  # busy time counts as use, so it isn't released mid-conversation
    elif config.GEMINI_API_KEY:
        text = _gemini_transcribe(wav_bytes)
    elif getattr(config, "GROQ_API_KEY", ""):
        text = _groq_transcribe(wav_bytes)
    else:
        raise RuntimeError("No speech-to-text engine: install requirements-voice.txt or set GEMINI_API_KEY.")
    if re.sub(r"[^\w ]", "", text.lower()).strip() in _HALLUCINATIONS:
        return ""
    return text


# ------------------------------------------------------------------ fast speech-to-text for Talk mode
#
# Local Whisper on a CPU takes half a second to a second and a half per sentence, which is most of the
# wait in a spoken conversation. With a Groq key, Talk mode sends the clip to Groq's hosted Whisper
# (large-v3-turbo) instead: usually 150-400 ms and more accurate. Set JARVIS_TALK_STT=local to keep
# speech on this PC; if Groq fails, it falls back to local Whisper for ten minutes by itself.

_GROQ_STT_MODEL = "whisper-large-v3-turbo"
_groq_failed_at = -1e9
_groq_pause = 120.0  # how long Groq is skipped after _groq_failed_at; a rate limit says how long itself
_stt_http = requests.Session()


class SttRateLimited(RuntimeError):
    def __init__(self, text: str, wait: float):
        super().__init__(text)
        self.wait = wait


_RETRY_IN = re.compile(r"try again in\s+(?:(\d+)h)?\s*(?:(\d+)m(?!s))?\s*(?:([\d.]+)s)?", re.I)


def retry_after_seconds(headers, body: str) -> float:
    """How long a 429 asks us to wait: the Retry-After header, else Groq's "Please try again in 1m23.5s".
    Clamped to 30 s .. 1 h, and 120 s when neither says."""
    wait = 0.0
    try:
        wait = float((headers or {}).get("retry-after") or 0)
    except (TypeError, ValueError):
        wait = 0.0
    m = _RETRY_IN.search(body or "")
    if m and any(m.groups()):
        h, mi, se = m.groups()
        wait = max(wait, int(h or 0) * 3600 + int(mi or 0) * 60 + float(se or 0))
    return min(3600.0, max(30.0, wait)) if wait else 120.0


def fast_stt_name() -> str:
    mode = (config._get("JARVIS_TALK_STT", "auto") or "auto").strip().lower()
    if mode in ("auto", "groq") and getattr(config, "GROQ_API_KEY", "") and time.time() - _groq_failed_at > _groq_pause:
        return "groq"
    return "local"


def _groq_call(wav_bytes: bytes, language: str | None, model: str) -> dict:
    base = (getattr(config, "GROQ_BASE_URL", "") or "https://api.groq.com/openai/v1").rstrip("/")
    data = {"model": model, "response_format": "verbose_json", "temperature": "0"}
    if language:
        data["language"] = language
    data["prompt"] = _prompt_for(language)
    resp = _stt_http.post(
        f"{base}/audio/transcriptions",
        headers={"Authorization": f"Bearer {config.GROQ_API_KEY}"},
        files={"file": ("speech.wav", wav_bytes, "audio/wav")},
        data=data,
        timeout=(4, 9),
    )
    if resp.status_code == 429:
        raise SttRateLimited(f"Groq STT error 429: {resp.text[:160]}", retry_after_seconds(resp.headers, resp.text))
    if not resp.ok:
        raise RuntimeError(f"Groq STT error {resp.status_code}: {resp.text[:160]}")
    return resp.json()


_LANG_NAMES = {"english": "en", "en": "en", "urdu": "ur", "ur": "ur"}


def _groq_transcribe(wav_bytes: bytes) -> str:
    """Hosted Whisper, always told the one language the person picked (English or Urdu). Letting it guess between
    the two turned short English like "Hello Nova" into made-up Urdu, so it never guesses."""
    lang = "ur" if config.LANGUAGE == "ur" else "en"
    default = "whisper-large-v3" if lang == "ur" else _GROQ_STT_MODEL  # the full model is clearly better at Urdu
    model = config._get("JARVIS_GROQ_STT_MODEL", default) or default
    return _confident_text(_groq_call(wav_bytes, lang, model))


def _confident_text(out: dict) -> str:
    """The transcript, without the segments Whisper says are probably not speech or that it was guessing at.

    Far-off voices, a TV or noise in the room come back as low-confidence words ("I'm going to play the game"),
    and each one used to start a reply or cut off a running task. JARVIS_STT_STRICT=0 turns this off.
    """
    segs = out.get("segments")
    if (
        not isinstance(segs, list)
        or not all(isinstance(x, dict) and "text" in x for x in segs)
        or not segs
        or config._get("JARVIS_STT_STRICT", "1") == "0"
    ):
        return str(out.get("text", "")).strip()
    keep = [str(s.get("text", "")) for s in segs if isinstance(s, dict) and _segment_ok(s)]
    return " ".join(t.strip() for t in keep if t.strip()).strip()


def _segment_ok(s) -> bool:
    get = s.get if isinstance(s, dict) else lambda k, d=None: getattr(s, k, d)
    no_speech = float(get("no_speech_prob", 0.0) or 0.0)
    logprob = float(get("avg_logprob", 0.0) or 0.0)
    ratio = float(get("compression_ratio", 1.0) or 1.0)
    if no_speech > 0.5 and logprob < -0.4:
        return False
    floor = -1.15 if config.LANGUAGE == "ur" else -1.0  # Whisper is a little less sure of itself in Urdu
    return logprob > floor and ratio < 2.4


def _confidence(out: dict) -> float:
    """Average log-probability of a verbose_json transcript (higher is surer); very low when there is nothing."""
    segs = out.get("segments") or []
    vals = [float(s.get("avg_logprob", -5.0)) for s in segs if isinstance(s, dict)]
    return sum(vals) / len(vals) if vals else -5.0


def set_language(lang: str) -> bool:
    """Switch what Zuvo listens for: "en" (English) or "ur" (Urdu). Saved for next time. ("mix" is taken as "en".)

    The English-only speech model can't hear Urdu at all, so switching to Urdu moves local recognition to the
    multilingual model (it loads in the background) unless JARVIS_WHISPER_MODEL picks one explicitly.
    """
    global _whisper_model, _whisper_failed
    if lang == "mix":
        lang = "en"
    if lang not in ("en", "ur"):
        return False
    config.LANGUAGE = lang
    if not config._get("JARVIS_WHISPER_MODEL", "").strip():
        config.WHISPER_MODEL = "base.en" if lang == "en" else "small"
    with _whisper_lock:
        _whisper_model = None
        _whisper_failed = False
    gc.collect()
    preload()
    try:
        from . import onboarding

        onboarding.write_env({"JARVIS_LANGUAGE": lang})
    except Exception as e:
        logger.warning("Couldn't save the language setting: %s", e)
    logger.info("Listening language set to %s (speech model %s).", lang, config.WHISPER_MODEL)
    return True


# What the words are for. Dictation is written text (full sentences, punctuation, names), so it gets a punctuated
# hint and a more careful local search; Talk and commands stay on the quickest settings. A ContextVar, so a Talk turn
# and a dictation running at the same time never share it (the Groq side-by-side calls copy it into their threads).
_purpose: contextvars.ContextVar[str] = contextvars.ContextVar("stt_purpose", default="talk")


def transcribe_for(wav_bytes: bytes, purpose: str) -> str:
    """transcribe_fast() for a given purpose: "talk", "command" or "dictate"."""
    token = _purpose.set(purpose if purpose in ("talk", "command", "dictate") else "talk")
    try:
        text = transcribe_fast(wav_bytes)
    finally:
        _purpose.reset(token)
    return _strip_tail_junk(text) if purpose == "dictate" else text


# Whisper sometimes tacks a stock YouTube outro onto the end of a real sentence; drop it there too.
_TAIL_JUNK = re.compile(
    r"\s*(?:thanks? (?:you )?for watching[.!]?|please subscribe[.!]?|subtitles by [^.]*\.?|"
    r"see you (?:in the )?next (?:time|video)[.!]?)\s*$",
    re.I,
)


def _strip_tail_junk(text: str) -> str:
    prev = None
    while text and prev != text:
        prev, text = text, _TAIL_JUNK.sub("", text).rstrip()
    return text


def transcribe_fast(wav_bytes: bytes) -> str:
    """Talk mode's speech-to-text, best first: hosted Whisper (Groq), then Gemini for mixed Urdu and English,
    then local Whisper. A failing online engine is skipped for two minutes, not for the whole conversation."""
    global _groq_failed_at, _groq_pause, _gemini_stt_failed_at
    if _wav_duration(wav_bytes) < 0.3:
        return ""
    if fast_stt_name() == "groq":
        try:
            return _clean_heard(_groq_transcribe(wav_bytes))
        except Exception as e:
            _groq_failed_at = time.time()
            # A rate limit lasts as long as Groq says (often minutes on the free tier); hammering it every clip
            # only adds a failed round trip before each fallback. Other errors: two minutes.
            _groq_pause = e.wait if isinstance(e, SttRateLimited) else 120.0
            logger.warning("Fast speech recognition failed (%s); using the next engine for %ds.", e, _groq_pause)
            _warm_local_fallback()
    # The loader swaps an English-only model for a multilingual one in Urdu mode, so local Whisper hears Urdu then.
    # (Before, this sent every Urdu clip to Gemini first, which often timed out after 12 s on this connection.)
    local_hears_urdu = whisper_available() and (config.LANGUAGE == "ur" or not config.WHISPER_MODEL.endswith(".en"))
    if (
        config.LANGUAGE != "en"
        and config.GEMINI_API_KEY
        and not local_hears_urdu
        and time.time() - _gemini_stt_failed_at > 120
    ):
        try:
            return _clean_heard(_gemini_transcribe(wav_bytes))
        except Exception as e:
            _gemini_stt_failed_at = time.time()
            logger.warning("Gemini speech recognition failed (%s); using local speech recognition.", e)
    return transcribe(wav_bytes)


_gemini_stt_failed_at = -1e9


def _warm_local_fallback() -> None:
    """The online engine just failed, so the next clips go to local Whisper: start loading it now (in the
    background) instead of making the next sentence wait for the load."""
    try:
        warm()
    except Exception:
        logger.debug("warming local Whisper failed", exc_info=True)


def _clean_heard(text: str) -> str:
    return "" if re.sub(r"[^\w ]", "", text.lower()).strip() in _HALLUCINATIONS else text


_GEMINI_PROMPT = {
    "en": "Transcribe this audio exactly as spoken, in English. Output only the words. "
    "If there is no clear speech, output nothing.",
    "mix": "Transcribe this audio exactly as spoken. The speaker mixes Urdu and English. Write Urdu words in Urdu "
    "script and English words in English letters, in the order spoken. Output only the words. "
    "If there is no clear speech, output nothing.",
    "ur": "Transcribe this audio exactly as spoken. It is mostly Urdu: write Urdu in Urdu script, and any English "
    "words in English letters. Output only the words. If there is no clear speech, output nothing.",
}

_PROMPTS = {
    "en": "Zuvo, open Chrome. Hey Zuvo, what's the weather?",
    "ur": "زوو، کروم کھولو۔ Hey Zuvo, folder بناؤ اور file move کر دو۔",
    # While the language is still being worked out, the hint must not lean to Urdu: an all-Urdu hint made Whisper
    # write plain English ("Hello Nova") as made-up Urdu.
    # ("Hey Nova" used to open this hint; an unrelated name in the hint is a name Whisper may write for "Zuvo".)
    "auto": "Okay, open Chrome. Hello Zuvo, how are you? ہاں جی، فولڈر بنا دو۔",
}


# Dictation hints are punctuated prose: Whisper copies the style of its hint, so this gets sentences with commas and
# full stops instead of a run-on line.
_DICTATE_PROMPTS = {
    "en": "Hi Sara, thanks for the update. I'll send the report by Friday, okay? Let's talk tomorrow.",
    "ur": "السلام علیکم، آپ کیسے ہیں؟ میں کل report بھیج دوں گا۔ Thanks, see you tomorrow.",
    "auto": "Hi Sara, thanks for the update. I'll send the report by Friday, okay? ہاں جی، کل بات کرتے ہیں۔",
}


def _vocab_hint() -> str:
    """The person's own words (Settings > Listening > "Words I use"), so names and brands come out spelled right."""
    raw = str(getattr(config, "STT_WORDS", "") or "")
    words = [w.strip() for w in re.split(r"[,\n;]+", raw) if w.strip()]
    # The assistant's own name always comes first, so a long list can't push it out of the hint.
    if words:  # the built-in hints already say the name; with your own words it is put first
        name = (config.ASSISTANT_NAME or "Zuvo").strip()
        words = ([name] + [w for w in words if w.lower() != name.lower()])[:30]
    hint = ", ".join(words)[:240]
    return f" {hint}." if hint else ""


def _prompt_for(language: str | None) -> str:
    key = "auto" if language is None else "en" if language == "en" else "ur"
    table = _DICTATE_PROMPTS if _purpose.get() == "dictate" else _PROMPTS
    return table[key] + _vocab_hint()


def _whisper_text(model, wav_bytes: bytes) -> str:
    """Transcribe with the language the person is set up to speak.

    English only: forced English, as before. Urdu/English mix: let the model listen first, but only ever pick Urdu
    or English (on a short clip it will otherwise guess some unrelated language). Urdu comes out in Urdu script.
    """
    forced = "ur" if config.LANGUAGE == "ur" else "en"

    def run(language: str | None):
        return model.transcribe(
            io.BytesIO(wav_bytes),
            language=language,
            # Dictation is read back as text, so it is worth a slightly slower, more careful search.
            beam_size=3 if _purpose.get() == "dictate" else 1,
            vad_filter=True,
            initial_prompt=_prompt_for(language),
            condition_on_previous_text=False,
        )

    segments, info = run(forced)
    strict = config._get("JARVIS_STT_STRICT", "1") != "0"
    text = " ".join(s.text for s in segments if not strict or _segment_ok(s)).strip()
    detected = getattr(info, "language", "")
    probs = dict(getattr(info, "all_language_probs", None) or [])
    # Rerun unless it is clearly English or clearly Urdu: short English is often mislabelled as Urdu.
    unsure_ur = detected == "ur" and probs.get("ur", 1.0) < 0.6
    if forced is None and (detected not in ("en", "ur") or unsure_ur):
        pick = "ur" if probs.get("ur", 0.0) > probs.get("en", 0.0) + 0.2 else "en"
        segments, _ = run(pick)
        text = " ".join(s.text for s in segments if not strict or _segment_ok(s)).strip()
    return text


def _gemini_prompt() -> str:
    text = _GEMINI_PROMPT.get(config.LANGUAGE, _GEMINI_PROMPT["en"])
    if _purpose.get() == "dictate":
        text += " This is dictated text: add normal punctuation and capital letters, but never change the words."
    words = _vocab_hint().strip(" .")
    if words:
        text += f" Words the speaker often uses, spelled like this: {words}."
    from . import wakeword

    return text + " " + wakeword.hint()


def _gemini_transcribe(wav_bytes: bytes) -> str:
    """Gemini listens very well to mixed Urdu and English. Its models go busy one at a time (503) or run out of free
    quota (429), so this walks a few of them instead of giving up on the first."""
    payload = {
        "contents": [
            {
                "role": "user",
                "parts": [
                    {"text": _gemini_prompt()},
                    {"inline_data": {"mime_type": "audio/wav", "data": base64.b64encode(wav_bytes).decode()}},
                ],
            }
        ],
    }
    models = [config._get("JARVIS_GEMINI_STT_MODEL", ""), _gemini_stt_good[0], config.GEMINI_MODEL,
              *config.GEMINI_FALLBACK_MODELS, "gemini-2.5-flash"]
    seen: set[str] = set()
    last = ""
    for model in [m for m in models if m and m not in _gemini_stt_gone and not (m in seen or seen.add(m))][:4]:
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
        resp = _stt_http.post(url, json=payload, headers={"x-goog-api-key": config.GEMINI_API_KEY}, timeout=(4, 12))
        if resp.status_code == 404:
            _gemini_stt_gone.add(model)  # retired: never spend a round trip on it again this session
        if resp.status_code in (404, 429, 500, 503):
            last = f"{model}: {resp.status_code}"
            continue
        if not resp.ok:
            raise RuntimeError(f"Gemini STT error {resp.status_code}")
        _gemini_stt_good[0] = model
        parts = resp.json().get("candidates", [{}])[0].get("content", {}).get("parts", [])
        return "".join(p.get("text", "") for p in parts if not p.get("thought")).strip()
    raise RuntimeError(f"Gemini STT: every model was busy ({last})")


_gemini_stt_good = [""]
_gemini_stt_gone: set[str] = set()


# ------------------------------------------------------------------ TTS


def clean_for_speech(text: str) -> str:
    text = re.sub(r"```.*?```", " I've put the code on screen. ", text, flags=re.DOTALL)
    text = re.sub(r"https?://\S+", "", text)
    text = re.sub(r"[*_#`>|]", "", text)
    text = re.sub(r"\[(.*?)\]\(.*?\)", r"\1", text)
    text = re.sub(r"^\s*[-•]\s*", "", text, flags=re.MULTILINE)
    return re.sub(r"\s+", " ", text).strip()[:1200]


_FALLBACK_VOICES = ("en-US-AndrewNeural", "en-GB-RyanNeural")  # known to exist, if the chosen voice does not
# The Urdu voice sometimes gives no audio at all; an English voice can't read Urdu script, so try the other Urdu voices.
_FALLBACK_VOICES_UR = ("ur-PK-UzmaNeural", "ur-PK-AsadNeural", "ur-IN-SalmanNeural")


_voice_swap: dict[str, str] = {}  # a voice that gave no audio -> the one that worked instead, for this run


def _fallbacks(text: str) -> tuple[str, ...]:
    return _FALLBACK_VOICES_UR if languages.has_urdu(text) else _FALLBACK_VOICES


def voice_for(script: str, english_voice: str | None = None) -> str:
    """Urdu runs use the Urdu voice; English runs use the voice you chose."""
    return config.TTS_VOICE_UR if script == "ur" else (english_voice or config.TTS_VOICE)


def _pitch(pitch: str | None) -> dict:
    """Only pass a pitch when it changes something, so older edge-tts versions keep working."""
    return {"pitch": pitch} if pitch and pitch not in ("+0Hz", "0Hz", "-0Hz") else {}


async def _speak_run(text: str, voice: str, rate: str | None, pitch: str | None = None) -> bytes:
    """One stretch of one language. A voice that doesn't exist falls back to a known one instead of staying silent."""
    import edge_tts

    if not re.search(r"\w", text):
        return b""
    last: Exception | None = None
    asked, voice = voice, _voice_swap.get(voice, voice)
    for name in dict.fromkeys((voice, *_fallbacks(text))):
        try:
            buf = bytearray()
            async for chunk in edge_tts.Communicate(text, name, rate=rate or config.TTS_RATE, **_pitch(pitch)).stream():
                if chunk.get("type") == "audio":
                    buf.extend(chunk["data"])
            if buf:
                if name != voice:
                    logger.warning("Voice %s gave no audio; used %s instead (and will from now on).", voice, name)
                    _voice_swap[asked] = name
                return bytes(buf)
        except Exception as e:  # a missing voice raises; try the next one
            last = e
    logger.warning("Speech failed for voice %s: %s", voice, last)
    return b""


async def synthesize(text: str, voice: str | None = None, rate: str | None = None, pitch: str | None = None) -> bytes:
    spoken = clean_for_speech(text)
    if not spoken:
        return b""
    runs = languages.speech_runs(spoken) or [("en", spoken)]
    parts = await asyncio.gather(*(_speak_run(t, voice_for(s, voice), rate, pitch) for s, t in runs))
    return b"".join(parts)  # MP3 streams join end to end


async def _stream_run(text: str, voice: str, rate: str | None, pitch: str | None = None):
    """Audio for one stretch of one language, piece by piece as the voice service sends it."""
    import edge_tts

    if not re.search(r"\w", text):
        return
    last: Exception | None = None
    asked, voice = voice, _voice_swap.get(voice, voice)
    for name in dict.fromkeys((voice, *_fallbacks(text))):
        sent = False
        try:
            async for chunk in edge_tts.Communicate(text, name, rate=rate or config.TTS_RATE, **_pitch(pitch)).stream():
                if chunk.get("type") == "audio" and chunk.get("data"):
                    sent = True
                    yield chunk["data"]
            if sent:
                if name != voice:
                    logger.warning("Voice %s gave no audio; used %s instead (and will from now on).", voice, name)
                    _voice_swap[asked] = name
                return
        except Exception as e:
            if sent:  # half a sentence already played: don't start it again in another voice
                logger.warning("Speech stream for voice %s broke off: %s", name, e)
                return
            last = e
    logger.warning("Speech failed for voice %s: %s", voice, last)


async def synthesize_stream(text: str, voice: str | None = None, rate: str | None = None, pitch: str | None = None):
    """Like synthesize(), but yields the MP3 bytes as they arrive, so playback can start right away."""
    spoken = clean_for_speech(text)
    if not spoken:
        return
    runs = languages.speech_runs(spoken) or [("en", spoken)]
    for script, part in runs:
        async for piece in _stream_run(part, voice_for(script, voice), rate, pitch):
            yield piece
