"""
AI team mode: different AI providers working together on one big task.

When two or more AI providers are set up (say Claude, Gemini and Groq), a team (team.py) doesn't run every
helper on the same model any more:

    planner  (strongest model)        splits the task into parts
    workers  (spread across providers) do the parts at the same time, each starting on a different provider
    merger   (strongest model)        combines the parts into one answer
    verifier (a DIFFERENT provider)   checks the combined answer against what the parts actually found and
                                      fixes anything unsupported or missing

Every role keeps the normal failover: if a worker's provider is rate-limited or out of credit, that worker
moves to the next provider on its list, so one provider going down never stops the team. With one provider
set up, everything runs on it exactly as before.

JARVIS_AI_TEAM=off turns the mix off (every role uses your normal provider order). JARVIS_AI_TEAM_VERIFY=0
skips the check. The strength order below is only for choosing the planner and the verifier; you can override it
with JARVIS_AI_TEAM_ORDER=anthropic,openai,gemini.
"""

from __future__ import annotations

import json
import logging
import re

from . import config

logger = logging.getLogger(__name__)

# Best planner/verifier first. Local Ollama is only ever a last resort.
STRENGTH = [
    "anthropic",
    "openai",
    "gemini",
    "xai",
    "deepseek",
    "mistral",
    "openrouter",
    "groq",
    "together",
    "cerebras",
    "ollama",
]

MODE = (config._get("JARVIS_AI_TEAM", "auto") or "auto").lower()  # type: ignore[attr-defined]
VERIFY = config._get_bool("JARVIS_AI_TEAM_VERIFY", True)  # type: ignore[attr-defined]
_ORDER = [p.strip().lower() for p in config._get("JARVIS_AI_TEAM_ORDER", "").split(",") if p.strip()]  # type: ignore[attr-defined]

VERIFY_PROMPT = """You are the checker on an AI team. Other AI agents did parts of the user's task and a lead
agent combined their results into one answer. Check that answer against what the parts actually reported.

Reply with ONLY this JSON:
{"verdict": "ok" | "fix", "issues": ["short plain sentence", ...], "answer": "the corrected full answer, only when verdict is fix"}

- "fix" only for real problems: a claim no part reported (made up), a number or name that differs from the
  parts, an important finding left out, or a failed part described as done.
- Style, tone and length are NOT problems. If it's fine, verdict "ok" with an empty issues list.
- A corrected answer keeps everything that was right and changes only what was wrong.
"""


def _strength() -> list[str]:
    return _ORDER + [p for p in STRENGTH if p not in _ORDER]


def configured(brain) -> list[str]:
    """Names of the providers in this brain that have a key (best first by strength)."""
    names = [p.name for p in getattr(brain, "providers", []) if getattr(p, "configured", False)]
    rank = {n: i for i, n in enumerate(_strength())}
    return sorted(dict.fromkeys(names), key=lambda n: rank.get(n, 99))


def active(brain) -> bool:
    """True when the team should mix providers: 2+ cloud providers configured and the mode isn't off."""
    if MODE in ("off", "0", "no", "false"):
        return False
    return len([n for n in configured(brain) if n != "ollama"]) >= 2


def _ordered(first: str, names: list[str]) -> list[str]:
    return [first] + [n for n in names if n != first]


class Crew:
    """The brains one team uses. Built per team so a key change takes effect on the next team."""

    def __init__(self, brain) -> None:
        self.base = brain
        self.names = configured(brain)
        self.mixed = active(brain)
        self._brains: dict[tuple, object] = {}

    def _brain(self, order: list[str]):
        if not self.mixed:
            return self.base
        key = tuple(order)
        if key not in self._brains:
            from .providers import Brain

            self._brains[key] = Brain(order=list(order))
        return self._brains[key]

    @property
    def lead(self) -> str:
        return self.names[0] if self.names else ""

    def planner(self):
        return self._brain(self.names) if self.mixed else self.base

    def worker(self, index: int, screen: bool = False):
        """Worker n starts on the n-th provider and falls back to the rest. A screen part needs eyes, so it
        starts on the strongest provider (best at reading screenshots)."""
        if not self.mixed:
            return self.base
        cloud = [n for n in self.names if n != "ollama"] or self.names
        first = cloud[0] if screen else cloud[index % len(cloud)]
        return self._brain(_ordered(first, self.names))

    def worker_name(self, index: int, screen: bool = False) -> str:
        if not self.mixed:
            return ""
        cloud = [n for n in self.names if n != "ollama"] or self.names
        return cloud[0] if screen else cloud[index % len(cloud)]

    def verifier(self):
        """A different provider from the lead, so the check isn't the same model grading itself."""
        if not self.mixed or not VERIFY:
            return None
        cloud = [n for n in self.names if n != "ollama"]
        other = next((n for n in cloud if n != self.lead), None)
        return self._brain(_ordered(other, self.names)) if other else None

    def verifier_name(self) -> str:
        cloud = [n for n in self.names if n != "ollama"]
        return next((n for n in cloud if n != self.lead), "") if self.mixed and VERIFY else ""


def parse_verdict(text: str) -> dict:
    """{"verdict": "ok"|"fix", "issues": [...], "answer": str}. Anything unreadable counts as ok (keep the answer)."""
    m = re.search(r"\{[\s\S]*\}", text or "")
    if not m:
        return {"verdict": "ok", "issues": [], "answer": ""}
    try:
        data = json.loads(m.group(0))
    except ValueError:
        return {"verdict": "ok", "issues": [], "answer": ""}
    verdict = "fix" if str(data.get("verdict", "")).lower() == "fix" else "ok"
    issues = [str(i)[:200] for i in (data.get("issues") or []) if str(i).strip()][:6]
    answer = str(data.get("answer") or "").strip()
    if verdict == "fix" and len(answer) < 20:
        verdict = "ok"  # a "fix" without a usable answer: keep what we had, but still report the issues
    return {"verdict": verdict, "issues": issues, "answer": answer[:20000]}


def prompt_block() -> str:
    """One line for the system prompt so the model knows teams are now cross-provider."""
    try:
        from . import team

        mgr = team.MANAGER
        brain = mgr.brain if mgr else None
    except Exception:
        brain = None
    if brain is None or not active(brain):
        return ""
    names = ", ".join(configured(brain))
    return (
        f"\nAI TEAM MODE is on ({names}). For a big task with 2+ separate parts, start_team: a planner splits it, "
        "workers on different AI providers do the parts at the same time, and a different provider checks the "
        "result.\n"
    )
