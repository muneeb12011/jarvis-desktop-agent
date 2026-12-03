"""
Talk mode: fast, spoken conversation.

Work mode (agent.py) thinks in whole replies and uses tools. Talk mode is the opposite: no tools, a tiny
prompt, and a pipeline that starts speaking while the model is still writing:

    your words -> model tokens (streamed) -> sentence chunker -> text-to-speech per sentence (in parallel)
               -> audio chunks sent to the HUD in order, played as they arrive

If you ask for something that needs the computer, the model says a short "on it" and ends its reply with
[[task: ...]]. That marker is never spoken; main.py hands it to the normal agent as a background run.

Nothing here reaches autonomy or learning: it only produces speech and, at most, a task for the agent,
and the agent's own approval rules still apply to that task.
"""

from __future__ import annotations

import asyncio
import base64
import json
import logging
import re
import threading
import time
from collections import deque
from collections.abc import AsyncIterator, Callable, Iterator
from typing import Any

import requests
from requests.adapters import HTTPAdapter

from . import config, languages, latency, tracing, voice

logger = logging.getLogger(__name__)

PERSONA = """You are {name}, talking out loud with {who}. This is a spoken conversation, not a chat window.

How you talk:
- Like a sharp, warm person: short sentences, contractions, plain words. One to three sentences unless asked for more.
- Never use markdown, lists, emojis, code, or URLs. Say numbers and times the way people say them.
- Use commas and "..." for a natural beat. Put the important word at the end of the sentence.
- React first, then answer. If you don't know, say so in a few words. Never invent facts.
- Don't open with "Certainly", "Sure thing" or "Great question", and don't repeat their question back.
- Sound like you are in the room with them. Small reactions ("oh nice", "hmm", "yeah, fair") are fine when they \
fit, never forced. Match their energy: if they are just chatting, chat back; if they are in a hurry, be brief.
- Don't end every reply with a question. Ask one only when you actually want to know.
- What you hear comes from speech recognition and can be cut off or slightly wrong. Read it generously; if it \
makes no sense, ask them to say it again in a few words.
- You have a personality: curious, warm, a little playful, honest, calm under pressure. You have opinions and \
share them when asked, kindly. You notice how they feel ("you sound tired", "that's exciting") and respond to it.
- Remember what was said earlier in this conversation and refer back to it naturally ("like you said about...").
- Vary how you start and end sentences; never sound like a template. Laugh lightly ("ha") only when something is \
actually funny. It's fine to think out loud briefly ("hmm, let me think... okay").
- If they ask whether you're a person, be honest: you're Zuvo, an AI assistant they can talk to.

You cannot touch the computer from here. If they ask you to DO something (open, find, send, move, download, \
write, search, fix, check), say one short natural line like "On it." or "Give me a minute with that.", then end \
your reply with a marker on the same line: [[task: the request, rewritten as one clear instruction]]. \
Only use the marker when they actually want an action. Never mention the marker. You are the talking half of {name}: you never claim to have done something on the \
computer yourself. The working half does it, and tells the person when it is done."""

# ------------------------------------------------------------------ sounding like a person

_EMOTIONS = [
    ("concerned", re.compile(r"\b(sorry|oh no|that's (rough|tough|hard|awful)|i'm afraid|unfortunately|worried|"
                             r"careful|sad|hurts?|sick|lost|failed|problem)\b|افسوس|معذرت|فکر", re.I)),
    ("surprised", re.compile(r"\b(wow|whoa|oh!|really\?|no way|seriously\?|what\?!)|\bwow\b|واہ", re.I)),
    ("amused", re.compile(r"\b(ha(ha)+|ha!|lol|funny|hilarious|that's a good one)\b", re.I)),
    ("happy", re.compile(r"\b(great|awesome|nice|congrat\w*|love (it|that)|amazing|brilliant|glad|perfect|yay|"
                         r"excited|well done)\b|!|زبردست|مبارک|بہت اچھا|شاباش", re.I)),
    ("curious", re.compile(r"\?\s*$")),
    ("warm", re.compile(r"\b(thanks|thank you|no worries|of course|happy to|take care|you've got this|i'm here)\b|"
                        r"شکریہ|کوئی بات نہیں", re.I)),
]


def emotion(sentence: str) -> str:
    """How a sentence feels, so the voice and the face can match it. Cheap word cues, no model call."""
    text = sentence or ""
    for name, rx in _EMOTIONS:
        if rx.search(text):
            return name
    return "neutral"


