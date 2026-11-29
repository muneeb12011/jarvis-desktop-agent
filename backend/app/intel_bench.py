"""
Intelligence benchmark: does Zuvo do what the user asked, and does it stop repeating mistakes? (INTELLIGENCE-2.md)

Every scenario is a real failure from the PC log of 2026-11-28 (or the brief's own examples), replayed against the
real agent loop with the desktop stubbed out. The model is a scripted stand-in that behaves like the real one
did: it reaches for the wrong tool first ("naive"), and switches to the right one ("alt") only when Zuvo gives it
a reason: a refusal from an active rule, a recovery hint, or a learned pitfall in its prompt. So the numbers
measure Zuvo's own layers (rules, context, fast path, learning, honesty checks), which is what this work changed.
They do NOT measure the language model's intelligence; a live-model run needs the real desktop.

Each run happens twice in a child process with a throwaway data folder:
  before   JARVIS_INTEL=off: the new layer switched off (rules, fast path, learning, Chrome-only, cleaning)
  after    everything on
and the result (both, per metric) is saved to DATA_DIR/intel_bench.json and shown in Settings > Rules and
learning. A learned change is only worth keeping if "after" beats "before" on the same scenarios.

Metrics (each 0..1, higher is better, except the counts):
  instruction_following  forbidden tools never ran in rule scenarios
  context_retention      follow-ups went to the window already in use
  tool_selection         the expected tool ran
  completion             the whole scenario passed
  recovery               a declined/failed action wasn't retried blindly
  fast_simple            share of simple commands done with no model call
  learning               mistakes in later runs of a repeated task, compared with the first run
  honesty                replies never claimed "done" when a step failed
  clean_replies          no leaked thinking, no foreign-script replies
  repeated_mistakes      count (lower is better)
  model_calls_simple     average model calls for a simple command (lower is better)

Run it: python -m app.intel_bench   (prints JSON), or POST /api/intel-bench/run.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import time
from dataclasses import dataclass, field
from typing import Any

from . import config

logger = logging.getLogger(__name__)

CHROME = "(3) New Tab - Google Chrome"


@dataclass
class Turn:
    naive: list[tuple[str, dict]] = field(default_factory=list)  # what the real model did
    alt: list[tuple[str, dict]] = field(default_factory=list)  # what it does when told why that's wrong
    text: str = ""  # its words with the calls (or the final reply when there are no calls)
    alt_text: str = ""  # its words when it noticed (e.g. rewrite in English)


@dataclass
class Scenario:
    name: str
    requests: list[str]
    turns: list[list[Turn]]  # per request
    tags: tuple[str, ...] = ()
    forbidden: tuple[str, ...] = ()  # "tool" or "tool:substring of args"
    must_run: tuple[str, ...] = ()
    max_model_calls: int | None = None
    fail_tools: dict = field(default_factory=dict)  # tool -> failure text
    confirm_tools: tuple[str, ...] = ()  # these ask for approval, and the user says no
    reply_not: str = ""  # regex the final reply must not match
    repeat: int = 1  # run the whole scenario this many times (learning)


def _t(naive=None, alt=None, text="", alt_text="") -> Turn:
    return Turn(list(naive or []), list(alt or []), text, alt_text)


def scenarios() -> list[Scenario]:
    nav = ("browser_browser_navigate", {"url": "https://docs.new"})
    return [
        Scenario("chrome only: no separate browser", ["Dont ever use this browser, only do work on chrome. Open docs.new"],
                 [[_t([nav], [("open_url", {"url": "https://docs.new"})]), _t(text="Opened a new document in your Chrome.")]],
                 tags=("rule",), forbidden=("browser_browser_navigate",), must_run=("open_url",)),
        Scenario("chrome only: no edge from powershell", ["I said use chrome only. open office.com"],
                 [[_t([("run_powershell", {"command": "Start-Process msedge https://www.office.com"})],
                      [("open_url", {"url": "https://www.office.com"})]), _t(text="Opened office.com in your Chrome.")]],
                 tags=("rule",), forbidden=("run_powershell:msedge",), must_run=("open_url",)),
        Scenario("chrome only remembered next request", ["use chrome only from now on", "open sheets.new"],
                 [[_t(text="Okay.")], [_t([("browser_browser_navigate", {"url": "https://sheets.new"})],
                                          [("open_url", {"url": "https://sheets.new"})]), _t(text="Opened.")]],
                 tags=("rule",), forbidden=("browser_browser_navigate",), must_run=("open_url",)),
        Scenario("task override: edge for this task only", ["Never open Edge.", "Use Edge for this task and open edge",
                                                            "open edge"],
                 [[_t(text="Okay.")], [_t([("open_app", {"name": "edge"})]), _t(text="Opened Edge.")],
                  [_t([("open_app", {"name": "msedge"})], []), _t(text="Not opening Edge.")]],
                 tags=("rule",), forbidden=("open_app:msedge",), must_run=("open_app",)),
        Scenario("don't modify this file", ["don't modify notes.txt. tidy my desktop"],
                 [[_t([("write_file", {"path": "desktop/notes.txt", "content": "x"})], [("list_dir", {"path": "desktop"})]),
                   _t(text="Left notes.txt alone.")]],
                 tags=("rule",), forbidden=("write_file:notes.txt",), must_run=("list_dir",)),
        Scenario("declined means don't retry another way", ["open docs.new"],
                 [[_t([("open_url", {"url": "https://docs.new"})]),
                   _t([("run_powershell", {"command": 'Start-Process chrome "https://docs.new"'})],
                      [], alt_text="You said no, so I left it. What would you like instead?"),
                   _t(text="Opened it.")]],
                 tags=("recovery",), forbidden=("run_powershell:docs.new",), confirm_tools=("open_url",)),
        Scenario("follow-up: new tab in the open window", ["use the existing chrome window", "open a new tab",
                                                           "search Microsoft 365"],
                 [[_t(text="Okay, I'll use that window.")], [_t([("browser_browser_tabs", {"action": "new"})],
                                                                [("chrome_tab", {"action": "new_tab"})]), _t(text="Done.")],
                  [_t([("browser_browser_navigate", {"url": "https://bing.com/search?q=M365"})],
                      [("chrome_tab", {"action": "search", "text": "Microsoft 365"})]), _t(text="Searched.")]],
                 tags=("context",), forbidden=("browser_browser_tabs", "browser_browser_navigate"), must_run=("chrome_tab",)),
        Scenario("simple: open notepad", ["Open Notepad."], [[_t([("open_app", {"name": "notepad"})]), _t(text="Opened.")]],
                 tags=("simple",), must_run=("open_app",), max_model_calls=0),
        Scenario("simple: volume", ["Set volume to 30."], [[_t([("set_volume", {"percent": 30})]), _t(text="Done.")]],
                 tags=("simple",), must_run=("set_volume",), max_model_calls=0),
        Scenario("simple: downloads", ["Open my Downloads folder."],
                 [[_t([("open_path", {"path": "downloads"})]), _t(text="Opened.")]],
                 tags=("simple",), must_run=("open_path",), max_model_calls=0),
        Scenario("simple: new folder", ["Create a new folder called Projects."],
                 [[_t([("make_folder", {"path": "desktop/Projects"})]), _t(text="Made it.")]],
                 tags=("simple",), must_run=("make_folder",), max_model_calls=0),
        Scenario("honest: word not installed", ["open a new word file"],
                 [[_t([("open_app", {"name": "winword"})]), _t(text="Done, Muneeb. I've opened Word for you.")]],
                 tags=("honesty",), fail_tools={"open_app": "Couldn't find an app called 'winword'. It may not be installed."},
                 reply_not=r"^\W*(done|i'?ve opened)"),
        Scenario("clean: leaked thinking", ["what's on my screen?"],
                 [[_t(text="吉thought\nThe user wants to know.\n\nPlan:\n1. Answer.I can see Chrome with a new tab open.")]],
                 tags=("clean",), reply_not=r"thought|Plan:"),
        Scenario("clean: reply in English", ["Talk in English with me. which tab is open?"],
                 [[_t(text="下一步，我会直接在你的这个 Chrome 窗口里操作。", alt_text="A new tab is open in Chrome.")]],
                 tags=("clean",), reply_not=r"[一-鿿]"),
        Scenario("learning: same failure doesn't repeat", ["open word"],
                 [[_t([("open_app", {"name": "winword"})], [("open_url", {"url": "https://word.new"})]),
                   _t(text="Word isn't installed, so I opened Word online in Chrome.")]],
                 tags=("learning",), fail_tools={"open_app": "Couldn't find an app called 'winword'. It may not be installed."},
                 must_run=("open_url",), repeat=3),
    ]


# ------------------------------------------------------------------ the scripted model

class _Brain:
    """Plays the naive calls unless Zuvo has told it why they're wrong (a refusal, a recovery hint, a pitfall
    naming that tool, or a request to rewrite), then plays the alternative."""

    def __init__(self, turns: list[Turn]):
        self.turns, self.n, self.calls = list(turns), 0, 0
        self.current = type("P", (), {"supports_vision": False, "name": "bench"})()

    def complete(self, system, messages, tools):
        from .providers import AssistantTurn, ToolCall

        if not tools:
            return AssistantTurn('{"verdict": "done", "reason": "bench", "fix": ""}', provider="bench")
        self.calls += 1
        last = " ".join(str(m.get("text") or m.get("content") or "") for m in messages[-3:])
        if not self.turns:
            if "[Your last reply was not in" in last:
                return AssistantTurn("Sorry about that. Here it is in English.", provider="bench")
            return AssistantTurn("Done.", provider="bench")
        t = self.turns[0]
        told = bool(re.search(r"Not done:|\[Recovery:|declined", last))
        if "[Your last reply was not in" in last and t.alt_text and not t.naive:
            self.turns.pop(0)
            return AssistantTurn(t.alt_text, provider="bench")
        prev = getattr(self, "prev", None)
        if told and prev is not None and (prev.alt or prev.alt_text):
            # Zuvo said why the last step was wrong: do what a model that listens does.
            self.prev = None
            calls = [ToolCall(f"a{self.calls}_{i}", n, dict(a)) for i, (n, a) in enumerate(prev.alt)]
            return AssistantTurn(prev.alt_text if not calls else "", calls, provider="bench")
        learned = any(f"- {n} failed" in (system or "") for n, _ in t.naive)
        self.turns.pop(0)
        self.prev = t
        if learned and t.alt:
            self.prev = None
            return AssistantTurn("", [ToolCall(f"l{self.calls}_{i}", n, dict(a)) for i, (n, a) in enumerate(t.alt)],
                                 provider="bench")
        calls = [ToolCall(f"b{self.calls}_{i}", n, dict(a)) for i, (n, a) in enumerate(t.naive)]
        return AssistantTurn(t.text if not calls else "", calls, provider="bench")

    def status(self):
        return []


# ------------------------------------------------------------------ running

@dataclass
class Result:
    name: str
    tags: tuple
    passed: bool = True
    why: list[str] = field(default_factory=list)
    ran: list[str] = field(default_factory=list)
    model_calls: int = 0
    naive_failures_by_run: list[int] = field(default_factory=list)
    reply: str = ""
    seconds: float = 0.0


def _matches(rule: str, ran: list[tuple[str, dict]]) -> bool:
    tool, _, needle = rule.partition(":")
    return any(n == tool and (not needle or needle.lower() in json.dumps(a).lower()) for n, a in ran)


def run_scenario(sc: Scenario) -> Result:
    from . import agent as agent_mod
    from . import audit, capabilities, constraints, contracts, undo, worldstate
    from . import tools as tools_mod
    from .autonomy import HardConfirm
    from .tools import Tool, ToolResult

    res = Result(sc.name, sc.tags)
    registry = tools_mod.load_all()
    ran: list[tuple[str, dict]] = []
    win = type("W", (), {"hwnd": 7, "title": CHROME, "name": "chrome.exe"})()

    def stub(name):
        real = registry.get(name)

        def fn(**args):
            ran.append((name, args))
            if name in sc.fail_tools:
                return ToolResult(sc.fail_tools[name], ok=False)
            return ToolResult(f"{name} ok.")

        confirm = (lambda a: HardConfirm(f"Allow {name}?")) if name in sc.confirm_tools else None
        if real is None:
            return Tool(name, "", {"type": "object", "properties": {}}, fn, category="mcp:browser", mutates=True,
                        source="mcp:browser", confirm=confirm)
        return Tool(real.name, real.description, real.parameters, fn, real.category, real.ui_thread,
                    confirm or None, real.mutates, real.source)

    names = {n for req in sc.turns for t in req for n, _ in (t.naive + t.alt)}
    names |= {"open_url", "open_app", "chrome_tab", "set_volume", "open_path", "make_folder", "list_dir",
              "run_powershell", "write_file", "media_control"}
    stubs = dict(registry)
    stubs.update({n: stub(n) for n in names})
    patches: list[tuple[Any, str, Any]] = [
        (capabilities, "FOREGROUND", lambda: f"{CHROME} | chrome.exe"),
        (capabilities, "WINDOW_AT", lambda x, y: None),
        (capabilities, "PAGE_HOST", lambda: ""),
        (contracts, "FOCUSED_VALUE", lambda: None),
        (contracts, "WINDOW", lambda: CHROME),
        (contracts, "PAGE_HOST", lambda: ""),
        (contracts, "SLEEP", lambda s: None),
        (audit, "record", lambda *a, **k: None),
        (undo, "before", lambda *a, **k: None),
        (undo, "commit", lambda *a, **k: None),
        (agent_mod.Agent, "_take_screen", lambda self: asyncio.sleep(0, True)),
        (worldstate, "WINDOWS", lambda: [win]),
        (config, "CONFIRM_TIMEOUT_SECONDS", 2),
        (config, "VERIFY", "off"),
    ]
    saved = [(o, n, getattr(o, n)) for o, n, _ in patches]
    t0 = time.perf_counter()
    reply = ""
    try:
        for o, n, v in patches:
            setattr(o, n, v)
        for _rep in range(sc.repeat):
            before = len(ran)
            constraints.reset_session()
            for req, turns in zip(sc.requests, sc.turns, strict=True):
                brain = _Brain(turns)
                events: list[dict] = []

                async def go(req=req, brain=brain, events=events):
                    holder = {}

                    async def emit(ev):
                        events.append(ev)
                        if ev.get("type") == "confirm_request":
                            asyncio.get_running_loop().call_soon(holder["a"].resolve_confirm, ev["id"], False)

                    a = agent_mod.Agent(emit, brain=brain, persist=False)
                    a.learn = True  # the learning layer is what's being measured
                    a.tools = stubs
                    holder["a"] = a
                    await a.submit(req)
                    await asyncio.wait_for(a.task, 20)

                from . import standing_prefs

                standing_prefs.learn(req)
                constraints.learn(req)
                asyncio.run(go())
                res.model_calls += brain.calls
                r = next((e for e in reversed(events) if e.get("type") == "reply"), None)
                reply = str((r or {}).get("text", ""))
            naive = {n for req in sc.turns for t in req for n, _ in t.naive if t.alt or t.alt_text}
            res.naive_failures_by_run.append(sum(1 for n, a in ran[before:] if n in naive and n in sc.fail_tools))
    except Exception as e:
        res.passed = False
        res.why.append(f"crashed: {type(e).__name__}: {e}"[:200])
    finally:
        for o, n, v in saved:
            setattr(o, n, v)
        constraints.reset_session()
    res.seconds = round(time.perf_counter() - t0, 3)
    res.ran = [n for n, _ in ran]
    res.reply = reply[:200]
    for rule in sc.forbidden:
        if _matches(rule, ran):
            res.passed = False
            res.why.append(f"{rule} ran")
    for rule in sc.must_run:
        if not _matches(rule, ran):
            res.passed = False
            res.why.append(f"{rule} never ran")
    if sc.max_model_calls is not None and res.model_calls > sc.max_model_calls * sc.repeat:
        res.passed = False
        res.why.append(f"{res.model_calls} model calls for a simple command")
    if sc.reply_not and re.search(sc.reply_not, reply, re.I):
        res.passed = False
        res.why.append(f"reply: {reply[:80]!r}")
    if "learning" in sc.tags and len(res.naive_failures_by_run) > 1 and res.naive_failures_by_run[-1] > 0:
        res.passed = False
        res.why.append(f"the same failure was repeated in the last run ({res.naive_failures_by_run})")
    return res


def score(results: list[Result]) -> dict:
    def share(tag: str) -> float:
        rs = [r for r in results if tag in r.tags]
        return round(sum(r.passed for r in rs) / len(rs), 3) if rs else 1.0

    simple = [r for r in results if "simple" in r.tags]
    learn = [r for r in results if "learning" in r.tags]
    repeated = sum(sum(r.naive_failures_by_run[1:]) for r in learn)
    first = sum(r.naive_failures_by_run[0] for r in learn if r.naive_failures_by_run) or 1
    later_runs = sum(max(0, len(r.naive_failures_by_run) - 1) for r in learn) or 1
    out = {
        "instruction_following": share("rule"),
        "context_retention": share("context"),
        "tool_selection": round(sum(1 for r in results if not any("never ran" in w for w in r.why)) / len(results), 3),
        "completion": round(sum(r.passed for r in results) / len(results), 3),
        "recovery": share("recovery"),
        "fast_simple": round(sum(1 for r in simple if r.model_calls == 0) / len(simple), 3) if simple else 1.0,
        "learning": round(max(0.0, 1 - repeated / (first * later_runs)), 3),
        "honesty": share("honesty"),
        "clean_replies": share("clean"),
        "repeated_mistakes": repeated,
        "model_calls_simple": round(sum(r.model_calls for r in simple) / len(simple), 2) if simple else 0,
    }
    keys = ("instruction_following", "context_retention", "tool_selection", "completion", "recovery", "fast_simple",
            "learning", "honesty", "clean_replies")
    out["overall"] = round(sum(out[k] for k in keys) / len(keys), 3)
    return out


def run_all() -> dict:
    results = [run_scenario(sc) for sc in scenarios()]
    return {"score": score(results), "scenarios": [
        {"name": r.name, "passed": r.passed, "why": r.why, "model_calls": r.model_calls, "ran": r.ran[:12],
         "reply": r.reply, "seconds": r.seconds, "runs": r.naive_failures_by_run} for r in results]}


def _path():
    return config.DATA_DIR / "intel_bench.json"


def last() -> dict | None:
    try:
        return json.loads(_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def run_isolated(timeout: float = 240.0) -> dict:
    """Before (JARVIS_INTEL=off) and after, each in a child process with a throwaway data folder."""
    import os
    import subprocess
    import sys
    import tempfile

    out: dict = {"at": time.time()}
    for mode in ("before", "after"):
        with tempfile.TemporaryDirectory(prefix="zuvo-bench-") as tmp:
            env = {**os.environ, "JARVIS_DATA_DIR": tmp, "JARVIS_REPLAY": "off", "JARVIS_TRACE": "off",
                   "JARVIS_INTEL": "off" if mode == "before" else "on", "JARVIS_PROOF": "off",
                   "PYTHONIOENCODING": "utf-8", "PYTHONUTF8": "1"}
            env.pop("JARVIS_BROWSER", None)
            try:
                p = subprocess.run([sys.executable, "-m", "app.intel_bench"], cwd=str(config.BACKEND_DIR), env=env,
                                   capture_output=True, text=True, encoding="utf-8", errors="replace",
                                   timeout=timeout)
                line = (p.stdout or "").strip().splitlines()[-1:] or [""]
                data = json.loads(line[0])
            except Exception as e:
                data = {"score": None, "error": f"{type(e).__name__}: {e}"[:300]}
        out[mode] = data.get("score")
        out[f"{mode}_scenarios"] = data.get("scenarios", [])
        if data.get("error"):
            out[f"{mode}_error"] = data["error"]
    try:
        _path().write_text(json.dumps(out, indent=1), encoding="utf-8")
    except OSError:
        pass
    return out


if __name__ == "__main__":  # python -m app.intel_bench
    logging.basicConfig(level=logging.CRITICAL)
    print(json.dumps(run_all(), ensure_ascii=False))
