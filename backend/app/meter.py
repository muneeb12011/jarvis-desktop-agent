"""
Speed and token engine, part 2: the live meter (SPEED-ENGINE.md).

Every model call of a request adds its tokens (in, out, read from the prompt cache), its tier and its seconds;
work that needed no model at all (replayed skills, entry templates, quick commands, native Excel/Word/PDF tools)
and screenshots that were replaced by text are counted too. The HUD shows the running total next to the model
name ("1.8k tok · 4.2s · $0.0003") and today's total in Settings > Speed.

Costs are estimates from tracing.PRICES (an unknown model shows no cost, never a guess). Cached input is priced at a
quarter of the normal input price, which is about what the providers charge for a cache hit.
"""

from __future__ import annotations

import datetime as dt
import json
import logging
import threading
import time
from dataclasses import dataclass, field

from . import config, tracing

logger = logging.getLogger(__name__)

# What one screenshot costs a vision model, roughly, in input tokens (a 1280px JPEG on Gemini/Claude).
IMAGE_TOKENS = 1100
_lock = threading.Lock()


def _path():
    return config.DATA_DIR / "meter.json"


@dataclass
class RunMeter:
    goal: str = ""
    started: float = field(default_factory=time.time)
    tokens_in: int = 0
    tokens_out: int = 0
    cached: int = 0
    cost: float | None = 0.0
    calls: dict = field(default_factory=lambda: {"fast": 0, "strong": 0, "default": 0, "plan": 0})
    model_seconds: float = 0.0
    images_skipped: int = 0
    no_llm_steps: int = 0
    escalations: int = 0
    parallel_batches: int = 0
    last_model: str = ""
    last_tier: str = ""

    def add(self, turn, tier: str, seconds: float) -> None:
        use = getattr(turn, "usage", None) or {}
        tin, tout, cached = int(use.get("in") or 0), int(use.get("out") or 0), int(use.get("cached") or 0)
        self.tokens_in += tin
        self.tokens_out += tout
        self.cached += min(cached, tin) if tin else cached
        key = tier if tier in self.calls else "default"
        self.calls[key] += 1
        self.model_seconds += max(0.0, seconds)
        self.last_model = getattr(turn, "model", "") or getattr(turn, "provider", "")
        self.last_tier = key
        price = tracing.price_for(getattr(turn, "provider", ""), self.last_model)
        if price is None or self.cost is None:
            if tin or tout:
                self.cost = None if price is None else self.cost
        else:
            fresh = max(0, tin - cached)
            self.cost = round(self.cost + (fresh * price[0] + cached * price[0] * 0.25 + tout * price[1]) / 1_000_000, 6)

    def note(self, what: str, n: int = 1) -> None:
        if what == "image_skipped":
            self.images_skipped += n
        elif what == "no_llm":
            self.no_llm_steps += n
        elif what == "escalation":
            self.escalations += n
        elif what == "parallel":
            self.parallel_batches += n

    @property
    def seconds(self) -> float:
        return round(time.time() - self.started, 1)

    @property
    def model_calls(self) -> int:
        return sum(self.calls.values())

    def event(self, state: str = "running") -> dict:
        return {
            "type": "meter",
            "state": state,
            "tokens_in": self.tokens_in,
            "tokens_out": self.tokens_out,
            "cached": self.cached,
            "cost": self.cost,
            "seconds": self.seconds,
            "model_seconds": round(self.model_seconds, 1),
            "calls": dict(self.calls),
            "model": self.last_model,
            "tier": self.last_tier,
            "images_skipped": self.images_skipped,
            "saved_tokens": self.images_skipped * IMAGE_TOKENS,
            "no_llm_steps": self.no_llm_steps,
            "escalations": self.escalations,
            "parallel": self.parallel_batches,
        }


# ------------------------------------------------------------------ today's totals


def _load() -> dict:
    try:
        return json.loads(_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def record(run: RunMeter) -> dict:
    """Add a finished request to today's totals (kept 30 days). Returns today's totals."""
    day = dt.date.today().isoformat()
    with _lock:
        data = _load()
        t = data.get(day) or {}
        t["requests"] = int(t.get("requests", 0)) + 1
        t["tokens"] = int(t.get("tokens", 0)) + run.tokens_in + run.tokens_out
        t["cached"] = int(t.get("cached", 0)) + run.cached
        t["calls"] = int(t.get("calls", 0)) + run.model_calls
        t["fast_calls"] = int(t.get("fast_calls", 0)) + run.calls.get("fast", 0) + run.calls.get("plan", 0)
        t["strong_calls"] = int(t.get("strong_calls", 0)) + run.calls.get("strong", 0) + run.calls.get("default", 0)
        t["no_llm"] = int(t.get("no_llm", 0)) + run.no_llm_steps + (1 if run.model_calls == 0 else 0)
        t["saved_tokens"] = int(t.get("saved_tokens", 0)) + run.images_skipped * IMAGE_TOKENS
        if run.cost is not None:
            t["cost"] = round(float(t.get("cost", 0.0)) + run.cost, 6)
        t["seconds"] = round(float(t.get("seconds", 0.0)) + run.seconds, 1)
        data[day] = t
        for old in sorted(data)[:-30]:
            data.pop(old, None)
        try:
            _path().write_text(json.dumps(data), encoding="utf-8")
        except OSError:
            logger.debug("couldn't save meter totals", exc_info=True)
        return dict(t)


def today() -> dict:
    return dict(_load().get(dt.date.today().isoformat()) or {})


def summary() -> dict:
    """For the HUD: today's totals plus the last 7 days."""
    data = _load()
    days = sorted(data)[-7:]
    return {"today": today(), "week": [{"day": d, **data[d]} for d in days]}
