"""
The brain: one interface over several LLM backends, all using NATIVE tool
calling (no "please answer in JSON" prompting, which is what made v2 brittle).

    Gemini            - free tier, fast, vision. Default first choice.
    Anthropic         - Claude, through its native Messages API.
    OpenAI-compatible - OpenAI, DeepSeek, Groq, OpenRouter, LM Studio, vLLM ...
    Ollama            - fully local fallback (needs a tool-capable model).

`Brain` tries providers in the order given by LLM_PROVIDERS. When one is
rate-limited (the 429s in your old logs) or unreachable, it is benched for
a cooldown and the next one answers instead, mid-conversation.

Conversation history is stored in a provider-neutral format:

    {"role": "user", "text": str, "image_b64": str | None}
    {"role": "assistant", "text": str, "tool_calls": [ToolCall], "raw": {...}, "provider": str}
    {"role": "tool", "tool_call_id": str, "name": str, "content": str}
"""

from __future__ import annotations

import contextvars
import json
import logging
import re
import time
import uuid
from dataclasses import dataclass, field
from typing import Any

import requests

from . import config, tracing

logger = logging.getLogger(__name__)


# ============================================================ types


# prompts.CACHE_BREAK: the stable part of the system prompt comes before it (cached by providers), the clock and
# recalled memory after it. Kept here as a copy so this module doesn't import prompts.
CACHE_BREAK = "\n\n<!-- dynamic -->\n"


def _plain(system: str) -> str:
    return system.replace(CACHE_BREAK, "\n\n")


def _anthropic_system(system: str) -> list[dict] | str:
    """System as blocks with a cache point after the stable part: later steps reuse the tools and the rules."""
    head, sep, tail = system.partition(CACHE_BREAK)
    if not sep:
        return system
    blocks: list[dict] = [{"type": "text", "text": head, "cache_control": {"type": "ephemeral"}}]
    if tail.strip():
        blocks.append({"type": "text", "text": tail})
    return blocks


def _cache_last_message(messages: list[dict]) -> list[dict]:
    """Mark the newest message so the next step of the same task reuses everything before it."""
    if messages and isinstance(messages[-1].get("content"), list) and messages[-1]["content"]:
        last = messages[-1]["content"][-1]
        if isinstance(last, dict) and last.get("type") in ("text", "image", "tool_result", "tool_use") and (last.get("type") != "text" or last.get("text")):
            messages[-1]["content"][-1] = {**last, "cache_control": {"type": "ephemeral"}}
    return messages


@dataclass
class ToolCall:
    id: str
    name: str
    args: dict[str, Any]


@dataclass
class AssistantTurn:
    text: str
    tool_calls: list[ToolCall] = field(default_factory=list)
    raw: Any = None
    provider: str = ""
    model: str = ""
    usage: dict = field(default_factory=dict)  # {"in": prompt tokens, "out": reply tokens} when the provider says


@dataclass
class ToolSpec:
    name: str
    description: str
    parameters: dict[str, Any]


class ProviderError(RuntimeError):
    """Non-recoverable for this request (bad key, bad request...)."""


_BLOCK_REASONS = {"SAFETY", "PROHIBITED_CONTENT", "BLOCKLIST", "SPII", "RECITATION", "IMAGE_SAFETY"}


class ProviderBlocked(ProviderError):
    """The provider's safety filter refused this conversation (usually page text it read). Another brain may answer,
    and the same brain will answer the next request once that text is gone."""


class ProviderUnavailable(ProviderError):
    """Rate-limited, overloaded or unreachable - try the next provider."""

    def __init__(self, message: str, cooldown: float = 60.0):
        super().__init__(message)
        self.cooldown = cooldown


def _new_id() -> str:
    return "call_" + uuid.uuid4().hex[:12]


def _usage(tokens_in: Any, tokens_out: Any, cached: Any = None) -> dict:
    """Token counts as {"in", "out", "cached"}; a count the provider didn't send stays out (never guessed).
    "cached" is the part of "in" the provider read from its prompt cache (cheaper and faster)."""
    out = {}
    for k, v in (("in", tokens_in), ("out", tokens_out), ("cached", cached)):
        if isinstance(v, int | float) and not isinstance(v, bool) and v >= 0:
            out[k] = int(v)
    return out


# ------------------------------------------------------------ model tiers (router.py)
# The speed engine (router.py) asks for a cheaper or a stronger model for one call by setting this before
# brain.complete runs: {"tier": "fast"|"strong", "provider": preferred provider or "", "models": {provider: model}}.
# Each provider uses its picked model for that one call only; its own configured model never changes.
MODEL_PICK: contextvars.ContextVar[dict | None] = contextvars.ContextVar("zuvo_model_pick", default=None)
_BAD_PICKS: set[tuple[str, str]] = set()  # (provider, model) a key can't use: never picked again this session


def picked_model(provider: str, default: str = "") -> str:
    """The model the router picked for this provider for the current call, or `default`."""
    pick = MODEL_PICK.get()
    if not pick:
        return default
    model = str((pick.get("models") or {}).get(provider) or "")
    if not model or (provider, model) in _BAD_PICKS:
        return default
    return model


def pick_failed(provider: str, model: str) -> None:
    """A picked model doesn't work with this key (retired, no access): fall back to the configured one from now on."""
    if model:
        _BAD_PICKS.add((provider, model))
        logger.info("speed engine: %s can't use %s, using its own model instead", provider, model)


def _post(url: str, payload: dict, headers: dict | None = None, timeout: int | None = None) -> requests.Response:
    try:
        return requests.post(url, json=payload, headers=headers or {}, timeout=timeout or config.LLM_TIMEOUT_SECONDS)
    except requests.exceptions.ConnectionError as e:
        raise ProviderUnavailable(f"Can't reach {url.split('/')[2]}", cooldown=30) from e
    except requests.exceptions.Timeout as e:
        raise ProviderUnavailable(f"{url.split('/')[2]} timed out", cooldown=20) from e


def _retry_after_seconds(resp: requests.Response, default: float) -> float:
    header = resp.headers.get("retry-after")
    if header:
        try:
            return float(header)
        except ValueError:
            pass
    m = re.search(r'"retryDelay"\s*:\s*"(\d+(?:\.\d+)?)s"', resp.text)
    if m:
        return float(m.group(1))
    return default


def _image_type(b64: str) -> str:
    """Media type from the first bytes. Claude refuses a PNG that is labelled JPEG (pasted pictures are PNG)."""
    head = (b64 or "")[:16]
    if head.startswith("iVBOR"):
        return "image/png"
    if head.startswith("R0lGOD"):
        return "image/gif"
    if head.startswith("UklGR"):
        return "image/webp"
    return "image/jpeg"


