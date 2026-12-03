"""Task state for one request: the plan, what's done, what keeps failing, and how far the run may go (AUTONOMY.md).

Before this, Zuvo's plan was a note the model read once and a picture for the user; nothing in code knew which
step it was on. A run stopped at a fixed 30 steps even when it was moving well (a 40-row job died at row 28), and a
run that kept hitting the same wall used all 30 steps before saying so. This module fixes three things in code:

1. State tracking. The plan (from the planner or the model's update_plan) is kept as steps with a status. Every
   tool result counts as progress or not: a successful action that wasn't done before is progress; a repeat or a
   failure is not. A short "[Task state]" block goes into the prompt each step, so a long run never loses its place.
2. A budget that follows progress. The usual step cap stays; while the run keeps making progress it gets 25 more
   steps at a time, up to a hard cap of 200. A run that stops making progress does not.
3. Stuck detection and replanning. No progress for STALL steps, or the same tool failing the same way three
   times, is "stuck". The first time, Zuvo writes a replan note in code: what failed and why (from the failure
   classes), what not to do again, and asks for a different approach on the strong model. Stuck again after that
   ends the run honestly with what's done and what isn't, instead of burning the remaining steps.

The plan and its progress are also written to the task journal (continuity.py), so "continue what you were
doing" after a shutdown knows which plan step it was on.

JARVIS_TASKSTATE=off switches all of it off (the benchmark's "before").
"""

from __future__ import annotations

import hashlib
import json
import os
import re
from collections import Counter
from dataclasses import dataclass, field

STALL = 6  # steps in a row with no progress = stuck
SAME_FAIL = 3  # the same tool failing the same way this often = stuck
CHUNK = 25  # extra steps granted at a time while progressing
HARD_CAP = 200  # never more than this in one request
MAX_REPLANS = 3  # replans (so 4 approaches in all) before stopping honestly (JARVIS_MAX_REPLANS)
RECENT = 10  # "still progressing" = progress in the last this-many steps

_QUIET = {"update_plan", "screenshot", "wait", "enable_tools", "get_datetime", "about_me", "task_note", "list_windows"}
_DONE_WORDS = re.compile(r"\b(done|finished|completed|saved|sent|created|entered)\b", re.I)


def enabled() -> bool:
    return os.environ.get("JARVIS_TASKSTATE", "on").strip().lower() not in ("off", "0", "false", "no")


def max_replans() -> int:
    try:
        return min(6, max(1, int(os.environ.get("JARVIS_MAX_REPLANS", MAX_REPLANS))))
    except ValueError:
        return MAX_REPLANS


def hard_cap() -> int:
    try:
        return max(30, int(os.environ.get("JARVIS_MAX_STEPS_HARD", HARD_CAP)))
    except ValueError:
        return HARD_CAP


@dataclass
class Step:
    text: str
    status: str = "pending"  # pending | active | done | failed | skipped