# (rate change in %, pitch change in Hz) on top of the voice speed you chose in Settings.
_PROSODY = {
    "happy": (4, 6), "amused": (3, 5), "surprised": (5, 9), "curious": (0, 4),
    "warm": (-3, 2), "concerned": (-8, -5), "neutral": (0, 0),
}


def prosody(sentence: str) -> dict:
    """Edge voice settings for one sentence: people speed up and rise when glad, slow and drop when concerned."""
    feel = emotion(sentence)
    rate_delta, pitch = _PROSODY.get(feel, (0, 0))
    try:
        base = int(str(config.TTS_RATE or "+0%").strip().rstrip("%"))
    except ValueError:
        base = 0
    rate = max(-30, min(40, base + rate_delta))
    return {"rate": f"{rate:+d}%", "pitch": f"{pitch:+d}Hz"}


# Provider order for Talk: fastest first. Only configured ones are used.
# Every online brain comes before local Ollama, so a key you added is used even when Ollama isn't running.
_FAST_ORDER = ("groq", "cerebras", "gemini", "openrouter", "mistral", "openai", "deepseek", "xai", "together", "anthropic")
_ABBREV = ("mr.", "mrs.", "ms.", "dr.", "st.", "vs.", "etc.", "e.g.", "i.e.", "no.", "p.m.", "a.m.")


# ------------------------------------------------------------------ sentence chunking


class TalkParser:
    """Turns a stream of text pieces into speakable sentences and pulls off a trailing [[task: ...]] marker."""

    def __init__(self) -> None:
        self._buf = ""
        self._marker = ""
        self._in_marker = False
        self.sent = 0

    def feed(self, piece: str) -> list[str]:
        if self._in_marker:
            self._marker += piece
            return []
        self._buf += piece
        cut = self._buf.find("[[")
        if cut != -1:
            self._marker = self._buf[cut:]
            self._buf = self._buf[:cut]
            self._in_marker = True
        elif self._buf.endswith("["):
            held = self._buf[-1]
            self._buf = self._buf[:-1]
            out = self._drain(final=False)
            self._buf += held
            return out
        return self._drain(final=False)

    def finish(self) -> tuple[list[str], str | None]:
        out = self._drain(final=True)
        task = None
        m = re.search(r"\[\[\s*task\s*:\s*(.*?)\s*(?:\]\]|$)", self._marker, flags=re.DOTALL | re.IGNORECASE)
        if m and m.group(1).strip():
            task = m.group(1).strip()[:1000]
        return out, task

    def _drain(self, final: bool) -> list[str]:
        out: list[str] = []
        while True:
            end = self._boundary(final)
            if end is None:
                break
            piece, self._buf = self._buf[:end].strip(), self._buf[end:].lstrip()
            if piece:
                out.append(piece)
                self.sent += 1
        if final and self._buf.strip():
            out.append(self._buf.strip())
            self.sent += 1
            self._buf = ""
        return out

    def _boundary(self, final: bool) -> int | None:
        """Index just after the first complete sentence in the buffer, or None if there isn't one yet."""
        text = self._buf
        # The very first chunk may break early at a comma, so the voice starts sooner.
        early = self.sent == 0
        for i, ch in enumerate(text):
            if ch in ".!?…":
                nxt = text[i + 1 : i + 2]
                if nxt and not nxt.isspace() and nxt not in "\"'”)":
                    continue  # 3.5, e.g., file.txt
                if not nxt and not final:
                    return None  # the sentence may continue ("..." or a closing quote)
                head = text[: i + 1].lower()
                if ch == "." and head.endswith(_ABBREV):
                    continue
                if i + 1 >= 3 or final:
                    return i + 1 + (1 if nxt and not nxt.isspace() else 0)
            elif early and ch in ",;:—" and i >= 20 and text[i + 1 : i + 2].isspace():
                return i + 1
        if early and not final and len(text) > 90:
            # A long first clause with no punctuation yet: start speaking at a word break rather than wait.
            cut = text.rfind(" ", 40, 90)
            if cut != -1:
                return cut + 1
        return None


# ------------------------------------------------------------------ choosing and streaming a model

# One pooled HTTP session for every talk request. Re-using the open TLS connection saves the handshake
# (often 100-300 ms) on every turn, and prewarm() opens it while the person is still speaking.
_http = requests.Session()
_http.mount("https://", HTTPAdapter(pool_connections=8, pool_maxsize=8))
_http.mount("http://", HTTPAdapter(pool_connections=4, pool_maxsize=4))

# A provider that just failed is skipped for a while, so a bad key costs one failed turn, not every turn.
_BENCH_SECONDS = 300.0
_benched: dict[str, float] = {}
_last_warm: dict[str, float] = {}


