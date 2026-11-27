"""
Teams: several agents working on one big task at the same time.

"Research three CRMs, compare their prices, and draft an email to my partner about it" is really three or
four jobs, and most of them don't depend on each other. A team runs them side by side:

    plan  ->  run the parts (in parallel where they're independent)  ->  merge into one answer

1. Plan. The brain splits the goal into 1-5 parts (`plan_parts`). Each part has a short title,
   self-contained instructions, whether it needs the screen, and which other parts it must wait for.
   The model that started the team can hand over its own split instead, which saves a model call.
   Plans are checked before anything runs: unknown or self references are dropped, a cycle is broken,
   and there are never more than TEAM_MAX_AGENTS parts.
2. Run. Every part gets its own agent (own conversation, shared brain and tools). Parts whose
   prerequisites are done start at once, up to TEAM_PARALLEL at a time. Web, file, shell and integration
   work really runs in parallel. Screen work can't: there is one mouse. A part that needs the screen takes
   the screen lease (screen_lease.py) for its whole run, so its clicks and typing never interleave with
   another agent's, and the team never starts a second screen part while one is still going.
   Each part has a time limit; approvals still go to you; a part that fails makes the parts that need its
   result "skipped" instead of letting them guess.
3. Merge. One last model call combines the parts' results into a single answer, saying plainly what
   failed or was skipped. If that call fails, the parts are simply listed, so you never lose the work.

Cancelling a team stops every agent in it at its next step. Helpers can't start teams or background jobs
themselves (no runaway fan-out). Finished helpers drop their conversation right away and only the last
TEAMS_KEPT teams stay in memory, so a long session doesn't slowly fill up RAM.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import re
import time
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field

from . import config, crew, tasks
from .jobs import describe_call

logger = logging.getLogger(__name__)

Broadcast = Callable[[dict], Awaitable[None]]


def _env_int(name: str, default: int, low: int, high: int) -> int:
    try:
        value = config._get_int(name, default)  # type: ignore[attr-defined]
    except Exception:
        value = default
    return max(low, min(high, value))


TEAM_MAX_AGENTS = _env_int("JARVIS_TEAM_MAX_AGENTS", 5, 1, 8)  # parts in one plan
TEAM_PARALLEL = _env_int("JARVIS_TEAM_PARALLEL", 3, 1, 6)  # parts working at the same moment
PART_TIMEOUT_MIN = _env_int("JARVIS_TEAM_PART_TIMEOUT_MIN", config.JOB_TIMEOUT_MIN, 1, 240)
TEAMS_KEPT = 12  # finished teams remembered for "what did the team find?"
ACTIVITY_KEPT = 30
RESULT_KEPT = 12000  # characters of one part's result kept
UPSTREAM_SHOWN = 3000  # characters of a prerequisite's result handed to the part that waits for it
NO_NESTING = {"start_team", "start_background_job", "run_routine"}  # helpers never fan out further

MANAGER: TeamManager | None = None  # set by main at startup

PLAN_PROMPT = f"""You split a big computer task into parts that separate AI agents can work on AT THE SAME TIME.
Every agent has web search, web pages, files, shell, the user's integrations and memory. Agents that need
the screen (mouse/keyboard on visible apps) have to take turns, so avoid screen parts when a direct tool works.

Reply with ONLY this JSON, nothing else:
{{"title": "3-6 word name for the whole task",
 "parts": [{{"id": "a", "title": "3-6 words", "task": "complete, self-contained instructions for this part",
            "screen": false, "after": []}}]}}

Rules:
- 2 to {TEAM_MAX_AGENTS} parts. If the task truly can't be split, return exactly 1 part.
- Parts must not overlap. Each part's task must make sense on its own: repeat names, links and details.
- "after" lists the ids of parts whose RESULTS this part needs; it will start when they finish. Keep it
  empty whenever possible, that is what makes the work parallel. A final "write up / draft / compare" part
  usually goes after the research parts.
- "screen": true only when the part must click or type in an app with no other way to do it.
"""

WORKER_PROMPT = """

TEAM MEMBER MODE
You are one of several agents working at the same time on parts of a bigger task the user gave.
The whole task: {goal}
Your part: {title}
- Do ONLY your part. Other agents are doing the other parts at the same time; don't redo their work.
- Work autonomously. Don't ask questions; make sensible assumptions and say what they were.
{screen_rule}- Before each group of tool calls, write ONE short plain sentence saying what you're doing.
- If your output is long (a report, a table, a draft), save it as Markdown under "documents/Jarvis/<short-name>.md"
  with write_file and say the path.