@dataclass
class TaskState:
    goal: str
    base_limit: int = 30
    plan: list[Step] = field(default_factory=list)
    step: int = 0  # agent loop step last seen
    progress_steps: list[int] = field(default_factory=list)  # loop steps that made progress
    seen: set = field(default_factory=set)  # successful actions already done (name + args hash)
    fails: Counter = field(default_factory=Counter)  # (tool, failure class) -> count
    fail_text: dict = field(default_factory=dict)  # (tool, class) -> last error line
    ok_actions: int = 0
    failed_actions: int = 0
    replans: int = 0
    stuck_reason: str = ""
    extra: int = 0  # steps granted beyond the base limit
    recent_ok: list = field(default_factory=list)  # the last few new successful actions, as short labels
    _last_stuck_step: int = 0

    # ------------------------------------------------------------ the plan

    def set_plan(self, steps: list[str], current: int | None = None) -> None:
        clean = [re.sub(r"\[(together|careful)\]", "", s).strip() for s in steps if str(s).strip()][:12]
        if not clean:
            return
        old = {s.text.lower(): s.status for s in self.plan}
        self.plan = [Step(t, old.get(t.lower(), "pending")) for t in clean]
        if current is not None:
            for i, s in enumerate(self.plan):
                if i < current and s.status in ("pending", "active"):
                    s.status = "done"
                elif i == current and s.status == "pending":
                    s.status = "active"
                elif i > current and s.status == "active":
                    s.status = "pending"

    def plan_done(self) -> int:
        return sum(1 for s in self.plan if s.status == "done")

    # ------------------------------------------------------------ every tool result

    def observe(self, step: int, name: str, args: dict, ok: bool, text: str = "", failure_class: str = "") -> bool:
        """Count one tool result. True when it moved the task forward."""
        self.step = max(self.step, step)
        if name == "update_plan":
            before = self.plan_done()
            self.set_plan(list(args.get("steps") or []), _int(args.get("current")))
            if self.plan_done() > before:
                self._progress(step)
                return True
            return False
        if name in _QUIET:
            return False
        if not ok:
            self.failed_actions += 1
            key = (name, failure_class or "failed")
            self.fails[key] += 1
            self.fail_text[key] = (text or "").strip().splitlines()[0][:160] if text else ""
            return False
        self.ok_actions += 1
        sig = name + ":" + hashlib.sha1(json.dumps(_stable(args), sort_keys=True, default=str).encode()).hexdigest()[:12]
        if sig in self.seen:
            return False  # the same thing again is not progress
        self.seen.add(sig)
        brief = ", ".join(f"{k}={str(v)[:30]}" for k, v in _stable(args).items()
                          if not isinstance(v, (dict, list)) and k not in ("text", "body", "content", "password"))[:90]
        self.recent_ok = (self.recent_ok + [f"{name}({brief})"])[-3:]
        self._progress(step)
        return True

    def _progress(self, step: int) -> None:
        if not self.progress_steps or self.progress_steps[-1] != step:
            self.progress_steps.append(step)
        active = next((s for s in self.plan if s.status == "active"), None)
        if active is None:
            nxt = next((s for s in self.plan if s.status == "pending"), None)
            if nxt is not None:
                nxt.status = "active"

    # ------------------------------------------------------------ budget and stuck

    def last_progress(self) -> int:
        return self.progress_steps[-1] if self.progress_steps else 0

    def progressing(self, step: int | None = None) -> bool:
        step = self.step if step is None else step
        return bool(self.progress_steps) and step - self.last_progress() < RECENT

    def limit(self) -> int:
        """The step cap right now: the base, plus chunks earned by progress, never above the hard cap."""
        if not enabled():
            return self.base_limit
        cap = self.base_limit + self.extra
        if self.step >= cap - 1 and self.progressing() and cap < hard_cap():
            self.extra += CHUNK
            cap = min(hard_cap(), self.base_limit + self.extra)
        return min(cap, hard_cap())

    def stuck(self, step: int) -> str:
        """Why the run is stuck now, or ''. Only once per stall (a replan resets the clock)."""
        if not enabled() or (self._last_stuck_step and step - self._last_stuck_step < STALL):
            return ""
        since = max(self.last_progress(), self._last_stuck_step)
        worst = self.fails.most_common(1)
        if step - since >= STALL and (self.failed_actions or self.ok_actions):
            why = f"{step - since} steps without getting further"
        elif worst and worst[0][1] >= SAME_FAIL * (self.replans + 1) and step > self.last_progress():
            (tool, klass), n = worst[0]
            why = f"{tool} failed {n} times ({klass.replace('_', ' ')})"
        else:
            return ""
        self._last_stuck_step = step
        self.stuck_reason = why
        return why

    def replan_note(self, why: str) -> str:
        self.replans += 1
        fails = "; ".join(f"{t} → {k.replace('_', ' ')} ×{n}" + (f" (\"{self.fail_text.get((t, k), '')}\")" if self.fail_text.get((t, k)) else "")
                          for (t, k), n in self.fails.most_common(4))
        done = [s.text for s in self.plan if s.status == "done"]
        left = [s.text for s in self.plan if s.status in ("pending", "active", "failed")]
        lines = [f"[Replan: you are stuck ({why})."]
        if fails:
            lines.append(f"What failed: {fails}. Do NOT try those again the same way.")
        if done:
            lines.append("Already done (don't redo): " + "; ".join(done[:6]) + ".")
        if left:
            lines.append("Still to do: " + "; ".join(left[:6]) + ".")
        if self.replans >= 2:
            # Earlier replans changed the details and it still failed: change the whole way of doing it.
            lines.append(f"This is attempt {self.replans + 1}: small changes haven't worked, so change the WAY, not the "
                         "details. Options: keyboard shortcuts or the address bar instead of clicking; a direct URL; a "
                         "file, Excel/Word or API tool instead of the screen; another app that does the same job; or "
                         "split the stuck step into smaller checked steps. Check the current state first.")
        lines.append("Work out why it failed, pick a DIFFERENT approach (another tool, app, path or order), call "
                     "update_plan with the new plan, then carry on. If it truly can't be done, stop and say plainly "
                     "what is done and what isn't.]")
        return " ".join(lines)

    def give_up(self) -> bool:
        """Stuck again after every allowed replan: stop here."""
        return self.replans >= max_replans()

    def summary(self, reason: str) -> str:
        """What the user is told when the run ends without finishing (stuck or out of steps)."""
        parts = [reason]
        done = [s.text for s in self.plan if s.status == "done"]
        left = [s.text for s in self.plan if s.status in ("pending", "active", "failed")]
        if done:
            parts.append("Done: " + "; ".join(done[:8]) + ".")
        elif self.ok_actions:
            parts.append(f"{self.ok_actions} step{'s' if self.ok_actions != 1 else ''} worked before that.")
        if left:
            parts.append("Not done yet: " + "; ".join(left[:8]) + ".")
        worst = self.fails.most_common(2)
        if worst:
            parts.append("What kept failing: " + "; ".join(
                f"{t} ({self.fail_text.get((t, k)) or k.replace('_', ' ')})" for (t, k), _ in worst) + ".")
        parts.append("Tell me how you'd like to go on, or say 'continue' to pick up from here.")
        return " ".join(parts)

    # ------------------------------------------------------------ what the model sees each step

    def prompt_block(self, step: int) -> str:
        if not enabled() or step < 2 or not (self.plan or self.ok_actions or self.failed_actions):
            return ""
        out = [f"\n\n[Task state, step {step} of up to {self.limit()}]"]
        if self.plan:
            marks = {"done": "✓", "active": "→", "failed": "✗", "skipped": "–", "pending": " "}
            out += [f" {marks.get(s.status, ' ')} {i}. {s.text}" for i, s in enumerate(self.plan, 1)]
            out.append(" Keep the plan current: call update_plan with current = the step you're on when you move on.")
        out.append(f" Actions so far: {self.ok_actions} worked, {self.failed_actions} failed."
                   + (f" Latest that worked: {'; '.join(self.recent_ok)}." if self.recent_ok else ""))
        out.append(" Older steps may have been trimmed from the conversation: trust this state, don't redo them.")
        if self.fails:
            (t, k), n = self.fails.most_common(1)[0]
            if n >= 2:
                out.append(f" Repeated failure: {t} ({k.replace('_', ' ')}) ×{n}; change approach rather than repeat it.")
        return "\n".join(out)

    def snapshot(self) -> dict:
        return {"plan": [{"text": s.text, "status": s.status} for s in self.plan], "ok": self.ok_actions,
                "failed": self.failed_actions, "replans": self.replans, "stuck": self.stuck_reason}


def _int(v) -> int | None:
    try:
        return int(v)
    except (TypeError, ValueError):
        return None


def _stable(args: dict) -> dict:
    return {k: v for k, v in (args or {}).items() if k not in ("reason", "why", "note")}


def finished_claim(text: str) -> bool:
    return bool(_DONE_WORDS.search(text or ""))
