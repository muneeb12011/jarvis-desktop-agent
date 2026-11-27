"""
Which models each brain can use, labelled free or paid.

Two jobs:
  * Settings > Brain shows a model picker per provider, grouped Free / Paid. With a key (or for services
    whose list is public) the list comes live from the provider, so it never goes stale. Without one it
    falls back to SUGGESTED below.
  * Self-healing: providers retire models (Groq dropped the Llama 3.x ids that used to be the default,
    which is why Groq "didn't work"). When a saved model answers "not found", providers.py asks this module
    for the best model the key can still use and switches to it.

A model row: {"id", "label", "tier": "free" | "paid", "note"}. Lists are sorted best-first for running Zuvo
(tool calling, speed), so `best()` is simply the first usable row.
"""

from __future__ import annotations

import logging
import re

import requests

from . import config

logger = logging.getLogger(__name__)

_ANTHROPIC_API = "https://api.anthropic.com/v1"
_ANTHROPIC_VERSION = "2023-06-01"
_GEMINI_API = "https://generativelanguage.googleapis.com/v1beta"

FREE, PAID = "free", "paid"


def _row(mid: str, tier: str, label: str = "", note: str = "") -> dict:
    return {"id": mid, "label": label or mid, "tier": tier, "note": note}


# Shown before a key is pasted. Live lists replace these as soon as the key works.
SUGGESTED: dict[str, list[dict]] = {
    "gemini": [
        _row("gemini-2.5-flash", FREE, "Gemini 2.5 Flash", "free tier, fast"),
        _row("gemini-2.5-flash-lite", FREE, "Gemini 2.5 Flash-Lite", "free tier, fastest"),
        _row("gemini-2.5-pro", PAID, "Gemini 2.5 Pro", "smartest, needs billing"),
    ],
    "groq": [
        _row("openai/gpt-oss-120b", FREE, "GPT-OSS 120B", "free tier, best with tools"),
        _row("moonshotai/kimi-k2-instruct", FREE, "Kimi K2", "free tier, strong with tools"),
        _row("qwen/qwen3-32b", FREE, "Qwen3 32B", "free tier"),
        _row("openai/gpt-oss-20b", FREE, "GPT-OSS 20B", "free tier, fastest"),
        _row("meta-llama/llama-4-scout-17b-16e-instruct", FREE, "Llama 4 Scout", "free tier"),
    ],
    "openrouter": [
        _row("openai/gpt-oss-120b:free", FREE, "GPT-OSS 120B (free)", "free, rate-limited"),
        _row("deepseek/deepseek-chat-v3-0324:free", FREE, "DeepSeek V3 (free)", "free, rate-limited"),
        _row("openai/gpt-4o-mini", PAID, "GPT-4o mini", "cheap"),
        _row("anthropic/claude-sonnet-4.5", PAID, "Claude Sonnet", "strong"),
    ],
    "cerebras": [
        _row("gpt-oss-120b", FREE, "GPT-OSS 120B", "free tier, best with tools"),
        _row("qwen-3-235b-a22b-instruct-2507", FREE, "Qwen3 235B", "free tier"),
        _row("llama-3.3-70b", FREE, "Llama 3.3 70B", "free tier"),
    ],
    "mistral": [
        _row("mistral-medium-latest", FREE, "Mistral Medium", "free tier, good with tools"),
        _row("mistral-small-latest", FREE, "Mistral Small", "free tier, fast"),
        _row("mistral-large-latest", FREE, "Mistral Large", "free tier, smartest"),
    ],
    "xai": [
        _row("grok-4-fast", PAID, "Grok 4 Fast", "cheap, fast"),
        _row("grok-4", PAID, "Grok 4", "smartest"),
        _row("grok-3-mini", PAID, "Grok 3 mini", "cheapest"),
    ],
    "together": [
        _row("meta-llama/Llama-3.3-70B-Instruct-Turbo-Free", FREE, "Llama 3.3 70B (free)", "free, rate-limited"),
        _row("meta-llama/Llama-3.3-70B-Instruct-Turbo", PAID, "Llama 3.3 70B Turbo", "cheap"),
        _row("Qwen/Qwen2.5-72B-Instruct-Turbo", PAID, "Qwen 2.5 72B", ""),
    ],
    "deepseek": [
        _row("deepseek-chat", PAID, "DeepSeek Chat", "cheap, drives tools"),
    ],
    "anthropic": [
        _row("claude-sonnet-5-5", PAID, "Claude Sonnet 5.5", "best balance for Zuvo"),
        _row("claude-haiku-5-5", PAID, "Claude Haiku 5.5", "fastest, cheapest"),
        _row("claude-opus-5-5", PAID, "Claude Opus 5.5", "smartest, slowest"),
    ],
    "openai": [
        _row("gpt-5-mini", PAID, "GPT-5 mini", "cheap, good with tools"),
        _row("gpt-4.1-mini", PAID, "GPT-4.1 mini", "cheap"),
        _row("gpt-4o-mini", PAID, "GPT-4o mini", "cheapest"),
        _row("gpt-5", PAID, "GPT-5", "smartest"),
    ],
    "ollama": [
        _row("qwen2.5:7b", FREE, "Qwen 2.5 7B", "on this PC"),
        _row("qwen3:8b", FREE, "Qwen3 8B", "on this PC"),
        _row("llama3.1:8b", FREE, "Llama 3.1 8B", "on this PC"),
    ],
}