_MODEL_GONE = re.compile(r"model_not_found|does not exist|decommissioned|no longer supported|not_found_error|unknown model|invalid model", re.I)
_NO_CREDIT = re.compile(r"credit balance|insufficient_quota|insufficient balance|billing|payment required|exceeded your current quota", re.I)


def _heal_model(pid: str, label: str, current: str, key: str, base: str, attr: str) -> str:
    """The saved model was retired or isn't on this key. Pick the best one the key can use, remember it, and
    return it ("" if nothing better was found). This is what keeps Groq working when it retires a model."""
    from . import model_catalog

    rows = model_catalog.fetch(pid, key, base)
    new = model_catalog.best(pid, [r for r in rows if r["id"] != current])
    if not new:
        return ""
    logger.warning("%s model '%s' is gone; switching to '%s'", label, current, new)
    setattr(config, attr, new)
    try:
        from . import onboarding

        onboarding.write_env({attr: new})
    except Exception as e:  # never let bookkeeping break a reply
        logger.info("Couldn't save the new %s model: %s", label, e)
    return new


# ============================================================ Gemini

_GEMINI_SCHEMA_KEYS = {
    "type",
    "description",
    "properties",
    "required",
    "items",
    "enum",
    "nullable",
    "minimum",
    "maximum",
    "format",
}


def _gemini_schema(schema: Any) -> Any:
    """Gemini accepts an OpenAPI subset - strip keys it rejects."""
    if isinstance(schema, dict):
        out: dict[str, Any] = {}
        for k, v in schema.items():
            if k not in _GEMINI_SCHEMA_KEYS:
                continue
            if k == "properties":
                out[k] = {pk: _gemini_schema(pv) for pk, pv in v.items()}
            elif k == "items":
                out[k] = _gemini_schema(v)
            elif k == "format" and v not in ("enum", "date-time"):
                continue
            else:
                out[k] = v
        return out
    return schema


_GEMINI_SKIP = ("image", "tts", "live", "audio", "embedding", "aqa", "learnlm", "robotics", "computer-use")
_GEMINI_API = "https://generativelanguage.googleapis.com/v1beta"


