"""
Where the time goes in a request.

Each request the agent handles leaves a trace: for every model call how long it took and how big the prompt was,
for every batch of tool calls how long it took, and how long the self-check pass took. The last runs are kept in
memory, logged, exposed at GET /perf, and summarised in plain words for about_me, so "why was that slow?" has an
answer from measurements instead of a guess.
"""

from __future__ import annotations

import threading
import time
from collections import deque
from dataclasses import dataclass, field


@dataclass
class Step:
    n: int
    model_s: float = 0.0
    tools_s: float = 0.0
    tools: list[str] = field(default_factory=list)
    prompt_chars: int = 0
    messages: int = 0
    model: str = ""


@dataclass
class RunTrace:
    run_id: int
    goal: str
    started: float = field(default_factory=time.perf_counter)
    steps: list[Step] = field(default_factory=list)
    check_s: float = 0.0
    total_s: float = 0.0
    status: str = "running"

    def step(self, n: int) -> Step:
        s = Step(n)
        self.steps.append(s)
        return s

    @property
    def model_s(self) -> float:
        return sum(s.model_s for s in self.steps)

    @property
    def tools_s(self) -> float:
        return sum(s.tools_s for s in self.steps)

    def finish(self, status: str) -> None:
        self.status = status
        self.total_s = time.perf_counter() - self.started

    def summary(self) -> str:
        """One sentence a person can read."""
        calls = [s for s in self.steps if s.model_s > 0]
        parts = []
        if calls:
            slowest = max(calls, key=lambda s: s.model_s)
            parts.append(
                f"thinking {self.model_s:.1f}s over {len(calls)} model call{'s' if len(calls) != 1 else ''} "
                f"(slowest {slowest.model_s:.1f}s)"
            )
        if self.tools_s > 0.05:
            worst = max((s for s in self.steps if s.tools), key=lambda s: s.tools_s, default=None)
            names = ", ".join(worst.tools[:3]) if worst else ""
            parts.append(f"tools {self.tools_s:.1f}s" + (f" (slowest step: {names})" if names else ""))
        if self.check_s > 0.05:
            parts.append(f"self-check {self.check_s:.1f}s")
        other = self.total_s - self.model_s - self.tools_s - self.check_s
        if other > 0.5:
            parts.append(f"other {other:.1f}s")
        goal = self.goal if len(self.goal) <= 60 else self.goal[:57] + "..."
        return f"“{goal}” took {self.total_s:.1f}s ({self.status}): " + "; ".join(parts or ["no model calls"])

    def as_dict(self) -> dict:
        return {
            "run_id": self.run_id,
            "goal": self.goal[:200],
            "status": self.status,
            "total_s": round(self.total_s, 2),
            "model_s": round(self.model_s, 2),
            "tools_s": round(self.tools_s, 2),
            "check_s": round(self.check_s, 2),
            "steps": [
                {
                    "n": s.n,
                    "model_s": round(s.model_s, 2),
                    "tools_s": round(s.tools_s, 2),
                    "tools": s.tools,
                    "prompt_chars": s.prompt_chars,
                    "messages": s.messages,
                    "model": s.model,
                }
                for s in self.steps
            ],
        }


_lock = threading.Lock()
_recent: deque[RunTrace] = deque(maxlen=20)


def record(trace: RunTrace) -> None:
    with _lock:
        _recent.append(trace)


def recent() -> list[dict]:
    with _lock:
        return [t.as_dict() for t in _recent]


def last_summary() -> str:
    with _lock:
        return _recent[-1].summary() if _recent else ""


def reset() -> None:
    with _lock:
        _recent.clear()