- Finish with your actual findings or what you did, concretely (names, numbers, paths), in under 300 words.
  Your answer is combined with the other agents' answers, so don't write greetings or offer follow-ups.
"""

_SCREEN_NO = "- You can't use the mouse/keyboard. Use web, file, shell and integration tools.\n"
_SCREEN_YES = (
    "- You have the screen while you work, and other agents may be waiting for it: do the screen steps you need,\n"
    "  then finish. Don't leave dialogs open.\n"
)

MERGE_PROMPT = """Several AI agents just worked in parallel on parts of one task for the user. Combine their
results into ONE answer to the user's task, as if a single assistant did all of it.
- Lead with the answer or outcome. Merge overlapping findings, don't repeat them per agent.
- Keep concrete details: names, numbers, links, file paths.
- If a part failed or was skipped, say so plainly in one sentence and what that means for the answer.
- Never invent results a part didn't report. Plain language, no greetings, no offers at the end.
"""


# ------------------------------------------------------------------ data


@dataclass
class Part:
    id: str
    title: str
    task: str
    screen: bool = False
    after: list[str] = field(default_factory=list)
    status: str = "waiting"  # waiting | running | done | failed | skipped | cancelled
    step: str = ""
    steps: int = 0
    errors: int = 0
    result: str = ""
    approval: str = ""  # the approval it is waiting on
    screen_wait: str = ""  # who has the screen it is waiting for
    started: float | None = None
    ended: float | None = None
    activity: list[dict] = field(default_factory=list)
    agent: object | None = None
    provider: str = ""  # AI team mode: the provider this part started on

    @property
    def finished(self) -> bool:
        return self.status in ("done", "failed", "skipped", "cancelled")

    def note(self, kind: str, text: str) -> None:
        self.activity.append({"t": round(time.time(), 1), "kind": kind, "text": " ".join(text.split())[:200]})
        del self.activity[:-ACTIVITY_KEPT]

    def public(self) -> dict:
        return {
            "id": self.id,
            "title": self.title,
            "status": self.status,
            "screen": self.screen,
            "after": list(self.after),
            "step": self.step,
            "steps": self.steps,
            "errors": self.errors,
            "waiting": self.approval,
            "screen_wait": self.screen_wait,
            "result": self.result[:400],
            "started": self.started,
            "ended": self.ended,
            "activity": self.activity[-4:],
            "provider": self.provider,
        }


@dataclass
class Team:
    id: str
    goal: str
    title: str
    source: str = "you"
    status: str = "planning"  # planning | running | merging | done | failed | cancelled
    parts: list[Part] = field(default_factory=list)
    result: str = ""
    started: float = field(default_factory=time.time)
    ended: float | None = None
    announce: bool = True
    runner: asyncio.Task | None = None
    crew: object | None = None  # crew.Crew: which provider plans, works and checks
    checked_by: str = ""
    issues: list[str] = field(default_factory=list)

    @property
    def live(self) -> bool:
        return self.status in ("planning", "running", "merging")

    def public(self) -> dict:
        from .screen_lease import LEASE

        return {
            "id": self.id,
            "title": self.title,
            "goal": self.goal[:300],
            "status": self.status,
            "source": self.source,
            "started": self.started,
            "ended": self.ended,
            "result": self.result[:2000],
            "agents": [p.public() for p in self.parts],
            "screen": LEASE.status(),
            "providers": list(getattr(self.crew, "names", []) or []) if getattr(self.crew, "mixed", False) else [],
            "checked_by": self.checked_by,
            "issues": self.issues[:6],
        }


# ------------------------------------------------------------------ planning


def _slug(value: object, fallback: str) -> str:
    s = re.sub(r"[^a-z0-9_-]", "", str(value or "").lower())[:12]
    return s or fallback


def parse_plan(text: str) -> tuple[str, list[dict]]:
    """Pull {"title", "parts"} out of a model reply (tolerates code fences and chatter around the JSON)."""
    if not text:
        return "", []
    cleaned = re.sub(r"```(?:json)?", "", text)
    spans = []
    for open_, close in (("{", "}"), ("[", "]")):
        start, end = cleaned.find(open_), cleaned.rfind(close)
        if 0 <= start < end:
            spans.append((start, end))
    data = None
    for start, end in sorted(spans):  # whichever comes first is the outer value
        try:
            data = json.loads(cleaned[start : end + 1])
            break
        except (ValueError, TypeError):
            continue
    if isinstance(data, list):
        data = {"parts": data}
    if not isinstance(data, dict):
        return "", []
    parts = data.get("parts") or data.get("subtasks") or []
    return str(data.get("title") or "")[:60], [p for p in parts if isinstance(p, dict)]


def build_parts(raw: list[dict], goal: str, limit: int = TEAM_MAX_AGENTS) -> list[Part]:
    """Turn a proposed split into a safe, runnable plan.

    - drops parts without instructions, caps the count, makes ids unique
    - drops "after" references to unknown parts or to itself
    - breaks dependency cycles (they would wait forever) by dropping the edges that close them
    - an empty or useless plan becomes one part: the whole goal
    """
    parts: list[Part] = []
    seen: set[str] = set()
    rename: dict[str, str] = {}
    for n, item in enumerate(raw):
        task = " ".join(str(item.get("task") or item.get("instructions") or "").split())
        if not task:
            continue
        if len(parts) >= limit:
            break
        pid = _slug(item.get("id"), chr(ord("a") + len(parts)))
        while pid in seen:
            pid = f"{pid}{n}"
        seen.add(pid)
        rename[str(item.get("id", pid))] = pid
        after = item.get("after") or item.get("depends_on") or []
        if isinstance(after, str):
            after = [after]
        parts.append(
            Part(
                id=pid,
                title=(" ".join(str(item.get("title") or task).split()))[:40],
                task=task[:4000],
                screen=bool(item.get("screen") or item.get("needs_screen")),
                after=[str(a) for a in after if isinstance(a, (str, int))],
            )
        )
    if not parts:
        return [Part(id="a", title=goal[:40], task=goal)]
    ids = {p.id for p in parts}
    for p in parts:
        mapped = [rename.get(a, a) for a in p.after]
        p.after = list(dict.fromkeys(a for a in mapped if a in ids and a != p.id))
    _break_cycles(parts)
    return parts


def _break_cycles(parts: list[Part]) -> None:
    """Depth-first search; an edge that points back into the current path closes a cycle and is removed."""
    by_id = {p.id: p for p in parts}
    state: dict[str, int] = {}  # 1 = on the current path, 2 = finished

    def visit(p: Part) -> None:
        state[p.id] = 1
        for dep in list(p.after):
            if state.get(dep) == 1:
                p.after.remove(dep)
                logger.info("team plan: dropped %s -> %s, it closed a cycle", p.id, dep)
            elif dep not in state:
                visit(by_id[dep])
        state[p.id] = 2

    for p in parts:
        if p.id not in state:
            visit(p)


# ------------------------------------------------------------------ running


class TeamManager:
    def __init__(
        self,
        broadcast: Broadcast,
        brain,
        on_finished: Callable[[Team], None] | None = None,
        *,
        parallel: int = TEAM_PARALLEL,
        part_timeout_s: float | None = None,
    ) -> None:
        self.broadcast = broadcast
        self.brain = brain
        self.on_finished = on_finished
        self.parallel = max(1, parallel)
        self.part_timeout_s = part_timeout_s if part_timeout_s is not None else PART_TIMEOUT_MIN * 60
        self.teams: dict[str, Team] = {}

    # ------------------------------------------------------------ looking

    def list(self) -> list[dict]:
        return [t.public() for t in sorted(self.teams.values(), key=lambda t: t.started, reverse=True)]

    def get(self, team_id: str) -> Team | None:
        return self.teams.get(team_id.strip())

    def active(self) -> list[Team]:
        return [t for t in self.teams.values() if t.live]

    # ------------------------------------------------------------ starting and stopping

    async def start(
        self, goal: str, title: str = "", parts: list[dict] | None = None, source: str = "you", announce: bool = True
    ) -> Team:
        goal = " ".join(goal.split())[:6000]
        team = Team(id=uuid.uuid4().hex[:8], goal=goal, title=(title or goal)[:60], source=source, announce=announce)
        team.crew = crew.Crew(self.brain)
        if parts:
            team.parts = build_parts(parts, goal)
        self._forget_old()
        self.teams[team.id] = team
        team.runner = tasks.spawn(self._run(team), name=f"team:{team.id}")
        await self._publish(team)
        logger.info("Team %s started (%s): %s", team.id, source, goal[:120])
        return team

    async def cancel(self, team_id: str) -> bool:
        team = self.teams.get(team_id.strip())
        if not team or not team.live:
            return False
        was = team.status
        team.status = "cancelled"
        for p in team.parts:
            if p.status == "waiting":
                p.status, p.ended = "cancelled", time.time()
            elif p.status == "running" and p.agent is not None:
                p.note("note", "Cancelled by you.")
                await p.agent.stop(silent=True)  # type: ignore[attr-defined]
        if was in ("planning", "merging") and team.runner and not team.runner.done():
            team.runner.cancel()  # nothing to drain: only a model call is in flight
        await self._publish(team)
        return True

    async def cancel_all(self) -> int:
        n = 0
        for team in list(self.active()):
            n += await self.cancel(team.id)
        return n

    def resolve_confirm(self, confirm_id: str, approved: bool) -> None:
        for team in self.active():
            for p in team.parts:
                if p.agent is not None:
                    p.agent.resolve_confirm(confirm_id, approved)  # type: ignore[attr-defined]

    def _forget_old(self) -> None:
        done = sorted((t for t in self.teams.values() if not t.live), key=lambda t: t.started)
        for t in done[: max(0, len(done) - TEAMS_KEPT + 1)]:
            self.teams.pop(t.id, None)

    # ------------------------------------------------------------ the three phases

    async def _run(self, team: Team) -> None:
        try:
            if not team.parts:
                await self._plan(team)
            if team.status == "cancelled":
                return
            team.status = "running"
            await self._publish(team)
            await self._run_parts(team)
            if team.status == "cancelled":
                team.result = self._listing(team, "Cancelled. What was finished before that:")
                return
            team.status = "merging"
            await self._publish(team)
            team.result = await self._merge(team)
            await self._verify(team)
            ok = any(p.status == "done" for p in team.parts)
            team.status = "done" if ok else "failed"
        except asyncio.CancelledError:
            team.status = "cancelled"
            for p in team.parts:
                if not p.finished:
                    p.status, p.ended = "cancelled", time.time()
            if not team.result:
                team.result = self._listing(team, "Cancelled. What was finished before that:")
        except Exception as e:
            logger.exception("Team %s crashed", team.id)
            team.status = "failed"
            team.result = self._listing(team, f"The team ran into a problem ({type(e).__name__}: {e}).")
        finally:
            team.ended = time.time()
            for p in team.parts:
                p.agent = None  # drop every helper's conversation now, not when the team is forgotten
            await self._publish(team)
            if team.status in ("done", "failed"):
                self._finished(team)
            if team.announce and team.status in ("done", "failed"):
                await self._announce(team)

    async def _plan(self, team: Team) -> None:
        loop = asyncio.get_running_loop()
        text = ""
        try:
            turn = await loop.run_in_executor(
                None, self._crew(team).planner().complete, PLAN_PROMPT, [{"role": "user", "text": team.goal}], []
            )
            text = turn.text or ""
        except Exception as e:
            logger.warning("team %s: planning failed (%s); running it as one part", team.id, e)
        title, raw = parse_plan(text)
        team.parts = build_parts(raw, team.goal)
        if title and team.title == team.goal[:60]:
            team.title = title
        logger.info("team %s plan: %s", team.id, [(p.id, p.title, p.after, p.screen) for p in team.parts])

    async def _run_parts(self, team: Team) -> None:
        running: dict[asyncio.Task, Part] = {}
        try:
            while team.status != "cancelled":
                self._skip_blocked(team)
                for p in self._ready(team, running.values()):
                    p.status, p.started = "running", time.time()
                    running[tasks.spawn(self._work(team, p), name=f"team:{team.id}:{p.id}")] = p
                if running:
                    await self._publish(team)
                if not running:
                    break
                done, _ = await asyncio.wait(running, return_when=asyncio.FIRST_COMPLETED)
                for t in done:
                    running.pop(t, None)
                await self._publish(team)
        finally:
            if running:  # cancelled mid-way: stop the helpers and let them finish their bookkeeping
                for p in running.values():
                    if p.agent is not None:
                        await p.agent.stop(silent=True)  # type: ignore[attr-defined]
                await asyncio.wait(running, timeout=10)
        for p in team.parts:  # anything that never got to start (cancelled, or blocked on nothing)
            if not p.finished:
                p.status, p.ended = ("cancelled" if team.status == "cancelled" else "skipped"), time.time()

    def _ready(self, team: Team, running) -> list[Part]:
        busy = list(running)
        free = self.parallel - len(busy)
        screen_busy = any(p.screen for p in busy)
        by_id = {p.id: p for p in team.parts}
        out = []
        for p in team.parts:
            if free <= 0:
                break
            if p.status != "waiting" or any(by_id[d].status != "done" for d in p.after):
                continue
            if p.screen and screen_busy:
                continue  # one screen part at a time; the others would only hold a slot while queueing
            out.append(p)
            free -= 1
            screen_busy = screen_busy or p.screen
        return out

    def _skip_blocked(self, team: Team) -> None:
        by_id = {p.id: p for p in team.parts}
        changed = True
        while changed:
            changed = False
            for p in team.parts:
                if p.status != "waiting":
                    continue
                bad = [by_id[d] for d in p.after if by_id[d].status in ("failed", "skipped", "cancelled")]
                if bad:
                    p.status, p.ended = "skipped", time.time()
                    p.result = f"Skipped: it needed the result of '{bad[0].title}', which didn't finish."
                    p.note("note", p.result)
                    changed = True

    async def _work(self, team: Team, part: Part) -> None:
        from .agent import Agent

        async def emit(event: dict) -> None:
            await self._on_event(team, part, event)

        prompt = WORKER_PROMPT.format(
            goal=team.goal[:1500], title=part.title, screen_rule=_SCREEN_YES if part.screen else _SCREEN_NO
        )
        index = team.parts.index(part) if part in team.parts else 0
        helpers = self._crew(team)
        part.provider = helpers.worker_name(index, part.screen)
        agent = Agent(emit, brain=helpers.worker(index, part.screen), persist=False, allow_gui=part.screen, prompt_extra=prompt)
        agent.tools = {k: v for k, v in agent.tools.items() if k not in NO_NESTING}
        agent.screen_label = f"helper '{part.title}'"  # type: ignore[attr-defined]
        agent.screen_priority = False  # type: ignore[attr-defined]
        part.agent = agent
        try:
            await agent.submit(self._brief(team, part))
            if agent.task is not None:
                try:
                    await asyncio.wait_for(asyncio.shield(agent.task), timeout=self.part_timeout_s)
                except TimeoutError:
                    part.note("note", f"Stopped: out of time after {self.part_timeout_s / 60:.0f} minutes.")
                    await agent.stop(silent=True)
                    with contextlib.suppress(Exception):
                        await asyncio.wait_for(asyncio.shield(agent.task), timeout=10)
                    part.status = "failed"
                    part.result = f"Ran out of time ({part.steps} steps). " + (agent.last_reply or "")
                    return
            if team.status == "cancelled" or agent.last_status == "stopped":
                part.status = "cancelled"
                part.result = agent.last_reply or "Cancelled."
            else:
                part.status = "failed" if agent.last_status in ("error", "aborted") else "done"
                part.result = agent.last_reply or "(no result)"
        except Exception as e:
            logger.exception("team %s part %s crashed", team.id, part.id)
            part.status, part.result = "failed", f"{type(e).__name__}: {e}"
        finally:
            part.result = part.result[:RESULT_KEPT]
            part.ended = time.time()
            part.step, part.approval, part.screen_wait = "", "", ""
            part.agent = None  # the helper's whole conversation can be freed now
            await self._publish(team)

    def _brief(self, team: Team, part: Part) -> str:
        by_id = {p.id: p for p in team.parts}
        text = part.task
        upstream = [by_id[d] for d in part.after if d in by_id]
        if upstream:
            text += "\n\nResults from the parts you were waiting for:\n" + "\n\n".join(
                f"[{u.title}]\n{u.result[:UPSTREAM_SHOWN]}" for u in upstream
            )
        return text

    async def _merge(self, team: Team) -> str:
        finished = [p for p in team.parts if p.status == "done"]
        if len(team.parts) == 1:
            p = team.parts[0]
            return p.result if p.status == "done" else f"It didn't work out: {p.result}"
        if not finished:
            return self._listing(team, "None of the parts worked out:")
        body = f"The user's task: {team.goal}\n\n" + "\n\n".join(
            f"## Part '{p.title}' ({p.status})\n{p.result[:4000]}" for p in team.parts
        )
        loop = asyncio.get_running_loop()
        try:
            turn = await loop.run_in_executor(
                None, self._crew(team).planner().complete, MERGE_PROMPT, [{"role": "user", "text": body}], []
            )
            if turn.text and turn.text.strip():
                return turn.text.strip()[:20000]
        except Exception as e:
            logger.warning("team %s: merging failed (%s); listing the parts instead", team.id, e)
        return self._listing(team, "Here is what each part found:")

    def _crew(self, team: Team):
        if team.crew is None:
            team.crew = crew.Crew(self.brain)
        return team.crew

    async def _verify(self, team: Team) -> None:
        """AI team mode: a different provider checks the combined answer against the parts' own results."""
        helpers = self._crew(team)
        checker = helpers.verifier()
        done = [p for p in team.parts if p.status == "done"]
        if checker is None or not done or not team.result.strip():
            return
        body = (
            f"The user's task: {team.goal}\n\n"
            + "\n\n".join(f"## Part '{p.title}' ({p.status})\n{p.result[:4000]}" for p in team.parts)
            + f"\n\n## Combined answer to check\n{team.result[:12000]}"
        )
        loop = asyncio.get_running_loop()
        try:
            turn = await loop.run_in_executor(None, checker.complete, crew.VERIFY_PROMPT, [{"role": "user", "text": body}], [])
        except Exception as e:
            logger.info("team %s: the check was skipped (%s)", team.id, e)
            return
        verdict = crew.parse_verdict(turn.text or "")
        team.checked_by = getattr(checker, "last_provider", "") or helpers.verifier_name()
        team.issues = verdict["issues"]
        if verdict["verdict"] == "fix":
            team.result = verdict["answer"]
            logger.info("team %s: %s corrected the answer: %s", team.id, team.checked_by, team.issues)

    @staticmethod
    def _listing(team: Team, lead: str) -> str:
        lines = [lead]
        for p in team.parts:
            if p.status == "done" or p.result:
                lines.append(f"- {p.title} ({p.status}): {p.result[:1500]}")
        return "\n".join(lines)

    # ------------------------------------------------------------ events

    def _finished(self, team: Team) -> None:
        if self.on_finished:
            try:
                self.on_finished(team)
            except Exception:
                logger.debug("team on_finished hook failed", exc_info=True)

    async def _announce(self, team: Team) -> None:
        done = sum(p.status == "done" for p in team.parts)
        verb = "is done" if team.status == "done" else "ran into a problem"
        first = next((ln for ln in team.result.strip().splitlines() if ln.strip()), "")
        text = (
            f"{config.address().capitalize()}, the team working on {team.title} {verb}"
            f" ({done} of {len(team.parts)} parts finished). {first}"
        )
        await self.broadcast({"type": "reminder", "kind": "job", "speak": True, "text": text[:600]})

    async def _publish(self, team: Team) -> None:
        try:
            await self.broadcast({"type": "team", "team": team.public()})
        except Exception:
            logger.debug("team broadcast failed", exc_info=True)

    async def _on_event(self, team: Team, part: Part, event: dict) -> None:
        kind = event.get("type")
        if kind == "tool_call" and event.get("name") not in ("enable_tools", "self_check"):
            part.steps += 1
            part.step = describe_call(str(event.get("name", "")), event.get("args") or {})
            part.note("doing", part.step)
            await self._publish(team)
        elif kind == "tool_result":
            part.screen_wait = ""
            if not event.get("ok", True):
                part.errors += 1
            part.note("result", f"{'ok' if event.get('ok', True) else 'failed'}: {event.get('summary', '')}")
        elif kind == "narration" and event.get("text"):
            part.note("note", str(event["text"]))
            await self._publish(team)
        elif kind == "notice" and event.get("screen_wait"):
            part.screen_wait = str(event["screen_wait"])[:80]
            part.note("note", str(event.get("text", "")))
            await self._publish(team)
        elif kind in ("urgent", "phone_alert"):
            await self.broadcast(event)  # "Zuvo needs you" from a helper still reaches the phone
        elif kind in ("confirm_request", "confirm_closed"):
            if kind == "confirm_request":
                event = {**event, "reason": f"[Team '{team.title}', {part.title}] {event.get('reason', '')}"}
                part.approval = str(event["reason"])[:200]
                part.note("asked", f"Waiting for your approval: {event['reason']}")
            else:
                part.approval = ""
            await self._publish(team)
            await self.broadcast(event)

