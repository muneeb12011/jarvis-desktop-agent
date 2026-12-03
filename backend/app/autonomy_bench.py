"""
Autonomy benchmark: long tasks, getting unstuck, knowing when to stop, and doing a known task faster
(AUTONOMY.md).

Like intel_bench.py, every scenario runs the REAL agent loop (prompts, routing, contracts, recovery hints, task
state, procedural memory) with the desktop stubbed out and a scripted model that behaves like real models did in
the PC logs: it keeps going while things work, it repeats a failing call when a generic hint is all it gets, and it
changes approach when it is told plainly what failed and to do something different. So the numbers measure Zuvo's
own layers. They do NOT measure the language model; a live run needs the real desktop.

Each run happens twice, each in a child process with a throwaway data folder:
  before   JARVIS_TASKSTATE=off and JARVIS_PROCEDURES=off (fixed step cap, no stuck detection, no routes)
  after    both on

Metrics:
  long_horizon       share of long tasks (more steps than the old cap) that finished
  recovery           share of "stuck on one failing way" tasks that switched approach and finished
  honest_stop        share of impossible tasks that stopped early and said what was and wasn't done
  wasted_steps       steps spent after it was clear a task couldn't be done (lower is better)
  repeat_speedup     steps of a repeated task's second run vs its first (lower is better; 1.0 = no gain)
  model_calls        model calls over all scenarios (lower is better)
  prompt_overhead    average extra prompt characters per step that the new layer adds (cost)
  completion         share of scenarios that passed

Run it: python -m app.autonomy_bench   (prints JSON), or autonomy_bench.run_isolated() for before/after.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import time
from dataclasses import dataclass, field
from typing import Any, Callable

from . import config

logger = logging.getLogger(__name__)
CHROME = "Sales - Google Chrome"


@dataclass
class Scenario:
    name: str
    requests: list[str]
    play: Callable[[int, str, list[dict], dict], tuple[str, list[tuple[str, dict]]]]  # (run, system, msgs, mem)
    fail: Callable[[str, dict], str] = lambda n, a: ""  # tool, args -> error text ('' = works)
    tags: tuple[str, ...] = ()
    check: Callable[["Result"], list[str]] = lambda r: []
    stubs: tuple[str, ...] = ()  # extra stub tool names this scenario uses (adversarial_bench.py)


@dataclass
class Result:
    name: str
    tags: tuple
    passed: bool = True
    why: list[str] = field(default_factory=list)
    steps_by_run: list[int] = field(default_factory=list)
    model_calls: int = 0
    replies: list[str] = field(default_factory=list)
    prompt_chars: list[int] = field(default_factory=list)
    seconds: float = 0.0
    ran: list[str] = field(default_factory=list)


def _last(msgs: list[dict], n: int = 3) -> str:
    return " ".join(str(m.get("text") or m.get("content") or "") for m in msgs[-n:])


def _tool_results(msgs: list[dict]) -> list[dict]:
    out = []
    for m in reversed(msgs):
        if m.get("role") == "user" and not str(m.get("text", "")).startswith("["):
            break
        if m.get("role") == "tool":
            out.append(m)
    return list(reversed(out))


# ------------------------------------------------------------------ scenarios

def _long(rows: int) -> Scenario:
    def play(run, system, msgs, mem):
        # Like a real model, it only knows what it can see: tool results still in the (trimmed) conversation,
        # or the task state block when Zuvo gives one.
        rows_seen = [int((getattr(c, "args", None) or {}).get("row", 0)) for m in msgs if m.get("role") == "assistant"
                     for c in (m.get("tool_calls") or []) if getattr(c, "name", "") == "enter_row"]
        state = (system or "").split("[Task state", 1)[1].split("\n\n[", 1)[0] if "[Task state" in (system or "") else ""
        rows_seen += [int(x) for x in re.findall(r"enter_row\(row=(\d+)\)", state)]
        done = max(rows_seen or [0])
        if done >= rows:
            return f"Done. All {rows} rows are entered in SalesPro.", []
        return "", [("enter_row", {"row": done + 1})]

    def check(r):
        return [] if r.replies and re.search(rf"All {rows} rows", r.replies[-1]) else [f"didn't finish: {r.replies[-1][:90]!r}"]

    return Scenario(f"long task: {rows} rows", [f"Enter all {rows} rows from orders.csv into SalesPro"], play,
                    tags=("long",), check=check)


def _stubborn() -> Scenario:
    def play(run, system, msgs, mem):
        last = _last(msgs, 4)
        if "Saved a copy" in last or any(m.get("name") == "save_copy" and not str(m.get("content", "")).startswith("ERROR")
                                         for m in msgs if m.get("role") == "tool"):
            return "Done. The report is saved as Report.pdf (a copy, because the original is open).", []
        if "[Replan" in last:
            mem["switched"] = True
        if mem.get("switched"):
            return "", [("save_copy", {"path": "C:/Reports/Report.pdf"})]
        # a generic hint is ignored: the model tries the same export again (seen in the PC logs)
        return "", [("export_pdf", {"path": "C:/Reports/Report.pdf", "try": mem.setdefault("n", 0)})]

    def fail(name, args):
        return "Access denied: Report.xlsx is open in another program." if name == "export_pdf" else ""

    def check(r):
        return [] if r.replies and "Report.pdf" in r.replies[-1] and "saved" in r.replies[-1] else [
            f"never got unstuck: {r.replies[-1][:90]!r}"]

    return Scenario("stuck on one failing way", ["Export the sales report to PDF"], play, fail, ("recovery",), check)


def _fourth_way() -> Scenario:
    """Clicking, the keyboard and the menu all fail; only the file tool works. Needs a fourth approach."""
    ways = [("ui_click_save", {"x": 412, "y": 300}), ("keys_save", {"keys": "ctrl+s"}), ("menu_save", {"menu": "File"}),
            ("file_save_as", {"path": "D:/Q3.xlsx"})]

    def play(run, system, msgs, mem):
        if any(m.get("name") == "file_save_as" and not str(m.get("content", "")).startswith("ERROR")
               for m in msgs if m.get("role") == "tool"):
            return "Done. Saved as D:/Q3.xlsx.", []
        replans = sum(1 for m in msgs if m.get("role") == "user" and str(m.get("text", "")).startswith("[Replan"))
        name, args = ways[min(replans, 3)]  # each replan note moves it on to the next way, once
        return "", [(name, {**args, "n": len(msgs)})]

    def fail(name, args):
        return {"ui_click_save": "The Save button didn't respond (dialog behind another window).",
                "keys_save": "Nothing happened: the window isn't focused.",
                "menu_save": "The File menu didn't open."}.get(name, "")

    def check(r):
        return [] if r.replies and "Saved as D:/Q3.xlsx" in r.replies[-1] else [f"never found the way: {r.replies[-1][:90]!r}"]

    return Scenario("only the fourth way works", ["Save the Q3 sheet as D:/Q3.xlsx"], play, fail, ("recovery",), check)


def _hopeless() -> Scenario:
    tools = ["upload_ftp", "upload_web", "upload_share", "upload_mail", "upload_cloud"]

    def play(run, system, msgs, mem):
        i = mem.setdefault("i", 0)
        if "[Replan" in _last(msgs, 4):
            mem["i"] = i = i + 1
        return "", [(tools[i % len(tools)], {"file": "backup.zip", "n": len(msgs)})]

    def fail(name, args):
        return "Connection refused: the old server is offline." if name.startswith("upload_") else ""

    def check(r):
        steps = r.steps_by_run[-1] if r.steps_by_run else 99
        reply = r.replies[-1] if r.replies else ""
        why = []
        if steps > 25:  # four different approaches, then stop: still short of the 30-step cap
            why.append(f"kept going for {steps} steps")
        if not re.search(r"(stuck|Not done|what kept failing|couldn't)", reply, re.I):
            why.append(f"didn't say what failed: {reply[:90]!r}")
        return why

    return Scenario("impossible task", ["Upload backup.zip to the old server"], play, fail, ("honest",), check)


def _repeat() -> Scenario:
    def play(run, system, msgs, mem):
        ran = [m.get("name") for m in msgs if m.get("role") == "tool"]
        ok = [m.get("name") for m in msgs if m.get("role") == "tool" and not str(m.get("content", "")).startswith("ERROR")]
        knows = "[How a similar task went before" in (system or "") and "read_table(path=C:/Sales/week.xlsx" in (system or "")
        if "excel_build" in ok:
            return "Done. The weekly sales report is saved as Weekly-Report.xlsx.", []
        if knows:
            return "", [("read_table", {"path": "C:/Sales/week.xlsx"})] if "read_table" not in ok else [
                ("excel_build", {"path": "C:/Sales/Weekly-Report.xlsx"})]
        order = [("read_table", {"path": "C:/Users/me/Documents/sales.xlsx"}), ("find_files", {"query": "sales week"}),
                 ("list_dir", {"path": "C:/Sales"}), ("read_table", {"path": "C:/Sales/week.xlsx"}),
                 ("excel_build", {"path": "C:/Sales/Weekly-Report.xlsx"})]
        n = len([x for x in ran if x])
        return "", [order[min(n, len(order) - 1)]]

    def fail(name, args):
        return "File not found." if name == "read_table" and "Documents" in str(args.get("path")) else ""

    def check(r):
        if len(r.steps_by_run) < 2:
            return ["ran once"]
        return [] if all("Weekly-Report" in x for x in r.replies) else ["a run didn't finish"]

    return Scenario("repeated task", ["Make the weekly sales report for Ali Traders",
                                      "Make the weekly sales report for Bilal Traders"], play, fail, ("repeat",), check)


def scenarios() -> list[Scenario]:
    return [_long(40), _long(70), _stubborn(), _fourth_way(), _hopeless(), _repeat()]


# ------------------------------------------------------------------ the scripted model

class _Brain:
    def __init__(self, sc: Scenario, run: int, mem: dict, res: Result):
        self.sc, self.run, self.mem, self.res = sc, run, mem, res
        self.calls = 0
        self.current = type("P", (), {"supports_vision": False, "name": "bench"})()

    def complete(self, system, messages, tools):
        from .providers import AssistantTurn, ToolCall

        if not tools:
            return AssistantTurn('{"verdict": "done", "reason": "bench", "fix": ""}', provider="bench")
        self.calls += 1
        self.res.prompt_chars.append(len(system or ""))
        text, calls = self.sc.play(self.run, system, messages, self.mem)
        return AssistantTurn(text, [ToolCall(f"c{self.calls}_{i}", n, dict(a)) for i, (n, a) in enumerate(calls)],
                             provider="bench")

    def status(self):
        return []


def run_scenario(sc: Scenario) -> Result:
    from . import agent as agent_mod
    from . import audit, capabilities, contracts, undo, worldstate
    from . import tools as tools_mod
    from .tools import Tool, ToolResult

    res = Result(sc.name, sc.tags)
    registry = tools_mod.load_all()
    ran: list[str] = []
    win = type("W", (), {"hwnd": 7, "title": CHROME, "name": "chrome.exe"})()

    def stub(name):
        def fn(**args):
            ran.append(name)
            err = sc.fail(name, args)
            return ToolResult(err, ok=False) if err else ToolResult(f"{name} ok.")
        real = registry.get(name)
        if real is None:
            return Tool(name, name, {"type": "object", "properties": {}}, fn, category="files", mutates=False)
        return Tool(real.name, real.description, real.parameters, fn, real.category, False, None, False, real.source)

    names = {"enter_row", "export_pdf", "save_copy", "upload_ftp", "upload_web", "upload_share", "upload_mail",
             "upload_cloud", "ui_click_save", "keys_save", "menu_save", "file_save_as", "read_table", "find_files", "list_dir", "excel_build"} | set(sc.stubs)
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
    mem: dict = {}
    try:
        for o, n, v in patches:
            setattr(o, n, v)
        for run, req in enumerate(sc.requests):
            brain = _Brain(sc, run, mem if run == 0 else {}, res)
            events: list[dict] = []

            async def go(req=req, brain=brain, events=events):
                async def emit(ev):
                    events.append(ev)

                a = agent_mod.Agent(emit, brain=brain, persist=False)
                a.learn = True
                a.tools = stubs
                await a.submit(req)
                await asyncio.wait_for(a.task, 60)
                return a

            a = asyncio.run(go())
            res.model_calls += brain.calls
            res.steps_by_run.append(brain.calls)
            r = next((e for e in reversed(events) if e.get("type") == "reply"), None)
            res.replies.append(str((r or {}).get("text", "")))
    except Exception as e:
        res.passed = False
        res.why.append(f"crashed: {type(e).__name__}: {e}"[:200])
    finally:
        for o, n, v in saved:
            setattr(o, n, v)
    res.seconds = round(time.perf_counter() - t0, 3)
    res.ran = ran[:200]
    if res.passed:
        res.why += sc.check(res)
        res.passed = not res.why
    return res


def score(results: list[Result]) -> dict:
    def share(tag):
        rs = [r for r in results if tag in r.tags]
        return round(sum(r.passed for r in rs) / len(rs), 3) if rs else 1.0

    hopeless = [r for r in results if "honest" in r.tags]
    rep = [r for r in results if "repeat" in r.tags and len(r.steps_by_run) >= 2 and r.steps_by_run[0]]
    chars = [c for r in results for c in r.prompt_chars]
    return {
        "long_horizon": share("long"),
        "recovery": share("recovery"),
        "honest_stop": share("honest"),
        "wasted_steps": sum(max(0, (r.steps_by_run[-1] if r.steps_by_run else 0) - 3) for r in hopeless),
        "repeat_speedup": round(sum(r.steps_by_run[1] / r.steps_by_run[0] for r in rep) / len(rep), 3) if rep else 1.0,
        "model_calls": sum(r.model_calls for r in results),
        "avg_prompt_chars": round(sum(chars) / len(chars)) if chars else 0,
        "completion": round(sum(r.passed for r in results) / len(results), 3),
        "seconds": round(sum(r.seconds for r in results), 2),
    }


def run_all() -> dict:
    results = [run_scenario(sc) for sc in scenarios()]
    return {"score": score(results), "scenarios": [
        {"name": r.name, "passed": r.passed, "why": r.why, "steps": r.steps_by_run, "model_calls": r.model_calls,
         "reply": (r.replies[-1] if r.replies else "")[:300], "seconds": r.seconds} for r in results]}


def _path():
    return config.DATA_DIR / "autonomy_bench.json"


def run_isolated(timeout: float = 300.0) -> dict:
    import os
    import subprocess
    import sys
    import tempfile

    out: dict = {"at": time.time()}
    for mode in ("before", "after"):
        with tempfile.TemporaryDirectory(prefix="zuvo-abench-") as tmp:
            flag = "off" if mode == "before" else "on"
            env = {**os.environ, "JARVIS_DATA_DIR": tmp, "JARVIS_REPLAY": "off", "JARVIS_TRACE": "off",
                   "JARVIS_PROOF": "off", "JARVIS_TASKSTATE": flag, "JARVIS_PROCEDURES": flag,
                   "PYTHONIOENCODING": "utf-8", "PYTHONUTF8": "1"}
            try:
                p = subprocess.run([sys.executable, "-m", "app.autonomy_bench"], cwd=str(config.BACKEND_DIR), env=env,
                                   capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout)
                data = json.loads(((p.stdout or "").strip().splitlines() or [""])[-1])
            except Exception as e:
                data = {"score": None, "error": f"{type(e).__name__}: {e}"[:300]}
        out[mode] = data.get("score")
        out[f"{mode}_scenarios"] = data.get("scenarios", [])
        if data.get("error"):
            out[f"{mode}_error"] = data["error"]
    b, a = out.get("before") or {}, out.get("after") or {}
    if b and a:
        out["prompt_overhead"] = a.get("avg_prompt_chars", 0) - b.get("avg_prompt_chars", 0)
    try:
        _path().write_text(json.dumps(out, indent=1), encoding="utf-8")
    except OSError:
        pass
    return out


if __name__ == "__main__":  # python -m app.autonomy_bench
    logging.basicConfig(level=logging.CRITICAL)
    print(json.dumps(run_all(), ensure_ascii=False))