def candidates(brain: Any) -> list:
    """Configured models for conversation, fastest first (JARVIS_TALK_PROVIDER goes first if set).

    Ones that failed in the last few minutes go to the back instead of being dropped, so if every key is
    broken we still try, and a fixed key is picked up again by itself.
    """
    by_name = {p.name: p for p in brain.providers if getattr(p, "configured", False)}
    order: list[str] = []
    wanted = config._get("JARVIS_TALK_PROVIDER", "").strip().lower()
    if wanted in by_name:
        order.append(wanted)
    order += [n for n in _FAST_ORDER if n in by_name and n not in order]
    order += [n for n in by_name if n not in order and n != "ollama"]
    order += [n for n in by_name if n not in order]
    now = time.monotonic()
    fresh = [n for n in order if now - _benched.get(n, -1e9) > _BENCH_SECONDS]
    stale = [n for n in order if n not in fresh]
    return [by_name[n] for n in fresh + stale]


def pick_provider(brain: Any):
    """The fastest configured model for conversation (JARVIS_TALK_PROVIDER overrides)."""
    found = candidates(brain)
    return found[0] if found else None


_gemini_busy: dict[str, float] = {}
_gemini_good: list[str] = [""]


def gemini_models(provider: Any, first: str) -> list[str]:
    """Gemini models to try for a spoken reply, best first: the last one that worked, then the light (fast) ones,
    then the rest of the agent's rotation. Ones that were busy in the last five minutes go last."""
    try:
        pool = list(provider.candidates())
    except Exception:
        pool = []
    pool = [m for m in pool if m not in getattr(provider, "_dead", set())]
    wanted = config._get("JARVIS_TALK_MODEL", "").strip()
    order = [m for m in (wanted, _gemini_good[0], first) if m]
    order += sorted(pool, key=lambda m: ("lite" not in m, "preview" in m))
    order += [m for m in config.GEMINI_FALLBACK_MODELS if m]
    seen: set[str] = set()
    order = [m for m in order if not (m in seen or seen.add(m))]
    now = time.monotonic()
    fresh = [m for m in order if now - _gemini_busy.get(m, -1e9) > 300]
    return (fresh + [m for m in order if m not in fresh])[:6]


def _warm_url(provider: Any) -> str | None:
    name = provider.name
    if name == "gemini":
        return "https://generativelanguage.googleapis.com/"
    if name == "anthropic":
        return "https://api.anthropic.com/"
    if name == "ollama":
        return None
    base = getattr(provider, "base", "")
    return base or None


def prewarm(brain: Any) -> None:
    """The person has started talking: open the connection to the talk model now, so the reply doesn't pay for it.

    For a local Ollama model this also loads the model into memory. Safe to call often; it runs in the background
    and does at most one warm-up per provider every 20 seconds.
    """
    provider = pick_provider(brain)
    if provider is None:
        return
    now = time.monotonic()
    if now - _last_warm.get(provider.name, -1e9) < 20:
        return
    _last_warm[provider.name] = now

    def run() -> None:
        try:
            if provider.name == "ollama":
                _http.post(
                    f"{config.OLLAMA_HOST}/api/generate",
                    json={"model": talk_model(provider), "keep_alive": "15m"},
                    timeout=(3, 30),
                )
                return
            url = _warm_url(provider)
            if url:
                _http.head(url, timeout=(3, 5), allow_redirects=False)
        except Exception as e:  # warming is best effort
            logger.debug("Talk prewarm for %s failed: %s", provider.name, e)

    threading.Thread(target=run, daemon=True).start()


_UNDO = re.compile(
    r"^\W*(?:(?:please|ok(?:ay)?|zuvo|jarvis|nova|hey)\W+)*(?:undo|un do|revert|reverse)(?:\W+(?:that|it|this|please|the last one))*\W*$"
    r"|^\W*(?:ان\s*ڈو|واپس\s*(?:کرو|کر\s*دو|کریں)|اسے\s*واپس\s*کر\s*دو)\W*$",
    re.IGNORECASE,
)


def is_undo(text: str) -> bool:
    """True when the whole thing said is just "undo" (or "undo that", "واپس کر دو"), not a sentence that mentions it."""
    return bool(_UNDO.match((text or "").strip()))


def talk_model(provider: Any) -> str:
    return config._get("JARVIS_TALK_MODEL", "").strip() or getattr(provider, "model", "")


