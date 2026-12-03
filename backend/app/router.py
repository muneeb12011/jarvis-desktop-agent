"""
Speed and token engine, part 1: which model answers each step (SPEED-ENGINE.md).

Most steps of a desktop task are routine ("click Save", "open the file", "type this value"): a cheap, fast model
does them as well as an expensive one. A few steps are hard: writing something a person will read, recovering
after a failure, reading exact values from a picture, code. Those go to the strong model.

    fast tier   - the provider's cheaper sibling (Gemini flash-lite, Claude Haiku, GPT-4.1 mini...), or the model
                  set in Settings > Speed > "Fast model".
    strong tier - the model you picked in Settings > Brain, or Settings > Speed > "Strong model", which can be a
                  different provider (for example Gemini for routine steps, Claude for the hard ones).

The decision is made in code before each call (StepPolicy.tier) and checked after a fast answer
(StepPolicy.escalate): if the cheap model is about to write a long message, a document or code, its answer is
thrown away and the strong model writes it instead. Nothing here changes the configured models.

The planner: for big multi-part requests the fast model writes a short plan while the first step already runs, so
it costs no waiting. The plan marks steps that can run together and steps that need the strong model.

Off switch: Settings > Speed (setting speed_router) or JARVIS_ROUTER=off: every step uses the configured model.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field

from . import config, tracing
from .providers import MODEL_PICK, AssistantTurn

logger = logging.getLogger(__name__)

# The cheaper sibling per provider. A provider without an entry (or already on it) gets no fast tier.
FAST_DEFAULTS: dict[str, str] = {
    "gemini": "gemini-2.5-flash-lite",
    "anthropic": "claude-haiku-4-5",
    "openai": "gpt-4.1-mini",
    "groq": "openai/gpt-oss-20b",
    "mistral": "mistral-small-latest",
    "openrouter": "openai/gpt-4.1-mini",
}
# Models that are already the cheap tier: nothing cheaper to route to.
_ALREADY_FAST = re.compile(r"(flash-lite|haiku|[-_]mini\b|[-_]nano\b|small|\b8b\b|20b|[-_]lite\b)", re.I)

# Requests where every step needs careful reasoning: code work stays on the strong model all the way.
_CODE_GOAL = re.compile(
    r"\b(code|codebase|repo|refactor|bug|stack ?trace|function|class|module|unit tests?|compile|debug|script)\b", re.I)
# Requests where the result is writing a person will read: the writing step goes to the strong model.
_WRITING_GOAL = re.compile(
    r"\b(write|draft|compose|reply|respond|email|e-mail|letter|proposal|quotation|quote|summary|summari[sz]e|report|"
    r"memo|essay|post|caption|message|cover letter|explain|analy[sz]e|analysis|compare|strategy|plan for|insights?)\b",
    re.I)
# Tool arguments that carry composed text, and how long they must be to count as "writing".
_COMPOSE_ARGS = ("body", "text", "content", "message", "comment", "comments", "paragraphs", "summary", "notes",
                 "intro", "description", "script", "new_text", "sections", "letter")
_COMPOSE_MIN = 280
_LONG_REPLY = 700

_BIG_VERBS = re.compile(
    r"\b(open|read|find|search|enter|type|fill|add|make|create|build|write|draft|send|email|export|save|copy|move|"
    r"update|check|compare|download|upload|post|reply|print|convert|merge|attach|report|summari[sz]e|then|after that)\b",
    re.I)


def enabled() -> bool:
    return str(getattr(config, "SPEED_ROUTER", "on") or "on").lower() not in ("off", "0", "false", "no")


def _split(value: str) -> tuple[str, str]:
    """'provider:model' -> (provider, model); a bare model -> ('', model). OpenRouter ids keep their slash."""
    value = (value or "").strip()
    if ":" in value:
        prov, model = value.split(":", 1)
        if prov.lower() in _PROVIDER_NAMES:
            return prov.lower(), model.strip()
    return "", value


_PROVIDER_NAMES = {"gemini", "anthropic", "claude", "openai", "groq", "mistral", "openrouter", "deepseek", "cerebras",
                   "xai", "together", "ollama"}


def fast_model_for(provider: str, configured: str) -> str:
    """The model the fast tier uses on this provider, or '' when there is nothing cheaper."""
    prov, model = _split(getattr(config, "FAST_MODEL", "") or "")
    if model and (not prov or prov == provider):
        return "" if model == configured else model
    if prov and prov != provider:
        return ""  # the fast model lives on another provider; this one has no fast tier of its own
    if _ALREADY_FAST.search(configured or ""):
        return ""
    want = FAST_DEFAULTS.get(provider, "")
    return "" if want == configured else want


def _provider_model(brain, name: str) -> str:
    for p in getattr(brain, "providers", []) or []:
        if getattr(p, "name", "") == name:
            return str(getattr(p, "model", "") or "")
    return ""


def pick(brain, tier: str) -> dict | None:
    """The MODEL_PICK value for one call on this tier, or None for 'use the configured model'."""
    if not enabled():
        return None
    providers = [p for p in (getattr(brain, "providers", None) or []) if getattr(p, "configured", True)]
    if not providers:
        return None
    if tier == "strong":
        prov, model = _split(getattr(config, "STRONG_MODEL", "") or "")
        if prov == "claude":
            prov = "anthropic"
        if not (prov or model):
            return None  # the configured brain is the strong tier
        target = prov or getattr(providers[0], "name", "")
        out: dict = {"tier": "strong", "provider": prov, "models": {}}
        if model:
            out["models"][target] = model
        return out
    prov, _model = _split(getattr(config, "FAST_MODEL", "") or "")
    if prov == "claude":
        prov = "anthropic"
    models: dict[str, str] = {}
    for p in providers:
        name = getattr(p, "name", "")
        fm = fast_model_for(name, str(getattr(p, "model", "") or ""))
        if fm:
            models[name] = fm
    if not models and not prov:
        return None
    return {"tier": "fast", "provider": prov, "models": models}


def complete(brain, choice: dict | None, system: str, messages: list[dict], specs: list) -> AssistantTurn:
    """brain.complete with this call's model pick (runs on a worker thread; the pick lives only for the call)."""
    token = MODEL_PICK.set(choice)
    try:
        cur = tracing.current()
        if cur is not None and choice:
            try:
                cur.set(tier=choice.get("tier", "default"))  # the model span the agent opened carries the tier
            except Exception:  # noqa: BLE001
                pass
        return brain.complete(system, messages, specs)
    finally:
        MODEL_PICK.reset(token)