# ---------------------------------------------------------------- ranking

# Earlier pattern = better for driving Zuvo's tools. Unmatched models keep the provider's order after these.
_PREFER = {
    "groq": ["gpt-oss-120b", "kimi-k2", "llama-4-maverick", "qwen3", "llama-3.3-70b", "deepseek", "llama-4-scout", "gpt-oss-20b"],
    "anthropic": ["sonnet", "opus", "haiku"],
    "openai": ["gpt-5-mini", "gpt-5", "gpt-4.1-mini", "gpt-4.1", "gpt-4o-mini", "gpt-4o", "o4-mini", "o3"],
    "deepseek": ["deepseek-chat", "deepseek-v", "deepseek-reasoner"],
    "openrouter": ["gpt-oss-120b", "deepseek-chat", "deepseek-v3", "qwen3", "kimi-k2", "llama-4", "gemini", "gpt-4o-mini", "claude"],
    "gemini": ["flash"],
    "cerebras": ["gpt-oss-120b", "qwen-3-235b", "llama-4-maverick", "llama-3.3-70b", "qwen-3", "llama"],
    "mistral": ["mistral-medium", "mistral-large", "mistral-small", "magistral-medium", "codestral", "ministral"],
    "xai": ["grok-4-fast", "grok-4", "grok-3-mini", "grok-3", "grok-code"],
    "together": ["llama-3.3-70b-instruct-turbo-free", "deepseek-v3", "qwen3", "llama-4", "llama-3.3-70b", "qwen2.5-72b"],
}

# Models that can't chat with tools (speech, safety filters, embeddings...).
_SKIP = {
    "groq": r"whisper|tts|guard|playai|orpheus|embed|distil|compound|allam|safeguard",
    "openai": r"audio|realtime|tts|transcribe|whisper|image|dall-e|search|embedding|moderation|instruct|babbage|davinci|codex|computer-use|sora",
    "gemini": r"image|tts|live|audio|embedding|aqa|learnlm|robotics|computer-use|gemma|veo|imagen",
    "openrouter": r"",
    "deepseek": r"",
    "anthropic": r"",
    "cerebras": r"",
    "mistral": r"embed|moderation|ocr|voxtral|pixtral-12b-2409|mistral-saba",
    "xai": r"image|vision-beta|imagine",
    "together": r"embed|rerank|whisper|flux|stable-diffusion|sdxl|tts|sonic|guard|moderation|bge|m2-bert|vision-free",
}


def _rank(pid: str, rows: list[dict]) -> list[dict]:
    prefs = _PREFER.get(pid, [])

    def score(item: tuple[int, dict]) -> tuple:
        n, r = item
        mid = r["id"].lower()
        hit = next((i for i, p in enumerate(prefs) if p in mid), len(prefs))
        # Free first only where both kinds exist in one list (OpenRouter, Gemini).
        return (0 if r["tier"] == FREE else 1, hit, n) if pid in ("openrouter", "gemini", "together") else (hit, n)

    return [r for _, r in sorted(enumerate(rows), key=score)]


# ---------------------------------------------------------------- parsing provider answers