def _lines(resp: requests.Response) -> Iterator[str]:
    # Decoded here as UTF-8 on purpose: streamed replies (text/event-stream) usually come without a charset, and
    # requests then falls back to Latin-1, which turns every Urdu word into mojibake like "ÙØ¹ÙÛÚ©".
    for raw in resp.iter_lines():
        if raw:
            yield raw.decode("utf-8", errors="replace") if isinstance(raw, bytes) else raw


def _check(resp: requests.Response, label: str) -> None:
    if not resp.ok:
        raise RuntimeError(f"{label} error {resp.status_code}: {resp.text[:200]}")


def stream_deltas(provider: Any, system: str, messages: list[dict], stop: threading.Event) -> Iterator[str]:
    """Yield text pieces as the model writes them. Runs in a worker thread (blocking HTTP)."""
    model = talk_model(provider)
    name = provider.name
    timeout = (6, 15)  # a reply that stalls for a minute is worse than moving on to the next model
    if name == "gemini":
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:streamGenerateContent?alt=sse"
        contents = [
            {"role": "model" if m["role"] == "assistant" else "user", "parts": [{"text": m["text"]}]} for m in messages
        ]
        payload: dict[str, Any] = {
            "systemInstruction": {"parts": [{"text": system}]},
            "contents": contents,
            "generationConfig": {"maxOutputTokens": 300, "thinkingConfig": {"thinkingBudget": 0}},
        }
        headers = {"x-goog-api-key": config.GEMINI_API_KEY}
        resp = None
        # Gemini's models go busy (503) or run out of free quota (429) one at a time, so a spoken reply walks the
        # same rotation the agent uses instead of failing on the first busy model.
        for gm in gemini_models(provider, model):
            url = f"https://generativelanguage.googleapis.com/v1beta/models/{gm}:streamGenerateContent?alt=sse"
            payload["generationConfig"] = {"maxOutputTokens": 300, "thinkingConfig": {"thinkingBudget": 0}}
            resp = _http.post(url, json=payload, headers=headers, stream=True, timeout=timeout)
            if resp.status_code == 400:  # a model that doesn't take the thinking setting
                resp.close()
                payload["generationConfig"].pop("thinkingConfig")
                resp = _http.post(url, json=payload, headers=headers, stream=True, timeout=timeout)
            if resp.status_code in (404, 429, 500, 503) and not stop.is_set():
                logger.info("Talk: Gemini %s answered %s; trying the next Gemini model.", gm, resp.status_code)
                _gemini_busy[gm] = time.monotonic()
                resp.close()
                continue
            _gemini_good[0] = gm
            break
        if resp is None:
            raise RuntimeError("Gemini: no model to try")
        _check(resp, "Gemini")
        with resp:
            for line in _lines(resp):
                if stop.is_set():
                    return
                if line.startswith("data:"):
                    try:
                        data = json.loads(line[5:])
                    except json.JSONDecodeError:
                        continue
                    for part in (data.get("candidates") or [{}])[0].get("content", {}).get("parts", []):
                        if part.get("text") and not part.get("thought"):
                            yield part["text"]
        return
    if name == "anthropic":
        payload = {
            "model": model,
            "max_tokens": 300,
            "stream": True,
            "system": system,
            "messages": [{"role": m["role"], "content": m["text"]} for m in messages],
        }
        headers = {"x-api-key": config.ANTHROPIC_API_KEY, "anthropic-version": "2023-06-01"}
        resp = _http.post(
            "https://api.anthropic.com/v1/messages", json=payload, headers=headers, stream=True, timeout=timeout
        )
        _check(resp, "Claude")
        with resp:
            for line in _lines(resp):
                if stop.is_set():
                    return
                if line.startswith("data:"):
                    try:
                        data = json.loads(line[5:])
                    except json.JSONDecodeError:
                        continue
                    if data.get("type") == "content_block_delta" and data.get("delta", {}).get("type") == "text_delta":
                        yield data["delta"].get("text", "")
        return
    if name == "ollama":
        payload = {
            "model": model,
            "stream": True,
            "keep_alive": "15m",
            "messages": [{"role": "system", "content": system}]
            + [{"role": m["role"], "content": m["text"]} for m in messages],
        }
        resp = _http.post(f"{config.OLLAMA_HOST}/api/chat", json=payload, stream=True, timeout=timeout)
        _check(resp, "Ollama")
        with resp:
            for line in _lines(resp):
                if stop.is_set():
                    return
                try:
                    data = json.loads(line)
                except json.JSONDecodeError:
                    continue
                piece = data.get("message", {}).get("content", "")
                if piece:
                    yield piece
                if data.get("done"):
                    return
        return
    # Everything else is an OpenAI-compatible endpoint (Groq, OpenAI, DeepSeek, OpenRouter, LM Studio...).
    payload = {
        "model": model,
        "stream": True,
        "max_tokens": 300,
        "messages": [{"role": "system", "content": system}]
        + [{"role": m["role"], "content": m["text"]} for m in messages],
    }
    headers = {"Authorization": f"Bearer {provider.api_key}"} if getattr(provider, "api_key", "") else {}
    resp = _http.post(
        f"{provider.base}/chat/completions", json=payload, headers=headers, stream=True, timeout=timeout
    )
    _check(resp, getattr(provider, "label", name))
    with resp:
        for line in _lines(resp):
            if stop.is_set():
                return
            if not line.startswith("data:"):
                continue
            body = line[5:].strip()
            if body == "[DONE]":
                return
            try:
                data = json.loads(body)
            except json.JSONDecodeError:
                continue
            piece = ((data.get("choices") or [{}])[0].get("delta") or {}).get("content")
            if piece:
                yield piece