# ------------------------------------------------------------------ per-request policy


def goal_kind(goal: str) -> str:
    """'code' (strong all the way), 'writing' (writing steps go strong) or 'routine'."""
    g = goal or ""
    if _CODE_GOAL.search(g):
        return "code"
    if _WRITING_GOAL.search(g):
        return "writing"
    return "routine"


def is_big(goal: str) -> bool:
    """A request with several parts, worth a plan: many words and several action verbs."""
    words = len((goal or "").split())
    verbs = len(_BIG_VERBS.findall(goal or ""))
    return (words >= 18 and verbs >= 3) or (words >= 35 and verbs >= 2)


@dataclass
class StepPolicy:
    goal: str
    pictures: bool = False
    kind: str = ""
    fast_misses: int = 0  # fast steps in a row whose tools all failed
    escalations: int = 0
    log: list[tuple[int, str, str]] = field(default_factory=list)  # (step, tier, why)

    def __post_init__(self) -> None:
        self.kind = self.kind or goal_kind(self.goal)

    def tier(self, step: int, history: list[dict]) -> tuple[str, str]:
        """('fast' | 'strong', why) for the next call."""
        if not enabled():
            return "strong", "speed engine off"
        if self.kind == "code":
            return self._note(step, "strong", "code work")
        if self.pictures and step == 1:
            return self._note(step, "strong", "reading exact values from a picture")
        last_user = next((m for m in reversed(history) if m.get("role") == "user"), None)
        if last_user and re.match(r"\[(Self-check|A compiled shortcut|Your last reply|Message drafts|Replan)", str(last_user.get("text", ""))):
            return self._note(step, "strong", "fixing after a check")
        tail = _results_since_last_assistant(history)
        if tail and any(str(m.get("content", "")).startswith("ERROR") for m in tail):
            return self._note(step, "strong", "recovering from a failed step")
        if self.fast_misses >= 2:
            return self._note(step, "strong", "the fast model is going round in circles")
        return self._note(step, "fast", "routine step")

    def after_tools(self, tier: str, results_ok: list[bool]) -> None:
        if tier == "fast" and results_ok and not any(results_ok):
            self.fast_misses += 1
        elif any(results_ok):
            self.fast_misses = 0

    def escalate(self, turn: AssistantTurn) -> str:
        """Why the fast model's answer should be redone by the strong model, or ''."""
        if self.escalations >= 6:
            return ""
        for call in turn.tool_calls or []:
            args = call.args or {}
            for k in _COMPOSE_ARGS:
                v = args.get(k)
                n = len(v) if isinstance(v, str) else len(str(v)) if isinstance(v, (list, dict)) else 0
                if n >= _COMPOSE_MIN and call.name not in _NOT_WRITING:
                    return f"{call.name} writes {n} characters of text"
            if call.name in ("code_edit", "write_file") and len(str(args)) > 900:
                return f"{call.name} writes a lot"
        if not turn.tool_calls and self.kind == "writing" and len(turn.text or "") >= _LONG_REPLY:
            return "a long written answer"
        return ""

    def escalated(self, step: int, why: str) -> None:
        self.escalations += 1
        self.log.append((step, "strong", "escalated: " + why))

    def _note(self, step: int, tier: str, why: str) -> tuple[str, str]:
        self.log.append((step, tier, why))
        return tier, why