def parse(pid: str, body, base: str = "") -> list[dict]:
    """A provider's /models answer -> model rows, best first. Unknown shapes give []."""
    try:
        if pid == "ollama":
            names = [m.get("name", "") for m in body.get("models", []) if m.get("name")]
            return [_row(n, FREE, n, "on this PC") for n in names]
        if pid == "gemini":
            rows = []
            for m in body.get("models", []):
                mid = str(m.get("name", "")).removeprefix("models/")
                if not mid or "generateContent" not in (m.get("supportedGenerationMethods") or []):
                    continue
                if re.search(_SKIP["gemini"], mid):
                    continue
                tier = PAID if "pro" in mid else FREE
                note = "needs billing" if tier == PAID else "free tier"
                rows.append(_row(mid, tier, m.get("displayName") or mid, note))
            # Newest first: higher version numbers sort earlier.
            rows.sort(key=lambda r: [-int(x) for x in re.findall(r"\d+", r["id"])[:2]] or [0])
            return _rank(pid, rows)
        data = body if isinstance(body, list) else body.get("data", []) if isinstance(body, dict) else []
        skip = _SKIP.get(pid, "")
        rows = []
        for m in data:
            mid = str(m.get("id", ""))
            if not mid or m.get("active") is False or (skip and re.search(skip, mid.lower())):
                continue
            caps = m.get("capabilities")
            if isinstance(caps, dict) and caps.get("function_calling") is False:
                continue  # Mistral says which models can call tools
            if pid == "openrouter":
                params = m.get("supported_parameters")
                if isinstance(params, list) and "tools" not in params:
                    continue  # can't call tools, so it can't drive Zuvo
                price = m.get("pricing") or {}
                free = mid.endswith(":free") or (_num(price.get("prompt")) == 0 and _num(price.get("completion")) == 0)
                rows.append(_row(mid, FREE if free else PAID, m.get("name") or mid, "free, rate-limited" if free else ""))
            elif pid == "anthropic":
                rows.append(_row(mid, PAID, m.get("display_name") or mid))
            elif pid in ("groq", "cerebras", "mistral"):
                rows.append(_row(mid, FREE, mid, "free tier, rate-limited"))
            elif pid == "together":
                # Together lists every model type; keep chat ones. Ids ending in -Free cost nothing.
                if m.get("type") not in (None, "chat", "language"):
                    continue
                free = mid.lower().endswith("-free")
                rows.append(_row(mid, FREE if free else PAID, m.get("display_name") or mid, "free, rate-limited" if free else ""))
            elif pid == "openai":
                local = "localhost" in base or "127.0.0.1" in base
                if not local and not re.match(r"(gpt-|o\d|chatgpt-)", mid):
                    continue
                rows.append(_row(mid, FREE if local else PAID, mid, "on this PC" if local else ""))
            else:
                rows.append(_row(mid, PAID, mid))
        ranked = _rank(pid, rows)
        if pid == "openrouter":  # hundreds of them; keep the picker usable
            free = [r for r in ranked if r["tier"] == FREE][:60]
            paid = [r for r in ranked if r["tier"] == PAID][:60]
            ranked = free + paid
        return ranked
    except (AttributeError, TypeError, ValueError):
        return []


def _num(v) -> float | None:
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def best(pid: str, rows: list[dict], prefer_free: bool = False) -> str:
    if prefer_free:
        free = [r for r in rows if r["tier"] == FREE]
        if free:
            return free[0]["id"]
    return rows[0]["id"] if rows else ""


def has(rows: list[dict], model: str) -> bool:
    if not rows or not model:
        return False
    ids = {r["id"] for r in rows}
    return model in ids or f"{model}:latest" in ids or f"models/{model}" in ids


# ---------------------------------------------------------------- fetching (used for self-healing)


def list_request(pid: str, key: str, base: str = "") -> tuple[str, dict]:
    """(url, headers) for the provider's model list. That list also proves the key is good."""
    if pid == "anthropic":
        return f"{_ANTHROPIC_API}/models?limit=100", {"x-api-key": key, "anthropic-version": _ANTHROPIC_VERSION}
    if pid == "gemini":
        return f"{_GEMINI_API}/models?pageSize=200", {"x-goog-api-key": key}
    if pid == "ollama":
        return f"{(base or config.OLLAMA_HOST).rstrip('/')}/api/tags", {}
    return f"{base.rstrip('/')}/models", ({"Authorization": f"Bearer {key}"} if key else {})


def fetch(pid: str, key: str, base: str = "") -> list[dict]:
    """Live model list for a key, best first. [] when the service can't be asked."""
    url, headers = list_request(pid, key, base)
    try:
        resp = requests.get(url, headers=headers, timeout=12)
    except requests.RequestException:
        return []
    if resp.status_code != 200:
        return []
    try:
        return parse(pid, resp.json(), base)
    except ValueError:
        return []