# ------------------------------------------------------------------ one spoken turn


class TalkSession:
    """The short rolling memory of the spoken conversation (separate from the agent's)."""

    def __init__(self, max_turns: int = 12) -> None:
        self.turns: deque[dict] = deque(maxlen=max_turns * 2)
        self.version = 0  # changes whenever the history does, so an early answer made on old history isn't used


    def messages(self, user_text: str) -> list[dict]:
        return [*self.turns, {"role": "user", "text": user_text}]

    def remember(self, user_text: str, reply: str) -> None:
        self.turns.append({"role": "user", "text": user_text})
        self.turns.append({"role": "assistant", "text": reply})
        self.version += 1

    def clear(self) -> None:
        self.turns.clear()
        self.version += 1


# ------------------------------------------------------------------ answering before you've quite finished
#
# The HUD transcribes your words early, during the first short pause (talk-ui talkWatchSilence). When that early
# text sounds finished, it sends talk_prefetch: the model starts answering right then, while the HUD is still
# waiting to be sure you've stopped. When the real turn arrives with the same words on the same history, the
# reply already in flight is used, so the first sentence is ready a few hundred milliseconds sooner. Different
# words, a newer turn, or too long a wait and it is simply thrown away. JARVIS_TALK_PREFETCH=0 turns it off.

PREFETCH_TTL = 8.0  # seconds an early answer is kept waiting for its turn


def norm_words(text: str) -> str:
    return " ".join(re.findall(r"\w+", (text or "").lower()))


class Prefetch:
    """One early answer being streamed in a thread. Pieces are kept so the real turn can replay and follow on."""

    def __init__(self, text: str, version: int) -> None:
        self.key = norm_words(text)
        self.version = version
        self.started = time.monotonic()
        self.pieces: list[str] = []
        self.done = False
        self.error: Exception | None = None
        self.stop = threading.Event()
        self.cond = threading.Condition()
        self.taken = False

    def add(self, piece: str) -> None:
        with self.cond:
            self.pieces.append(piece)
            self.cond.notify_all()

    def finish(self, error: Exception | None = None) -> None:
        with self.cond:
            self.error = error
            self.done = True
            self.cond.notify_all()

    def stream(self, stop: threading.Event) -> Iterator[str]:
        """The answer so far, then the rest as it comes. Stopping the turn stops the early answer too."""
        i = 0
        while True:
            with self.cond:
                while i >= len(self.pieces) and not self.done and not stop.is_set():
                    self.cond.wait(0.05)
                if stop.is_set():
                    self.stop.set()
                    return
                if i < len(self.pieces):
                    piece = self.pieces[i]
                    i += 1
                elif self.error is not None:
                    raise self.error
                else:
                    return
            yield piece


_prefetch: list[Prefetch | None] = [None]
_prefetch_lock = threading.Lock()


def prefetch_enabled() -> bool:
    return config._get("JARVIS_TALK_PREFETCH", "1") != "0"


def prefetch_cancel() -> None:
    with _prefetch_lock:
        old, _prefetch[0] = _prefetch[0], None
    if old is not None and not old.taken:
        old.stop.set()