class GeminiProvider:
    """Gemini with automatic model rotation.

    The free tier has a separate *daily* quota per model. When the configured
    model runs out (429 with a retry delay of hours), Zuvo moves to the next
    flash model the key can use instead of falling back to a slow local model.
    The candidate list is discovered from the API once per session.
    """

    name = "gemini"
    supports_vision = True

    def __init__(self) -> None:
        self.model = config.GEMINI_MODEL
        self._candidates: list[str] | None = None
        self._benched: dict[str, float] = {}
        self._dead: set[str] = set()
        self._no_thinking_cfg: set[str] = set()
        self._good: str | None = None
        self._bench_loaded = False

    @property
    def configured(self) -> bool:
        return bool(config.GEMINI_API_KEY)

    def candidates(self) -> list[str]:
        if self._candidates is None:
            found: list[str] = []
            try:
                resp = requests.get(
                    f"{_GEMINI_API}/models?pageSize=200", headers={"x-goog-api-key": config.GEMINI_API_KEY}, timeout=10
                )
                for m in resp.json().get("models", []):
                    mid = m.get("name", "").split("/")[-1]
                    if (
                        "generateContent" in m.get("supportedGenerationMethods", [])
                        and "flash" in mid
                        and not any(k in mid for k in _GEMINI_SKIP)
                    ):
                        found.append(mid)
            except Exception as e:  # discovery is best effort
                logger.info("Gemini model discovery failed: %s", e)

            def rank(mid: str) -> tuple:
                nums = [int(n) for n in re.findall(r"\d+", mid)[:2]] + [0, 0]
                return (-nums[0], -nums[1], "lite" in mid, "preview" in mid or "exp" in mid, len(mid))

            extra = [m for m in config.GEMINI_FALLBACK_MODELS if m]
            ordered = [config.GEMINI_MODEL] + extra + sorted(found, key=rank)
            seen: set[str] = set()
            self._candidates = [m for m in ordered if not (m in seen or seen.add(m))][:8]
            logger.info("Gemini models in rotation: %s", ", ".join(self._candidates))
        return self._candidates

    def _bench(self, model: str, seconds: float) -> None:
        """Skip a model for a while, and remember that across restarts (a fresh start used to re-pay the timeout)."""
        self._benched[model] = time.time() + seconds
        try:
            from . import memory

            now = time.time()
            # Remembered for at most 10 minutes across a restart, so a blip can't lock every model out for long.
            keep = {m: min(t, now + 600) for m, t in self._benched.items() if t > now}
            memory.kv_set("gemini_benched", json.dumps(keep))
        except Exception:
            pass

    def _load_benched(self) -> None:
        if self._bench_loaded:
            return
        self._bench_loaded = True
        try:
            from . import memory

            saved = json.loads(memory.kv_get("gemini_benched", "{}") or "{}")
        except Exception:
            return
        now = time.time()
        for model, until in saved.items():
            if isinstance(until, (int, float)) and until > now:
                self._benched[model] = max(self._benched.get(model, 0), float(until))

    def _usable(self) -> list[str]:
        self._load_benched()
        now = time.time()
        order = list(self.candidates())
        good = self._last_good()
        if good in order:  # sticky: start with the model that answered last time
            order.remove(good)
            order.insert(0, good)
        usable = [m for m in order if m not in self._dead and self._benched.get(m, 0) <= now]
        if not usable:
            # Everything is benched. Rather than refuse, try the one that comes back soonest.
            alive = [m for m in order if m not in self._dead]
            if alive:
                usable = [min(alive, key=lambda m: self._benched.get(m, 0))]
        return usable

    def _last_good(self) -> str | None:
        if self._good is None:
            try:
                from . import memory

                self._good = memory.kv_get("gemini_last_good", "") or ""
            except Exception:
                self._good = ""
        return self._good or None

    def _remember_good(self, model: str) -> None:
        if model != self._good:
            self._good = model
            try:
                from . import memory

                memory.kv_set("gemini_last_good", model)
            except Exception:
                pass

    def _contents(self, messages: list[dict], model: str | None = None) -> list[dict]:
        contents: list[dict] = []
        model = model or self.model

        def push(role: str, parts: list[dict]) -> None:
            if not parts:
                return
            if contents and contents[-1]["role"] == role:
                contents[-1]["parts"].extend(parts)
            else:
                contents.append({"role": role, "parts": parts})

        for m in messages:
            if m["role"] == "user":
                parts: list[dict] = []
                if m.get("text"):
                    parts.append({"text": m["text"]})
                if m.get("image_b64"):
                    parts.append({"inline_data": {"mime_type": "image/jpeg", "data": m["image_b64"]}})
                push("user", parts)
            elif m["role"] == "assistant":
                same_model = m.get("model", model) == model
                if m.get("provider") == "gemini" and m.get("raw") and same_model:
                    # Replay verbatim - Gemini 3 requires its own thought signatures back.
                    push("model", list(m["raw"].get("parts", [])))
                else:
                    parts = []
                    if m.get("text"):
                        parts.append({"text": m["text"]})
                    for i, tc in enumerate(m.get("tool_calls", [])):
                        part: dict[str, Any] = {"functionCall": {"name": tc.name, "args": tc.args}}
                        if i == 0:
                            part["thoughtSignature"] = "skip_thought_signature_validator"
                        parts.append(part)
                    push("model", parts)
            elif m["role"] == "tool":
                push("user", [{"functionResponse": {"name": m["name"], "response": {"result": m["content"]}}}])
        return contents

    def complete(self, system: str, messages: list[dict], tools: list[ToolSpec]) -> AssistantTurn:
        if not self.configured:
            raise ProviderUnavailable("GEMINI_API_KEY not set", cooldown=3600)
        decls = [
            {"name": t.name, "description": t.description, "parameters": _gemini_schema(t.parameters)} for t in tools
        ]
        headers = {"x-goog-api-key": config.GEMINI_API_KEY}
        last_error = "no Gemini model available"
        usable = self._usable()
        want = picked_model(self.name)
        if want and want not in self._dead and self._benched.get(want, 0) <= time.time():
            usable = [want] + [m for m in usable if m != want]
        for idx, model in enumerate(usable):
            last_resort = idx == len(usable) - 1
            timeout = (
                config.LLM_TIMEOUT_SECONDS
                if last_resort
                else min(config.LLM_FAST_FAIL_SECONDS, config.LLM_TIMEOUT_SECONDS)
            )
            payload: dict[str, Any] = {
                "systemInstruction": {"parts": [{"text": _plain(system)}]},
                "contents": self._contents(messages, model),
            }
            if decls:
                payload["tools"] = [{"functionDeclarations": decls}]
            if model.startswith("gemini-3") and model not in self._no_thinking_cfg:
                # A voice assistant needs answers in seconds; low thinking keeps Gemini 3 snappy.
                payload["generationConfig"] = {"thinkingConfig": {"thinkingLevel": "low"}}
            url = f"{_GEMINI_API}/models/{model}:generateContent"
            resp = None
            for attempt in range(3):
                try:
                    resp = _post(url, payload, headers, timeout=timeout)
                except ProviderUnavailable as e:
                    if "timed out" not in str(e):
                        raise  # offline: no point trying other models
                    self._bench(model, 1800)
                    last_error = f"{model} timed out"
                    logger.warning("Gemini %s timed out, rotating", model)
                    resp = None
                    break
                if resp.status_code == 400 and "thinking" in resp.text.lower() and "generationConfig" in payload:
                    self._no_thinking_cfg.add(model)
                    payload.pop("generationConfig", None)
                    continue
                if resp.status_code in (429, 500, 503):
                    wait = _retry_after_seconds(resp, 2.0 * (attempt + 1))
                    if wait > 35 or attempt == 2:
                        # Three quick 429s in a row usually means this model has no free quota for this key.
                        self._bench(model, max(wait, 30) if wait > 35 else 900)
                        last_error = f"{model} busy ({resp.status_code}, retry in {int(wait)}s)"
                        logger.warning("Gemini %s unavailable for %.0fs, rotating", model, wait)
                        resp = None
                        break
                    tracing.note_retry(f"{model} {resp.status_code}")
                    time.sleep(wait)
                    continue
                break
            if resp is None:
                continue
            if resp.status_code == 404:
                self._dead.add(model)
                if model == want:
                    pick_failed(self.name, model)
                last_error = f"{model} not found"
                continue
            if resp.status_code in (401, 403):
                raise ProviderUnavailable(f"Gemini rejected the API key: {resp.text[:200]}", cooldown=3600)
            if not resp.ok:
                if model == want and len(usable) > 1 and resp.status_code == 400:
                    pick_failed(self.name, model)  # the cheap model refused this request: the usual one answers
                    continue
                raise ProviderError(f"Gemini error {resp.status_code}: {resp.text[:400]}")
            if model != want:  # a one-off cheaper/stronger pick never becomes the model Zuvo starts with
                self.model = model
                self._remember_good(model)
            return self._parse(resp.json(), model)
        soonest = min((t for m, t in self._benched.items() if m not in self._dead), default=time.time() + 600)
        raise ProviderUnavailable(last_error, cooldown=max(30, soonest - time.time()))

    def _parse(self, data: dict, model: str) -> AssistantTurn:
        candidates = data.get("candidates") or []
        if not candidates:
            reason = data.get("promptFeedback", {}).get("blockReason", "no candidates")
            if reason != "no candidates":
                raise ProviderBlocked(f"Gemini returned nothing ({reason})")
            raise ProviderError(f"Gemini returned nothing ({reason})")
        finish = str(candidates[0].get("finishReason") or "")
        if finish in _BLOCK_REASONS and not (candidates[0].get("content") or {}).get("parts"):
            raise ProviderBlocked(f"Gemini returned nothing ({finish})")
        content = candidates[0].get("content") or {"role": "model", "parts": []}
        text_parts: list[str] = []
        calls: list[ToolCall] = []
        for part in content.get("parts", []):
            if "functionCall" in part:
                fc = part["functionCall"]
                calls.append(ToolCall(id=fc.get("id") or _new_id(), name=fc["name"], args=fc.get("args") or {}))
            elif "text" in part and not part.get("thought"):
                text_parts.append(part["text"])
        content.setdefault("role", "model")
        meta = data.get("usageMetadata") or {}
        return AssistantTurn(
            text="".join(text_parts).strip(),
            tool_calls=calls,
            raw=content,
            provider=self.name,
            model=model,
            usage=_usage(meta.get("promptTokenCount"), (meta.get("candidatesTokenCount") or 0) + (meta.get("thoughtsTokenCount") or 0) if meta else None,
                         meta.get("cachedContentTokenCount")),
        )


# ============================================================ OpenAI-compatible