# Tools whose long text is data being moved, not writing (rows, extracted records, pasted tables).
_NOT_WRITING = frozenset({"enter_rows", "check_data", "read_table", "make_batch", "enter_batch", "excel_build",
                          "excel_add_rows", "save_comments", "sales_report", "run_playbook", "intake"})


def _results_since_last_assistant(history: list[dict]) -> list[dict]:
    out: list[dict] = []
    for m in reversed(history):
        if m.get("role") == "assistant":
            break
        if m.get("role") == "tool":
            out.append(m)
    return out


# ------------------------------------------------------------------ the planner

PLAN_SYSTEM = (
    "You plan work for a desktop assistant that has tools for apps, files, Excel, Word, PDF, email and the screen. "
    "Write a short numbered plan for the request: at most 8 steps, each one line, concrete (which file, app, sheet). "
    "Put [together] after steps that don't depend on the step before them, so they can run at the same time. Put "
    "[careful] after steps that need careful writing or judgment. No introduction, no closing line, no questions."
)


def make_plan(brain, goal: str) -> list[str]:
    """A short plan from the fast model (no tools). [] when it can't be had."""
    try:
        turn = complete(brain, pick(brain, "fast"), PLAN_SYSTEM, [{"role": "user", "text": goal[:2000]}], [])
    except Exception as e:  # noqa: BLE001 - a plan is a nice-to-have
        logger.info("planner skipped: %s", e)
        return []
    steps = []
    for line in (turn.text or "").splitlines():
        line = line.strip().lstrip("-*• ").strip()
        m = re.match(r"^(\d+)[.)]\s*(.+)$", line)
        if m:
            steps.append(m.group(2).strip()[:200])
    return steps[:8]


def plan_note(steps: list[str]) -> str:
    lines = "\n".join(f"{i}. {s}" for i, s in enumerate(steps, 1))
    return (
        "[Plan for this request (from the planner). Follow it unless what you see says otherwise. Do the steps marked "
        "[together] in ONE turn as several tool calls; they run at the same time.\n" + lines + "]"
    )