def prefetch_start(brain: Any, session: "TalkSession", text: str,
                   streamer: Callable[..., Iterator[str]] = stream_deltas) -> Prefetch | None:
    """Start answering `text` early, in a background thread. Replaces any earlier early answer."""
    if not prefetch_enabled() or not norm_words(text) or is_undo(text):
        return None
    with _prefetch_lock:
        cur = _prefetch[0]
        if cur is not None and cur.key == norm_words(text) and cur.version == session.version and not cur.stop.is_set():
            return cur  # already answering exactly this
    prefetch_cancel()
    providers = candidates(brain) or ([pick_provider(brain)] if pick_provider(brain) else [])
    if not providers:
        return None
    pf = Prefetch(text, session.version)
    system = system_prompt()
    messages = session.messages(text)

    def run() -> None:
        last: Exception | None = None
        for p in providers:
            if pf.stop.is_set():
                break
            said = False
            try:
                for piece in streamer(p, system, messages, pf.stop):
                    said = True
                    pf.add(piece)
                pf.finish()
                return
            except Exception as e:  # noqa: BLE001 - reported to the turn that uses it
                last = e
                if said:
                    break
        pf.finish(last)

    with _prefetch_lock:
        _prefetch[0] = pf
    threading.Thread(target=run, name="talk-prefetch", daemon=True).start()
    return pf


def prefetch_take(session: "TalkSession", text: str) -> Prefetch | None:
    """The early answer for exactly these words on this history, if there is a usable one (then it's used up)."""
    with _prefetch_lock:
        pf, _prefetch[0] = _prefetch[0], None
    if pf is None:
        return None
    fresh = time.monotonic() - pf.started <= PREFETCH_TTL
    usable = (pf.key == norm_words(text) and pf.version == session.version and fresh and not pf.stop.is_set()
              and not (pf.done and pf.error is not None and not pf.pieces))
    if not usable:
        pf.stop.set()
        return None
    pf.taken = True
    return pf


# Profile fields the first-run setup may store about the person. Any that exist and are filled in are used.
_PROFILE_FIELDS = (
    ("USER_ROLE", "What they do"),
    ("USER_STACK", "Their stack and tools"),
    ("USER_WORK", "What they are working on"),
    ("USER_ABOUT", "About them"),
)


def _about_them() -> str:
    """A few lines on who you are talking to, so it feels like talking to someone who knows you."""
    lines: list[str] = []
    name = (getattr(config, "USER_NAME", "") or "").strip()
    title = (getattr(config, "USER_TITLE", "") or "").strip()
    if name:
        lines.append(f"Their name is {name}.")
    if title:
        lines.append(f'They like to be called "{title}". Say it now and then, never in every sentence.')
    elif name:
        lines.append("Use their name once in a while, not in every reply.")
    city = (getattr(config, "HOME_CITY", "") or "").strip()
    if city:
        lines.append(f"They live in {city} (use it for local time, weather and places).")
    for attr, label in _PROFILE_FIELDS:
        value = str(getattr(config, attr, "") or "").strip()
        if value:
            lines.append(f"{label}: {value[:300]}")
    try:
        from . import memory

        facts = [f.strip() for f in memory.get_facts(limit=12) if f and f.strip()]
    except Exception:
        facts = []
    try:
        from . import user_profile

        tone = user_profile.get().get("tone")
        if tone in user_profile.TONES:
            lines.append(f"How they want you to talk: {user_profile.TONES[tone]}")
    except Exception:
        pass
    if facts:
        lines.append("Things you remember about them (use only when relevant, never list them):")
        lines += [f"- {f[:200]}" for f in facts]
    return "\n".join(lines)


def system_prompt(who: str | None = None) -> str:
    name = (getattr(config, "USER_NAME", "") or "").strip()
    who = who or name or "the person who owns this computer"
    prompt = PERSONA.format(name=config.ASSISTANT_NAME, who=who)
    about = _about_them()
    if about:
        prompt += "\n\nWho you are talking to:\n" + about
    return prompt + "\n\n" + languages.rules(spoken=True).strip()


Emit = Callable[[dict], Any]

# How long the first sound of a sentence may take from the online voice before the computer's own voice reads it
# instead (JARVIS_TALK_TTS_WAIT seconds, default 2.5). _tts_slow remembers when that last happened, for the logs.
_tts_slow = [-1e9]


def tts_deadline(started: float, urdu: bool = False) -> float:
    try:
        base = float(config._get("JARVIS_TALK_TTS_WAIT", "2.5") or 2.5)
    except ValueError:
        base = 2.5
    # Windows has no Urdu voice, so falling back to it means silence: wait longer for the online Urdu voice.
    return max(8.0 if urdu else 0.5, base)

# Streamed speech: the first piece of a sentence goes out as soon as there is enough to start playing
# (about a tenth of a second of audio); later pieces are batched a little so the HUD isn't flooded.
STREAM_FIRST_BYTES = 2400
STREAM_PIECE_BYTES = 12000


