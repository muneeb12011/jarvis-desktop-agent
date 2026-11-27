"""
Run the checks against the brain you have set up:

    cd backend
    venv\\Scripts\\python.exe -m evals.run
    venv\\Scripts\\python.exe -m evals.run --only move_one_file,rename_only --repeat 3

Each task runs in its own temporary folder, through the real agent loop, with your configured model. It only
uses file tools inside that folder (anything else is refused and counted against the run). It does cost a few
model calls per task. A report is saved under %APPDATA%\\Jarvis\\logs.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import statistics
import time

from . import runner
from .tasks import ALL_TASKS, TASKS


def _browser_ok() -> bool:
    try:
        import playwright  # noqa: F401
    except ImportError:
        return False
    return True


def _bench_setup(scratch) -> None:
    """The benchmark's rehearsals, proofs and compiled scripts live in the scratch folder, and every task goes
    through the whole proof-of-work loop."""
    from app import compiler, config, proofs, shadow_browser, undo

    from . import formsite

    os.environ["JARVIS_REHEARSAL_DIR"] = str(scratch / "rehearsals")
    (scratch / "proofs").mkdir(exist_ok=True)
    proofs._dir = lambda: scratch / "proofs"
    compiler._db_path = lambda: scratch / "compiler.db"
    undo.UNDO_DIR = scratch / "undo"
    shadow_browser.profile_dir = lambda: scratch / "browser-profile"  # never your real Jarvis browser profile
    config.PROOF_MODE = "always"
    config.COMPILER = "on"
    formsite.start()


async def main_async(args: argparse.Namespace) -> int:
    import tempfile
    from pathlib import Path

    from app import config, db, leads, memory
    from app.providers import Brain

    # The runs go in throwaway databases, so your real memory and action log are never touched or filled with test runs.
    scratch = Path(tempfile.mkdtemp(prefix="jarvis-eval-db-"))
    db.DB_PATH = scratch / "agent_log.db"
    memory.DB_PATH = scratch / "memory.db"
    leads.DB_PATH = scratch / "leads.db"  # comment tasks save posts and drafts: never into your real leads

    if args.bench:
        _bench_setup(scratch)
    brain = Brain()
    if not any(b["configured"] for b in brain.status()):
        print("No AI model is set up. Add a key in Settings > Brain (or run Ollama), then try again.")
        return 2
    print("Models:")
    for b in brain.status():
        state = "not set up"
        if b["configured"]:
            state = f"unavailable for {int(b['benched_for'])}s" if b["benched_for"] else "ready"
        print(f"  {b['label']:<12} {b['model']:<28} {state}")
    ok, detail, secs = await runner.ping(brain)
    if not ok:
        print(f"\nThe model did not answer ({secs:.0f}s): {detail}")
        print(
            "Fix that first (a rate limit or quota is the usual cause: add a key for another provider in Settings > Brain), then run again."
        )
        return 3
    print(f"Model check: {detail} answered in {secs:.1f}s\n")
    wanted = set(args.only.split(",")) if args.only else None
    pool = ALL_TASKS if args.bench else TASKS
    tasks = [t for t in pool if not wanted or t.name in wanted]
    skipped = 0
    if args.bench and not _browser_ok():
        skipped = sum(t.needs == "browser" for t in tasks)
        tasks = [t for t in tasks if t.needs != "browser"]
        if skipped:
            print(f"Skipping {skipped} form task(s): the shadow browser needs Playwright (pip install playwright).")
    if not tasks:
        print("No task matches --only. Names:", ", ".join(t.name for t in TASKS))
        return 2

    results = []
    for round_no in range(args.repeat):
        for task in tasks:
            if results and args.pace:
                await asyncio.sleep(args.pace)  # free-tier models allow only a few requests a minute
            print(f"- {task.name}" + (f" (round {round_no + 1})" if args.repeat > 1 else ""), flush=True)
            out = await runner.run_task(task, brain, keep=args.keep, learn=args.bench)
            out.group = task.group  # type: ignore[attr-defined]
            results.append(out)
            mark = "PASS" if out.passed else "FAIL"
            print(
                f"  {mark}  {out.seconds:.1f}s on {out.model or '?'}, {out.model_calls} model call(s), tools: {', '.join(out.tools) or 'none'}"
                + ("  SLOW" if out.slow else "")
            )
            for p in out.problems:
                print(f"    - {p}")
            if out.timing:
                print(f"    {out.timing}")
            if not out.passed:
                for line in out.log:
                    print(f"      {line[:300]}")
                print(f"      reply: {out.reply[:300]!r}")

    passed = sum(r.passed for r in results)
    secs = [r.seconds for r in results]
    scope = sum(any(p.startswith(("unexpected", "used tools", "tried")) for p in r.problems) for r in results)
    print("\n=== summary ===")
    print(f"passed {passed}/{len(results)}; ran extra or unasked work in {scope}; slow {sum(r.slow for r in results)}")
    print(f"time per task: median {statistics.median(secs):.1f}s, slowest {max(secs):.1f}s")
    report = config.DATA_DIR / "logs" / f"evals-{time.strftime('%Y%m%d-%H%M%S')}.json"
    report.parent.mkdir(parents=True, exist_ok=True)
    report.write_text(json.dumps([r.__dict__ for r in results], indent=2), encoding="utf-8")
    print(f"report: {report}")
    if args.bench:
        from pathlib import Path as _P

        from app import bench

        model = next((r.model for r in results if r.model), "")
        rid = bench.record([{**r.__dict__} for r in results], model=model, label=args.label, skipped=skipped, path=_P(os.environ.get("JARVIS_BENCH_DB") or bench.db_path()))
        compiled = sum(r.route == "compiled" for r in results)
        print(f"benchmark run #{rid} saved; {compiled} task(s) ran as compiled scripts")
    return 0 if passed == len(results) else 1


def main() -> None:
    ap = argparse.ArgumentParser(description="Check that Jarvis does exactly what he is told, and how fast.")
    ap.add_argument("--only", help="comma-separated task names")
    ap.add_argument("--repeat", type=int, default=1, help="run each task this many times (models vary)")
    ap.add_argument(
        "--pace", type=float, default=0.0, help="seconds to wait between tasks (try 12 on a free Gemini key)"
    )
    ap.add_argument("--keep", action="store_true", help="keep each task's temporary folder to look at")
    ap.add_argument("--bench", action="store_true", help="the full benchmark: every task, through rehearse/check/commit, saved for the Speed page")
    ap.add_argument("--label", default="", help="a label for this benchmark run (nightly runs use 'nightly')")
    try:
        raise SystemExit(asyncio.run(main_async(ap.parse_args())))
    except KeyboardInterrupt:
        print("\nStopped.")
        raise SystemExit(130) from None


if __name__ == "__main__":
    main()