# ------------------------------------------------------------ fitting a free plan's size limit
# Groq's free plan caps how many tokens one request may use (per model, e.g. 6,000-12,000 tokens a minute). Zuvo's
# normal request (instructions + ~50 tools) is about 10,000 tokens, so a key that passed its tiny Settings test
# then failed on every real message ("too big for the plan"), and with no other brain Zuvo said it had no AI.
# Now the limit in the provider's answer is remembered and the request is shrunk to fit it: short tool
# descriptions, long tool results cut, the instructions trimmed, and (only if still needed) the least likely tools
# left out. A request that already fits is never changed.
_TOO_BIG = re.compile(r"request too large|tokens per minute|\bTPM\b|reduce your message size|context_length_exceeded"
                      r"|maximum context length|too many tokens", re.I)
_LIMIT = re.compile(r"Limit\s*:?\s*(\d{3,7})\D{1,40}?Requested\s*:?\s*(\d{3,7})", re.I)
_SIZE_LIMITS: dict[tuple[str, str], int] = {}  # (provider, model) -> tokens one request may use


def _tokens(obj: Any) -> int:
    """A cautious token estimate (about 3.3 characters a token for English, JSON and code)."""
    return int(len(json.dumps(obj, ensure_ascii=False)) / 3.3) + 1


def _first_sentence(text: str, cap: int = 140) -> str:
    text = " ".join(str(text or "").split())
    m = re.match(r"(.{20,}?[.!?])(\s|$)", text)
    out = m.group(1) if m else text
    return out if len(out) <= cap else out[: cap - 1].rstrip() + "…"


def _lean_schema(schema: Any) -> Any:
    """A tool's parameters without the long per-field descriptions (names, types and required stay)."""
    if isinstance(schema, dict):
        return {k: _lean_schema(v) for k, v in schema.items() if k not in ("description", "examples", "title")}
    if isinstance(schema, list):
        return [_lean_schema(v) for v in schema]
    return schema