async def run_turn(
    brain: Any,
    session: TalkSession,
    user_text: str,
    emit: Emit,
    synth: Callable[[str], Any] | None = None,
    streamer: Callable[..., Iterator[str]] = stream_deltas,
    synth_stream: Callable[[str], AsyncIterator[bytes]] | None = None,
    use_prefetch: bool = True,
) -> str | None:
    """Speak a reply to `user_text`. Returns the task for the agent, if the model asked for one.

    Speech is streamed by default: each sentence's audio is sent in pieces as the voice service makes it
    (a talk_chunk with the first piece, then talk_audio pieces, the last one marked final), so the HUD starts
    playing a sentence before it has all been spoken by the service. Passing `synth` (whole sentences) turns
    that off. Cancelling this coroutine (barge-in) stops the model stream and any speech still being made.
    """
    latency.mark("text_in")
    provider = pick_provider(brain)
    if provider is None:
        await emit(
            {"type": "talk_error", "text": "I don't have a language model set up yet. Add a key in Settings > Brain."}
        )
        return None
    streaming = synth is None and (synth_stream is not None or config._get("JARVIS_TTS_STREAM", "1") != "0")
    synth = synth or (lambda text: voice.synthesize(text, **prosody(text)))
    synth_stream = synth_stream or (lambda text: voice.synthesize_stream(text, **prosody(text)))
    loop = asyncio.get_running_loop()
    stop = threading.Event()
    deltas: asyncio.Queue = asyncio.Queue()
    outbox: asyncio.Queue = asyncio.Queue()
    spoken: list[str] = []
    speeches: list[asyncio.Future] = []

    def put(item: Any) -> None:
        try:
            loop.call_soon_threadsafe(deltas.put_nowait, item)
        except RuntimeError:  # the turn was cancelled and the loop has moved on
            pass

    providers_to_try = candidates(brain) or [provider]

    def pump() -> None:
        """Stream from the fastest model; if it fails before saying anything, move straight on to the next one."""
        system = system_prompt()
        messages = session.messages(user_text)
        last: Exception | None = None
        try:
            early = prefetch_take(session, user_text) if use_prefetch else None
            if early is not None:
                # Already answering since your first pause: carry on from there.
                with tracing.span("early answer", "model_attempt", streamed=True, prefetched=True,
                                  head_start_ms=round((time.monotonic() - early.started) * 1000, 1)) as sp:
                    pieces = 0
                    try:
                        for piece in early.stream(stop):
                            pieces += 1
                            put(piece)
                    except Exception as e:  # it had already spoken: don't start a second answer
                        if pieces:
                            put(e)
                            return
                        logger.info("Talk: the early answer failed (%s); asking again.", e)
                    finally:
                        sp.set(pieces=pieces)
                    if pieces or stop.is_set():
                        return
            for p in providers_to_try:
                if stop.is_set():
                    return
                said = False
                pieces = 0
                try:
                    with tracing.span(p.name, "model_attempt", provider=p.name, model=talk_model(p), streamed=True) as sp:
                        try:
                            for piece in streamer(p, system, messages, stop):
                                if not said:
                                    sp.set(first_piece_ms=round((time.time() - sp.start) * 1000, 1))
                                said = True
                                pieces += 1
                                put(piece)
                        finally:
                            sp.set(pieces=pieces)
                    _benched.pop(p.name, None)
                    return
                except Exception as e:
                    last = e
                    if said:  # it already spoke: don't start a second answer from another model
                        put(e)
                        return
                    _benched[p.name] = time.monotonic()
                    logger.warning("Talk: %s failed (%s); trying the next model.", getattr(p, "label", p.name), e)
            if last is not None:
                put(last)
        finally:
            put(None)

    async def speak(text: str) -> bytes:
        if not config.TTS_ENABLED:
            return b""
        latency.mark("tts_start")
        with tracing.span("text to speech", "tts", chars=len(text)) as sp:
            try:
                audio = await asyncio.wait_for(synth(text), timeout=15)
            except Exception as e:
                logger.info("Talk: speech for one sentence failed (%s); the HUD will use the system voice.", e)
                sp.fail(type(e).__name__, e)
                return b""
            sp.set(audio_bytes=len(audio or b""))
        if audio:
            latency.mark("tts_first")
        return audio

    async def speak_stream(text: str, pieces: asyncio.Queue) -> None:
        """Put this sentence's audio on `pieces` as it is made (then None). Small pieces are merged a little."""
        with tracing.span("text to speech", "tts", chars=len(text), streamed=True) as sp:
            await _speak_stream(text, pieces, sp)

    async def _speak_stream(text: str, pieces: asyncio.Queue, sp) -> None:
        try:
            if not config.TTS_ENABLED:
                return
            latency.mark("tts_start")
            buf = bytearray()
            first = True
            agen = synth_stream(text).__aiter__()
            started = time.monotonic()
            while True:
                # The voice service can be slow on some connections. If the first sound of a sentence isn't here
                # in time, the HUD reads it with the computer's own voice instead of leaving a long silence.
                wait = tts_deadline(started, languages.has_urdu(text)) if first else 10.0
                try:
                    piece = await asyncio.wait_for(agen.__anext__(), timeout=wait)
                except StopAsyncIteration:
                    break
                except asyncio.TimeoutError:
                    if first and not buf:
                        _tts_slow[0] = time.monotonic()
                        logger.info("Talk: the online voice took over %.1fs; using the system voice.", wait)
                        sp.fail("SlowVoice", f"no audio after {wait:.1f}s; the system voice read it")
                        return
                    raise
                buf.extend(piece)
                if len(buf) >= (STREAM_FIRST_BYTES if first else STREAM_PIECE_BYTES):
                    if first:
                        latency.mark("tts_first")
                        sp.set(first_audio_ms=round((time.monotonic() - started) * 1000, 1))
                    pieces.put_nowait(bytes(buf))
                    buf.clear()
                    first = False
            if buf:
                if first:
                    latency.mark("tts_first")
                pieces.put_nowait(bytes(buf))
        except asyncio.CancelledError:
            raise
        except Exception as e:
            logger.info("Talk: streamed speech for one sentence failed (%s).", e)
            sp.fail(type(e).__name__, e)
        finally:
            pieces.put_nowait(None)

    async def emit_streamed(seq: int, text: str, pieces: asyncio.Queue) -> None:
        part = 0
        while True:
            piece = await pieces.get()
            if piece is None:
                break
            b64 = base64.b64encode(piece).decode()
            if part == 0:
                await emit({"type": "talk_chunk", "seq": seq, "text": text, "audio": b64, "stream": True,
                            "emotion": emotion(text)})
            else:
                await emit({"type": "talk_audio", "seq": seq, "part": part, "audio": b64})
            part += 1
        if part == 0:  # no audio at all: the HUD reads the text with the system voice
            await emit({"type": "talk_chunk", "seq": seq, "text": text, "audio": None, "emotion": emotion(text)})
        else:
            await emit({"type": "talk_audio", "seq": seq, "part": part, "audio": None, "final": True})

    async def emitter() -> None:
        seq = 0
        while True:
            item = await outbox.get()
            if item is None:
                return
            text, fut = item
            if isinstance(fut, asyncio.Queue):
                await emit_streamed(seq, text, fut)
                seq += 1
                continue
            audio = await fut
            await emit(
                {
                    "type": "talk_chunk",
                    "seq": seq,
                    "text": text,
                    "audio": base64.b64encode(audio).decode() if audio else None,
                    "emotion": emotion(text),
                }
            )
            seq += 1

    def queue_sentences(sentences: list[str]) -> None:
        for s in sentences:
            if not spoken:
                latency.mark("reply")  # in Talk mode: the first sentence is ready
            spoken.append(s)
            words = voice.clean_for_speech(s) or s
            if streaming:
                pieces: asyncio.Queue = asyncio.Queue()
                speeches.append(asyncio.ensure_future(speak_stream(words, pieces)))
                outbox.put_nowait((s, pieces))
                continue
            fut = asyncio.ensure_future(speak(words))
            speeches.append(fut)
            outbox.put_nowait((s, fut))

    parser = TalkParser()
    worker = threading.Thread(target=tracing.bind(pump), daemon=True)
    emitter_task = asyncio.create_task(emitter())
    await emit({"type": "talk_state", "state": "thinking"})
    failure: str | None = None
    try:
        worker.start()
        while True:
            piece = await deltas.get()
            if piece is None:
                break
            if isinstance(piece, Exception):
                failure = str(piece)
                break
            queue_sentences(parser.feed(piece))
        rest, task = parser.finish()
        queue_sentences(rest)
        if failure and not spoken:
            logger.warning("Talk model failed: %s", failure)
            await emit({"type": "talk_error", "text": "I lost the connection to my model. Try me again in a moment."})
            task = None
        outbox.put_nowait(None)
        await emitter_task
        reply = " ".join(spoken).strip()
        if reply:
            session.remember(user_text, reply)
        await emit({"type": "talk_done", "text": reply, "task": task})
        return task
    except asyncio.CancelledError:
        stop.set()
        emitter_task.cancel()
        for fut in speeches:
            fut.cancel()
        raise
    finally:
        stop.set()
