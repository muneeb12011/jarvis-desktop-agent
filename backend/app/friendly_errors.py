"""Turn raw AI-provider failures into one plain sentence Zuvo can say out loud.

Before: when every brain failed, Zuvo read out something like
"I can't reach my language model right now. No AI provider is available right now. gemini: Can't reach
generativelanguage.googleapis.com | ollama: localhost:11434 timed out" - and the same for a used-up quota,
a wrong key, or a retired model. The person couldn't tell whether to check their Wi-Fi, wait, or fix a key.

Now the agent says what actually happened and what to do about it. The full error still goes to the log.
"""

from __future__ import annotations

import re
import socket
from collections.abc import Callable

_PREFIX = "No AI provider is available right now."

_LABELS = {
    "gemini": "Gemini",
    "claude": "Claude",
    "anthropic": "Claude",
    "openai": "OpenAI",
    "groq": "Groq",
    "openrouter": "OpenRouter",
    "deepseek": "DeepSeek",
    "mistral": "Mistral",
    "together": "Together",
    "cerebras": "Cerebras",
    "ollama": "Ollama",
}

_NETWORK = re.compile(
    r"can't reach|cannot reach|timed out|timeout|getaddrinfo|name or service not known|nodename nor servname"
    r"|connection (?:refused|reset|aborted|error)|max retries|failed to establish|network is unreachable"
    r"|no route to host|temporary failure in name resolution|ssl"
    r"|\b50[0234]\b|overloaded|high demand|unavailable",
    re.I,
)
_CREDIT = re.compile(r"credit balance|insufficient[_ ](?:quota|funds|balance)|billing|payment required|\b402\b", re.I)
_QUOTA = re.compile(r"\b429\b|quota|rate.?limit|too many requests|resource.?exhausted|busy", re.I)
_AUTH = re.compile(r"\b401\b|\b403\b|invalid.{0,12}(?:api.?)?key|unauthori[sz]ed|permission.?denied|authentication", re.I)
_MODEL = re.compile(r"model_not_found|model .{0,80}(?:does not exist|not found|no longer available|decommissioned)", re.I)
_SIZE = re.compile(r"too big for the plan|request too large|tokens per minute", re.I)
_LOCAL = re.compile(r"localhost|127\.0\.0\.1|11434", re.I)


def split_failures(message: str) -> list[tuple[str, str]]:
    """'No AI provider... gemini: X | ollama: Y' -> [('gemini', 'X'), ('ollama', 'Y')]."""
    body = message.replace(_PREFIX, "").strip()
    parts = [p.strip() for p in body.split(" | ") if p.strip()] or [message]
    out: list[tuple[str, str]] = []
    for part in parts:
        m = re.match(r"^([a-z_]+):\s*(.*)$", part, re.S)
        if m and m.group(1) in _LABELS:
            out.append((m.group(1), m.group(2)))
            continue
        # A single provider's own error: "Groq error 404: ...", "Gemini temporarily unavailable (429)"
        first = part.split()[0].lower() if part.split() else ""
        out.append((first if first in _LABELS else "", part))
    return out


def _label(name: str) -> str:
    return _LABELS.get(name, name.capitalize() if name else "my AI service")


def _kind(text: str) -> str:
    if _MODEL.search(text):
        return "model"
    if _CREDIT.search(text):
        return "credit"
    if _SIZE.search(text):
        return "size"
    if _AUTH.search(text):
        return "auth"
    if _QUOTA.search(text):
        return "quota"
    if _NETWORK.search(text):
        return "local" if _LOCAL.search(text) else "network"
    return "other"


def internet_up(timeout: float = 1.5) -> bool:
    """Quick check: can this PC open a connection to the outside world at all?"""
    for host in ("1.1.1.1", "8.8.8.8"):
        try:
            with socket.create_connection((host, 443), timeout=timeout):
                return True
        except OSError:
            continue
    return False


def _names(items: list[str]) -> str:
    items = list(dict.fromkeys(items))
    if len(items) <= 1:
        return items[0] if items else ""
    return ", ".join(items[:-1]) + " and " + items[-1]


def _any_online_key() -> bool:
    """True when any online brain has a key saved (so a lone Ollama failure isn't a fresh install)."""
    try:
        from . import providers

        for name, cls in providers._REGISTRY.items():
            if name != "ollama" and cls().configured:
                return True
        return False
    except Exception:  # noqa: BLE001 - wording only; never break the error path
        return True


def explain(message: str, online: Callable[[], bool] = internet_up) -> str:
    """One or two plain sentences for a ProviderError message."""
    failures = split_failures(message)
    kinds: dict[str, list[str]] = {}
    for name, text in failures:
        kinds.setdefault(_kind(text), []).append(_label(name))

    # Problems the person can fix in Settings come first: they are the ones worth saying. When two brains fail for
    # different reasons (Groq's key is wrong AND Gemini's free quota is used up), say both, so the person knows
    # fixing one key isn't the whole story.
    said: list[str] = []
    if "auth" in kinds:
        said.append(f"{_names(kinds['auth'])} rejected my API key, so make a new key and paste it in Settings, Brain.")
    if "credit" in kinds:
        said.append(f"The {_names(kinds['credit'])} account has no credit left. Top it up, or switch to a free AI in Settings, Brain.")
    if "model" in kinds:
        said.append(f"The model I'm set to use on {_names(kinds['model'])} no longer exists. Pick another one in Settings, Brain.")
    if "size" in kinds:
        said.append(f"{_names(kinds['size'])}'s free plan only allows small requests with this model, and mine are "
                    "bigger. Pick another model for it in Settings, Brain, or add a second AI key (Gemini is free).")
    if said and "quota" in kinds:
        said.append(f"{_names(kinds['quota'])} has used up its free limit for now.")
    if said:
        return " ".join(said[:3])

    net = kinds.get("network", [])
    remote = [k for k in kinds if k not in ("local",)]
    if net and set(remote) <= {"network"}:
        if not online():
            return ("I can't reach the internet right now, so my AI brain is out of reach. "
                    "Check your connection and ask me again.")
        return f"{_names(net)} isn't answering right now. Give it a moment and ask me again."
    if "quota" in kinds:
        who = _names(kinds["quota"])
        return (f"I've hit the usage limit on {who} for now. Try again in a minute, "
                "or add another AI key in Settings, Brain so I can switch over.")
    if kinds.keys() == {"local"}:
        if not _any_online_key():
            # A fresh install: no online key yet and no Ollama. Ask for the key, which is the easy fix.
            return ("I don't have an AI key yet. Open Settings, Brain and paste a free key (Groq or Gemini, "
                    "each takes a minute to get), then ask me again.")
        return "My local AI (Ollama) isn't running. Start Ollama, or add an online AI key in Settings, Brain."

    detail = failures[0][1] if failures else message
    detail = re.sub(r"\s+", " ", re.sub(r"\{.*", "", detail, flags=re.S)).strip()[:140]
    return "I can't reach my language model right now." + (f" ({detail})" if detail else "")