def fit_payload(payload: dict, limit: int) -> dict:
    """A copy of an OpenAI-style request made small enough for `limit` tokens (input + room for the answer)."""
    out = json.loads(json.dumps(payload))
    answer = max(512, min(2048, limit // 5))
    out["max_tokens"] = answer
    budget = int(limit * 0.92) - answer

    def size() -> int:
        return _tokens({k: out[k] for k in ("messages", "tools") if k in out})

    if size() <= budget:
        return out
    for t in out.get("tools") or []:  # 1. short tool descriptions, lean parameters
        fn = t.get("function", {})
        fn["description"] = _first_sentence(fn.get("description", ""))
        fn["parameters"] = _lean_schema(fn.get("parameters") or {"type": "object", "properties": {}})
    if size() <= budget:
        return out
    msgs = out.get("messages") or []
    for m in msgs[1:-2]:  # 2. long tool results and old turns cut (the last two messages stay whole)
        if isinstance(m.get("content"), str) and len(m["content"]) > 1200:
            m["content"] = m["content"][:1200] + " …(cut to fit the plan's size limit)"
    if size() <= budget:
        return out
    if msgs and msgs[0].get("role") == "system" and isinstance(msgs[0].get("content"), str):  # 3. instructions
        sysmsg = msgs[0]["content"]
        rest = size() - _tokens(sysmsg)
        room = max(2500, int((budget - rest) * 3.3))
        if len(sysmsg) > room:
            head = int(room * 0.75)
            msgs[0]["content"] = sysmsg[:head] + "\n…\n" + sysmsg[-(room - head):]
    tools = out.get("tools") or []
    while tools and size() > budget and len(tools) > 8:  # 4. the last tools in the list go last
        tools.pop()
    return out


class OpenAIProvider:
    """Any OpenAI-compatible chat-completions endpoint.

    The base class reads the OPENAI_* settings (OpenAI itself, LM Studio, vLLM, any custom endpoint).
    The subclasses below only change which settings they read, so DeepSeek, Groq and OpenRouter can
    each hold their own key and sit in LLM_PROVIDERS next to each other.
    """

    name = "openai"
    label = "OpenAI-compatible"
    _prefix = "OPENAI"
    _default_vision = True

    def __init__(self) -> None:
        p = self._prefix
        self.base = getattr(config, f"{p}_BASE_URL", "").rstrip("/")
        self.model = getattr(config, f"{p}_MODEL", "")
        self.api_key = getattr(config, f"{p}_API_KEY", "")
        self.supports_vision = config._get_bool(f"{p}_VISION", self._default_vision)

    @property
    def configured(self) -> bool:
        local = "localhost" in self.base or "127.0.0.1" in self.base
        return bool(self.api_key) or local

    def _messages(self, system: str, messages: list[dict]) -> list[dict]:
        out: list[dict] = [{"role": "system", "content": _plain(system)}]
        for m in messages:
            if m["role"] == "user":
                if m.get("image_b64") and self.supports_vision:
                    out.append(
                        {
                            "role": "user",
                            "content": [
                                {"type": "text", "text": m.get("text") or "Screenshot:"},
                                {"type": "image_url", "image_url": {"url": f"data:{_image_type(m['image_b64'])};base64,{m['image_b64']}"}},
                            ],
                        }
                    )
                else:
                    out.append({"role": "user", "content": m.get("text") or ""})
            elif m["role"] == "assistant":
                msg: dict[str, Any] = {"role": "assistant", "content": m.get("text") or None}
                if m.get("tool_calls"):
                    msg["tool_calls"] = [
                        {
                            "id": tc.id,
                            "type": "function",
                            "function": {"name": tc.name, "arguments": json.dumps(tc.args)},
                        }
                        for tc in m["tool_calls"]
                    ]
                out.append(msg)
            elif m["role"] == "tool":
                out.append({"role": "tool", "tool_call_id": m["tool_call_id"], "content": m["content"]})
        return out

    def complete(self, system: str, messages: list[dict], tools: list[ToolSpec]) -> AssistantTurn:
        if not self.configured:
            raise ProviderUnavailable(f"{self.label}: no API key set", cooldown=3600)
        want = picked_model(self.name)
        payload: dict[str, Any] = {"model": want or self.model, "messages": self._messages(system, messages)}
        if tools:
            payload["tools"] = [
                {
                    "type": "function",
                    "function": {"name": t.name, "description": t.description, "parameters": t.parameters},
                }
                for t in tools
            ]
        headers = {"Authorization": f"Bearer {self.api_key}"} if self.api_key else {}
        known = _SIZE_LIMITS.get((self.name, payload["model"]))
        if known:
            payload = fit_payload(payload, known)
        resp = _post(f"{self.base}/chat/completions", payload, headers)
        if resp.status_code in (413, 429, 400) and _TOO_BIG.search(resp.text or ""):
            m = _LIMIT.search(resp.text or "")
            limit = int(m.group(1)) if m else int(_tokens(payload) * 0.7)
            asked = int(m.group(2)) if m else 0
            if not m or asked > limit:  # the request itself is too big (not just a busy minute)
                _SIZE_LIMITS[(self.name, payload["model"])] = limit
                small = fit_payload(payload, limit)
                logger.info("%s %s allows %d tokens a request; shrank the request from ~%d to ~%d tokens",
                            self.label, payload["model"], limit, _tokens(payload), _tokens(small))
                payload = small
                resp = _post(f"{self.base}/chat/completions", payload, headers)
                if resp.status_code in (413, 400) and _TOO_BIG.search(resp.text or ""):
                    raise ProviderUnavailable(
                        f"{self.label}: request too big for the plan ({payload['model']} allows {limit} tokens a "
                        f"request). Pick a model with a bigger limit in Settings > Brain, or add another AI key.",
                        cooldown=300,
                    )
        if want and want != self.model and resp.status_code in (400, 403, 404):
            pick_failed(self.name, want)  # the picked model isn't available: the configured one answers
            payload["model"] = self.model
            resp = _post(f"{self.base}/chat/completions", payload, headers)
        if resp.status_code in (400, 404) and _MODEL_GONE.search(resp.text or ""):
            healed = _heal_model(self.name, self.label, self.model, self.api_key, self.base, f"{self._prefix}_MODEL")
            if not healed:
                raise ProviderUnavailable(
                    f"{self.label} model '{self.model}' isn't available. Pick another one in Settings > Brain.",
                    cooldown=3600,
                )
            self.model = payload["model"] = healed
            resp = _post(f"{self.base}/chat/completions", payload, headers)
        if resp.status_code == 402 or (not resp.ok and _NO_CREDIT.search(resp.text or "")):
            raise ProviderUnavailable(f"{self.label} says the account is out of credit: {resp.text[:200]}", cooldown=3600)
        if resp.status_code in (429, 500, 502, 503):
            raise ProviderUnavailable(
                f"{self.label} busy ({resp.status_code})", cooldown=max(_retry_after_seconds(resp, 30), 15)
            )
        if resp.status_code in (401, 403):
            raise ProviderUnavailable(f"{self.label} rejected the API key: {resp.text[:200]}", cooldown=3600)
        if resp.status_code == 413:
            # Groq's free tier caps tokens per request; a long task with screenshots can go over it.
            raise ProviderUnavailable(f"{self.label}: request too big for the plan's limit", cooldown=60)
        if resp.status_code == 400 and "tool_use_failed" in (resp.text or ""):
            raise ProviderUnavailable(f"{self.label} wrote a broken tool call", cooldown=5)
        if not resp.ok:
            raise ProviderError(f"{self.label} error {resp.status_code}: {resp.text[:400]}")
        data = resp.json()
        msg = data["choices"][0]["message"]
        use = data.get("usage") or {}
        calls = []
        for tc in msg.get("tool_calls") or []:
            fn = tc.get("function", {})
            try:
                args = json.loads(fn.get("arguments") or "{}")
            except json.JSONDecodeError:
                args = {}
            calls.append(ToolCall(id=tc.get("id") or _new_id(), name=fn.get("name", ""), args=args))
        return AssistantTurn(
            text=(msg.get("content") or "").strip(),
            tool_calls=calls,
            raw=msg,
            provider=self.name,
            model=data.get("model") or self.model,
            usage=_usage(use.get("prompt_tokens"), use.get("completion_tokens"),
                         (use.get("prompt_tokens_details") or {}).get("cached_tokens") if isinstance(use.get("prompt_tokens_details"), dict) else use.get("prompt_cache_hit_tokens")),
        )


class DeepSeekProvider(OpenAIProvider):
    """DeepSeek. Use a model with tool calling (deepseek-chat); the reasoning-only models can't drive tools."""

    name = "deepseek"
    label = "DeepSeek"
    _prefix = "DEEPSEEK"
    _default_vision = False


class GroqProvider(OpenAIProvider):
    """Groq: fast, with a free tier. Pick a tool-capable model from console.groq.com/docs/models."""

    name = "groq"
    label = "Groq"
    _prefix = "GROQ"
    _default_vision = False


class OpenRouterProvider(OpenAIProvider):
    """OpenRouter: one key for hundreds of models, including free ones. Set OPENROUTER_MODEL to any model id."""

    name = "openrouter"
    label = "OpenRouter"
    _prefix = "OPENROUTER"
    _default_vision = False


class MistralProvider(OpenAIProvider):
    """Mistral. The free "Experiment" plan covers most models, rate-limited."""

    name = "mistral"
    label = "Mistral"
    _prefix = "MISTRAL"
    _default_vision = False


class CerebrasProvider(OpenAIProvider):
    """Cerebras: free tier and extremely fast."""

    name = "cerebras"
    label = "Cerebras"
    _prefix = "CEREBRAS"
    _default_vision = False


class XAIProvider(OpenAIProvider):
    """xAI Grok (paid)."""

    name = "xai"
    label = "Grok (xAI)"
    _prefix = "XAI"
    _default_vision = False


class TogetherProvider(OpenAIProvider):
    """Together AI: open models, pay as you go."""

    name = "together"
    label = "Together AI"
    _prefix = "TOGETHER"
    _default_vision = False


# ============================================================ Anthropic (Claude)

_ANTHROPIC_API = "https://api.anthropic.com/v1"
_ANTHROPIC_VERSION = "2023-06-01"


def _anthropic_id(raw_id: str) -> str:
    """Anthropic only accepts [a-zA-Z0-9_-] up to 64 chars in tool ids. Ids from other providers
    (after a mid-conversation failover) are mapped the same way on both the call and its result."""
    return re.sub(r"[^a-zA-Z0-9_-]", "_", raw_id or "")[:64] or "call_unknown"


class AnthropicProvider:
    """Claude through the native Messages API (native tool use, vision)."""

    name = "anthropic"
    label = "Claude"
    supports_vision = True

    def __init__(self) -> None:
        self.model = config.ANTHROPIC_MODEL

    @property
    def configured(self) -> bool:
        return bool(config.ANTHROPIC_API_KEY)

    def _messages(self, messages: list[dict]) -> list[dict]:
        """Provider-neutral history -> Anthropic messages.

        Anthropic wants strictly alternating roles, every tool_use answered by a tool_result in the very
        next user message, and tool_result blocks first inside that message. History that came from
        another provider, or that was cut short by Stop, can break those rules, so it is repaired here.
        """
        out: list[dict] = []

        def push(role: str, blocks: list[dict]) -> None:
            if not blocks:
                return
            if out and out[-1]["role"] == role:
                out[-1]["content"].extend(blocks)
            else:
                out.append({"role": role, "content": list(blocks)})

        for m in messages:
            if m["role"] == "user":
                blocks: list[dict] = []
                if m.get("image_b64"):
                    blocks.append(
                        {
                            "type": "image",
                            "source": {"type": "base64", "media_type": _image_type(m["image_b64"]), "data": m["image_b64"]},
                        }
                    )
                if m.get("text"):
                    blocks.append({"type": "text", "text": m["text"]})
                push("user", blocks)
            elif m["role"] == "assistant":
                blocks = []
                if m.get("text"):
                    blocks.append({"type": "text", "text": m["text"]})
                for tc in m.get("tool_calls", []):
                    blocks.append({"type": "tool_use", "id": _anthropic_id(tc.id), "name": tc.name, "input": tc.args})
                push("assistant", blocks)
            elif m["role"] == "tool":
                push(
                    "user",
                    [
                        {
                            "type": "tool_result",
                            "tool_use_id": _anthropic_id(m["tool_call_id"]),
                            "content": m.get("content") or "(no output)",
                        }
                    ],
                )
        return self._repair(out)

    @staticmethod
    def _repair(out: list[dict]) -> list[dict]:
        # 1. tool_result blocks must come first inside a user message.
        for msg in out:
            if msg["role"] == "user":
                msg["content"].sort(key=lambda b: b.get("type") != "tool_result")

        # 2. Drop tool_results that don't answer a tool_use in the message right before them,
        #    and answer any tool_use that was left hanging.
        fixed: list[dict] = []
        for msg in out:
            prev = fixed[-1] if fixed else None
            if msg["role"] == "user":
                asked = {b["id"] for b in prev["content"] if b["type"] == "tool_use"} if prev else set()
                msg["content"] = [b for b in msg["content"] if b["type"] != "tool_result" or b["tool_use_id"] in asked]
                answered = {b["tool_use_id"] for b in msg["content"] if b["type"] == "tool_result"}
                missing = [
                    {"type": "tool_result", "tool_use_id": i, "content": "(no result: the action was interrupted)"}
                    for i in sorted(asked - answered)
                ]
                msg["content"] = missing + msg["content"]
                if not msg["content"]:
                    continue
            if fixed and fixed[-1]["role"] == msg["role"]:
                fixed[-1]["content"].extend(msg["content"])
            else:
                fixed.append(msg)

        # 3. A conversation has to start with the user.
        if not fixed or fixed[0]["role"] != "user":
            fixed.insert(0, {"role": "user", "content": [{"type": "text", "text": "(conversation resumed)"}]})
        return fixed

    def complete(self, system: str, messages: list[dict], tools: list[ToolSpec]) -> AssistantTurn:
        if not self.configured:
            raise ProviderUnavailable("ANTHROPIC_API_KEY not set", cooldown=3600)
        want = picked_model(self.name)
        payload: dict[str, Any] = {
            "model": want or self.model,
            "max_tokens": config.ANTHROPIC_MAX_TOKENS,
            "system": _anthropic_system(system),
            "messages": _cache_last_message(self._messages(messages)),
        }
        if tools:
            specs = []
            for t in tools:
                schema = dict(t.parameters or {})
                schema.setdefault("type", "object")
                schema.setdefault("properties", {})
                specs.append({"name": t.name, "description": t.description, "input_schema": schema})
            payload["tools"] = specs
        headers = {
            "x-api-key": config.ANTHROPIC_API_KEY,
            "anthropic-version": _ANTHROPIC_VERSION,
            "content-type": "application/json",
        }
        resp = _post(f"{_ANTHROPIC_API}/messages", payload, headers)
        if want and want != self.model and (resp.status_code in (403, 404) or (resp.status_code == 400 and _MODEL_GONE.search(resp.text or ""))):
            pick_failed(self.name, want)  # never "heal" the saved model because a one-off pick was missing
            payload["model"] = self.model
            resp = _post(f"{_ANTHROPIC_API}/messages", payload, headers)
        if resp.status_code == 404 or (resp.status_code == 400 and _MODEL_GONE.search(resp.text or "")):
            healed = _heal_model(self.name, self.label, self.model, config.ANTHROPIC_API_KEY, "", "ANTHROPIC_MODEL")
            if not healed:
                raise ProviderUnavailable(
                    f"Claude model '{self.model}' isn't available for this key. Pick another one in Settings > Brain.",
                    cooldown=3600,
                )
            self.model = payload["model"] = healed
            resp = _post(f"{_ANTHROPIC_API}/messages", payload, headers)
        if resp.status_code in (429, 500, 502, 503, 529):
            raise ProviderUnavailable(
                f"Claude busy ({resp.status_code})", cooldown=max(_retry_after_seconds(resp, 30), 15)
            )
        if resp.status_code in (401, 403):
            raise ProviderUnavailable(f"Claude rejected the API key: {resp.text[:200]}", cooldown=3600)
        if resp.status_code == 404:
            raise ProviderUnavailable(f"Claude model '{self.model}' not found for this key", cooldown=3600)
        if resp.status_code == 402 or (resp.status_code == 400 and _NO_CREDIT.search(resp.text or "")):
            raise ProviderUnavailable(
                "Claude says this account has no credit left. Add credit at console.anthropic.com > Billing.",
                cooldown=3600,
            )
        if not resp.ok:
            raise ProviderError(f"Claude error {resp.status_code}: {resp.text[:400]}")
        return self._parse(resp.json())

    def _parse(self, data: dict) -> AssistantTurn:
        content = data.get("content") or []
        text_parts: list[str] = []
        calls: list[ToolCall] = []
        for block in content:
            kind = block.get("type")
            if kind == "text":
                text_parts.append(block.get("text", ""))
            elif kind == "tool_use":
                args = block.get("input")
                calls.append(
                    ToolCall(
                        id=block.get("id") or _new_id(),
                        name=block.get("name", ""),
                        args=args if isinstance(args, dict) else {},
                    )
                )
        if not content:
            raise ProviderError(f"Claude returned nothing (stop_reason: {data.get('stop_reason', 'unknown')})")
        use = data.get("usage") or {}
        return AssistantTurn(
            text="".join(text_parts).strip(),
            tool_calls=calls,
            raw=content,
            provider=self.name,
            model=data.get("model") or self.model,
            usage=_usage(
                (use.get("input_tokens") or 0) + (use.get("cache_read_input_tokens") or 0) + (use.get("cache_creation_input_tokens") or 0)
                if use else None,
                use.get("output_tokens"),
                use.get("cache_read_input_tokens") if use else None,
            ),
        )


# ============================================================ Ollama


def _extract_inline_tool_call(text: str, tool_names: set[str]) -> ToolCall | None:
    """Small local models sometimes write the tool call as JSON in the reply
    text instead of using the tool_calls field. Recover it."""
    m = re.search(r"\{.*\}", text, re.DOTALL)
    if not m:
        return None
    try:
        obj = json.loads(m.group(0))
    except json.JSONDecodeError:
        return None
    if not isinstance(obj, dict):
        return None
    name = obj.get("name") or obj.get("function") or obj.get("tool")
    args = obj.get("arguments") or obj.get("parameters") or obj.get("args") or {}
    if isinstance(name, str) and name in tool_names and isinstance(args, dict):
        return ToolCall(id=_new_id(), name=name, args=args)
    return None


# A CPU-only local model can't chew through 70+ tool schemas per request in reasonable
# time, so the local fallback gets the essentials (plus any plugin/integration tools
# the conversation is clearly about would need the cloud brain anyway).
OLLAMA_CORE_TOOLS = {
    "open_app",
    "close_app",
    "open_url",
    "play_youtube",
    "web_search",
    "weather",
    "get_datetime",
    "system_status",
    "media_control",
    "set_volume",
    "set_reminder",
    "set_timer",
    "list_reminders",
    "remember",
    "recall",
    "take_note",
    "run_powershell",
    "find_files",
    "open_path",
    "read_file",
    "screenshot",
    "click_element",
    "click",
    "type_text",
    "press_keys",
    "focus_window",
    "daily_briefing",
    "news_headlines",
}


def _ollama_tool_subset(tools: list[ToolSpec]) -> list[ToolSpec]:
    if len(tools) <= 30:
        return tools
    return [t for t in tools if t.name in OLLAMA_CORE_TOOLS]


class OllamaProvider:
    name = "ollama"
    supports_vision = False  # the text model handles tools; vision goes through describe_image

    def __init__(self) -> None:
        self.model = config.OLLAMA_TEXT_MODEL

    @property
    def configured(self) -> bool:
        return True

    def _messages(self, system: str, messages: list[dict]) -> list[dict]:
        out: list[dict] = [{"role": "system", "content": _plain(system)}]
        for m in messages:
            if m["role"] == "user":
                out.append({"role": "user", "content": m.get("text") or ""})
            elif m["role"] == "assistant":
                msg: dict[str, Any] = {"role": "assistant", "content": m.get("text") or ""}
                if m.get("tool_calls"):
                    msg["tool_calls"] = [
                        {"function": {"name": tc.name, "arguments": tc.args}} for tc in m["tool_calls"]
                    ]
                out.append(msg)
            elif m["role"] == "tool":
                out.append({"role": "tool", "content": m["content"], "tool_name": m["name"]})
        return out

    def complete(self, system: str, messages: list[dict], tools: list[ToolSpec]) -> AssistantTurn:
        payload: dict[str, Any] = {
            "model": self.model,
            "messages": self._messages(system, messages),
            "stream": False,
            "keep_alive": "15m",
            "options": {"temperature": 0.3, "num_ctx": 8192},
        }
        tools = _ollama_tool_subset(tools)
        if tools:
            payload["tools"] = [
                {
                    "type": "function",
                    "function": {"name": t.name, "description": t.description, "parameters": t.parameters},
                }
                for t in tools
            ]
        resp = _post(f"{config.OLLAMA_HOST}/api/chat", payload, timeout=max(config.LLM_TIMEOUT_SECONDS, 180))
        if resp.status_code == 404:
            raise ProviderUnavailable(
                f"Ollama model '{self.model}' not pulled. Run: ollama pull {self.model}", cooldown=300
            )
        if not resp.ok:
            raise ProviderError(f"Ollama error {resp.status_code}: {resp.text[:300]}")
        data = resp.json()
        msg = data.get("message", {})
        calls = [
            ToolCall(id=_new_id(), name=tc["function"]["name"], args=tc["function"].get("arguments") or {})
            for tc in msg.get("tool_calls") or []
        ]
        text = (msg.get("content") or "").strip()
        if not calls and text and tools:
            inline = _extract_inline_tool_call(text, {t.name for t in tools})
            if inline:
                calls, text = [inline], ""
        return AssistantTurn(
            text=text,
            tool_calls=calls,
            raw=msg,
            provider=self.name,
            model=self.model,
            usage=_usage(data.get("prompt_eval_count"), data.get("eval_count")),
        )


# ============================================================ router

_REGISTRY = {
    "gemini": GeminiProvider,
    "anthropic": AnthropicProvider,
    "openai": OpenAIProvider,
    "deepseek": DeepSeekProvider,
    "groq": GroqProvider,
    "openrouter": OpenRouterProvider,
    "mistral": MistralProvider,
    "cerebras": CerebrasProvider,
    "xai": XAIProvider,
    "together": TogetherProvider,
    "ollama": OllamaProvider,
}

# Aliases people are likely to type in LLM_PROVIDERS.
_ALIASES = {"grok": "xai", "claude": "anthropic", "gpt": "openai", "chatgpt": "openai", "google": "gemini", "local": "ollama"}


def _build(names: list[str]) -> list:
    built, seen = [], set()
    for raw in names:
        n = _ALIASES.get(raw.strip().lower(), raw.strip().lower())
        if n in seen:
            continue
        if n not in _REGISTRY:
            logger.warning("Unknown provider '%s' in LLM_PROVIDERS (known: %s)", raw, ", ".join(_REGISTRY))
            continue
        seen.add(n)
        built.append(_REGISTRY[n]())
    return built


def with_saved_keys(names: list[str]) -> list[str]:
    """The failover order, plus every other brain that has a saved key, as a backup.

    A fresh install lists "gemini,ollama". Someone who pastes only a Groq key (and never ticks Groq on) was told to
    start Ollama forever, and someone whose Gemini free quota ran out got "no AI provider is available" while a
    working key sat unused. Now:
      - if no listed online brain has a key, every brain that has one goes first;
      - otherwise the listed ones keep their order and the other keyed brains follow as backups.
    Ollama (always "configured", often not running) stays last either way. Removing a key takes a brain out.
    """
    built = _build(names)
    listed = {p.name for p in built}
    extra = []
    for n, cls in _REGISTRY.items():
        if n in listed or n == "ollama" or n in set(getattr(config, "LLM_OFF", []) or []):
            continue  # a brain switched off in Settings stays off, key or not
        try:
            if cls().configured:
                extra.append(n)
        except Exception:  # noqa: BLE001 - a broken provider must not stop the others
            continue
    online = [p.name for p in built if p.name != "ollama"]
    local = [p.name for p in built if p.name == "ollama"]
    if not any(p.configured and p.name != "ollama" for p in built):
        if extra:
            logger.info("No listed brain has a key; using the saved key(s) for %s first", ", ".join(extra))
        return extra + online + local
    if extra:
        logger.info("Saved key(s) for %s kept as backup brains", ", ".join(extra))
    return online + extra + local


class Brain:
    def __init__(self, order: list[str] | None = None) -> None:
        self._follows_settings = not order
        names = order or with_saved_keys(config.LLM_PROVIDERS)
        self.providers = _build(names)
        if not self.providers:
            self.providers = [OllamaProvider()]
        self._benched_until: dict[str, float] = {}
        self.last_provider = ""

    def reset(self) -> None:
        """Rebuild providers after keys change (the setup wizard), forgetting old failures."""
        names = [p.name for p in self.providers]
        if self._follows_settings:
            names = with_saved_keys(names)
        self.providers = _build(names) or self.providers
        self._benched_until.clear()

    def available(self) -> list:
        now = time.time()
        return [p for p in self.providers if p.configured and self._benched_until.get(p.name, 0) <= now]

    @property
    def current(self):
        avail = self.available()
        return avail[0] if avail else self.providers[0]

    def complete(self, system: str, messages: list[dict], tools: list[ToolSpec]) -> AssistantTurn:
        candidates = self.available() or [p for p in self.providers if p.configured] or self.providers
        pick = MODEL_PICK.get()
        prefer = str((pick or {}).get("provider") or "")
        if prefer and len(candidates) > 1 and any(p.name == prefer for p in candidates):
            # The speed engine wants a different brain for this one step (a strong model for a hard step).
            candidates = [p for p in candidates if p.name == prefer] + [p for p in candidates if p.name != prefer]
        errors: list[str] = []
        blocked = False
        for n, provider in enumerate(candidates):
            if n:
                tracing.note_retry(f"failover to {provider.name}")
            try:
                with tracing.span(provider.name, "model_attempt", provider=provider.name, model=getattr(provider, "model", "")) as sp:
                    turn = provider.complete(system, messages, tools)
                    sp.set(model=turn.model or getattr(provider, "model", ""), tool_calls=len(turn.tool_calls), reply_chars=len(turn.text or ""))
                    sp.usage(provider.name, turn.model or getattr(provider, "model", ""), turn.usage.get("in"), turn.usage.get("out"))
                self.last_provider = provider.name
                return turn
            except ProviderUnavailable as e:
                logger.warning("%s unavailable: %s (benched %.0fs)", provider.name, e, e.cooldown)
                self._benched_until[provider.name] = time.time() + e.cooldown
                errors.append(f"{provider.name}: {e}")
            except ProviderBlocked as e:
                # A safety filter refused this conversation. Not the brain's fault: don't rest it, ask the next one.
                logger.warning("%s refused the content: %s", provider.name, e)
                errors.append(f"{provider.name}: {e}")
                blocked = True
            except ProviderError as e:
                # A hard error from one brain (bad request, odd model) shouldn't end the task while another
                # brain could answer. Rest it briefly and move on; the message still reaches the log.
                logger.warning("%s failed: %s (benched 60s)", provider.name, e)
                if len(candidates) == 1:
                    raise
                self._benched_until[provider.name] = time.time() + 60
                errors.append(f"{provider.name}: {e}")
        if blocked:
            raise ProviderBlocked("Every AI provider refused this content. " + " | ".join(errors))
        raise ProviderError("No AI provider is available right now. " + " | ".join(errors))

    def status(self) -> list[dict]:
        now = time.time()
        return [
            {
                "name": p.name,
                "label": getattr(p, "label", p.name.capitalize()),
                "model": getattr(p, "model", ""),
                "configured": p.configured,
                "benched_for": max(0, int(self._benched_until.get(p.name, 0) - now)),
            }
            for p in self.providers
        ]


# ============================================================ vision helper


def transcribe_image(image_b64: str, request: str = "") -> str:
    """For brains without vision: read every value in a picture the person attached, exactly."""
    prompt = (
        "Transcribe everything visible in this picture exactly as written: every label, name, number, date, "
        "symbol and unit, keeping the layout (tables as rows, forms as 'Label: value' lines). Do not correct, "
        "summarise or guess. Write '?' for anything you cannot read. "
        + (f"The person wants this for: {request}" if request else "")
    )
    return _vision_text(image_b64, "You transcribe pictures exactly.", prompt)


def describe_image(image_b64: str, question: str) -> str:
    """For brains without vision: get a text description of a screenshot from
    whichever vision model is reachable (Gemini, Claude or OpenAI first, then local Ollama)."""
    prompt = (
        "You are the eyes of a desktop assistant. Describe this screenshot precisely and literally: "
        "which app/window is in front, key visible text, buttons, fields, dialogs, and where they are "
        "(approximate x,y in image pixels). Only describe what is actually visible. "
        f"Focus on what's relevant to: {question}"
    )
    return _vision_text(image_b64, "You describe screenshots.", prompt)


def _vision_text(image_b64: str, system: str, prompt: str) -> str:
    for cls in (GeminiProvider, AnthropicProvider, OpenAIProvider):
        provider = cls()
        if not (provider.configured and provider.supports_vision):
            continue
        try:
            turn = provider.complete(
                system, [{"role": "user", "text": prompt, "image_b64": image_b64}], []
            )
            if turn.text:
                return turn.text
        except ProviderError as e:
            logger.info("%s vision fallback failed: %s", provider.name, e)
    try:
        resp = _post(
            f"{config.OLLAMA_HOST}/api/chat",
            {
                "model": config.OLLAMA_VISION_MODEL,
                "messages": [{"role": "user", "content": prompt, "images": [image_b64]}],
                "stream": False,
                "options": {"temperature": 0.1},
            },
            timeout=240,
        )
        if resp.ok:
            return resp.json().get("message", {}).get("content", "").strip() or "(empty description)"
        return f"(vision model error {resp.status_code})"
    except ProviderUnavailable as e:
        return f"(no vision model reachable: {e})"