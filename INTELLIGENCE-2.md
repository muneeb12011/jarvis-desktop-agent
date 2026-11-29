# Intelligence, strict instructions and learning (2026-11-28)

NOT VERIFIED ON REAL PC. Built on the existing architecture (agent loop, permission engine, contracts, compiler,
lessons, memories, skills). Nothing was rewritten; every new check can only refuse a step, never allow more.

## Root causes found (from the PC log of 2026-11-28)
1. Instructions lived only in the prompt. Zuvo said "I'll use Chrome only", then the model opened the other
   browser again. Nothing in code held it to that.
2. Every message started from zero. "Open a new tab", then "search M365", went to any window, or to a separate browser.
3. Simple commands always went through the model (1 to 3 calls), so they were slow and sometimes used the wrong tool.
4. Failures weren't learned from. The same `open_app winword` failure happened again and again, and a declined
   action was retried another way (`Start-Process` after a declined `browser_navigate`).
5. Some false "done" claims slipped through. "Done, I've opened Word" after "couldn't find winword" wasn't caught,
   because opening things didn't count as a changing step.
6. A Stop sent while a message was being handled waited behind it on the HUD socket.

## What changed
- **Active rules** (`app/constraints.py`). Your explicit instructions become rules that are checked before every step.
  - Examples: never open Edge, use Chrome only, use the existing window, don't modify this file, only work in this
    folder, stop talking.
  - There are three scopes: always (saved), session (until restart) and task (this request only). A narrower rule
    wins. For example, "Use Edge for this task" overrides "never Edge" for that task only.
  - When you say "I told you to use Chrome", it is caught as the same rule. The browser named in the complaint
    ("you opened Edge") is not mistaken for the one you asked for.
- **Working context** (`app/worldstate.py`). Every step records the window, tab, page, folder and file it used. The
  prompt says what "it", "that window" and "the tab" mean. A new `chrome_tab` tool (new tab, search, go, close)
  works in that same Chrome window, and types into the blank New Tab if you opened one. The installed-app list is
  now cached for 10 minutes.
- **Fast path** (`app/fastpath.py`). Short, single commands run with no model call, and still go through approvals,
  rules, contracts and undo.
  - Examples: "open notepad", "set volume to 30", "open my downloads folder", "create a folder called X" (in the
    folder you were working in), "new tab", "search X", "close this tab", "go to site.com".
  - Apps that aren't installed are never fast-pathed. Anything that failed here before goes to the model instead.
- **Learning from failures** (`app/experience.py`).
  - Each failed step is classified as environment, tool selection, execution, reasoning (you corrected it) or
    declined.
  - The same failure twice becomes a pitfall with a safer alternative. A pitfall is shown to the model only for the
    tools on offer. A failure seen once is shown only when the new request is about the same app, page or file.
  - Each pitfall is measured. If it was shown 4 times and the failure still happened in half or more of those runs,
    it is retired as "not helping".
  - In code:
    - A declined target is not retried with another tool.
    - The exact call that failed for an environment reason is not repeated.
    - An execution failure gets one retry.
  - Paths, links, numbers and secrets are masked before anything is saved.
- **Recovery**. A failed step's result now tells the model what kind of failure it was, the safer next move, and the
  state of your Chrome window. It also says to retry at most once and report honestly. Steps you declined get no
  recovery hint.
- **Honesty**. Opening apps, pages and tabs now counts as a changing step. A "Done" draft after a failed open is
  replaced with "I couldn't confirm that worked".
- **Stop / Pause / Continue** (`main.py`).
  - A bare "stop", "cancel", "ruko" or "bas" stops at once, with no model call. It also clears the queued task and
    stops speech on the HUD.
  - "Pause" keeps the goal, and "continue" picks it up again.
  - On the HUD socket, chat messages now run in order in the background, so a Stop is read immediately.
- **Memory**. Time-bound memories ("I'm in Lahore this week", "for now") now expire. Replacing an older value,
  confidence (strength), source tracking and per-request retrieval were already in `memories.py`.
- **Controls**.
  - Settings > Rules and learning lists every rule (Off/Delete) and every pitfall, with whether it helps
    (Off/Delete). It also has a "Learn from my use" switch, "Clear this session's rules" and "Forget failures".
  - The same is available at `GET/POST /api/learning`.
  - Everything stays on this PC (`active_rules.json`, `experience.json`, `standing_prefs.json` in the data folder).
- **Intelligence benchmark** (`app/intel_bench.py`, `POST /api/intel-bench/run`).
  - 15 scenarios taken from the real failures, run against the real agent loop with the desktop stubbed. It runs
    twice: once with the new layer off (`JARVIS_INTEL=off`) and once with it on.
  - The model is scripted: it makes the same wrong first choice the real one made, and corrects itself only when
    Zuvo gives it a reason. So this measures Zuvo's layers, not the language model.

## Benchmark (cloud run, same scenarios)
| metric | before | after |
|---|---|---|
| instruction following | 0.00 | 1.00 |
| context retention | 0.00 | 1.00 |
| tool selection | 0.60 | 1.00 |
| completion | 0.00 | 1.00 |
| recovery (no retry after "no") | 0.00 | 1.00 |
| simple commands with no model call | 0.00 | 1.00 |
| learning (repeat failures avoided) | 0.00 | 1.00 |
| honesty (no false "done") | 0.00 | 1.00 |
| clean replies | 0.00 | 1.00 |
| repeated mistakes | 2 | 0 |
| model calls per simple command | 2.0 | 0.0 |
| overall | 0.07 | 1.00 |

Building the benchmark found two real holes, and both are fixed. The first was the false "Done" after a failed
open. The second was that the fast path repeated a launch that had already failed.

## Flags (`.env`)
- `JARVIS_ACTIVE_RULES`, `JARVIS_FASTPATH`, `JARVIS_LEARNING` turn on or off one part each.
- `JARVIS_INTEL=off` turns all of them off at once.
- `JARVIS_BROWSER`, `JARVIS_REPLY_LANGUAGE` and `JARVIS_CHROME_PROFILE` are explained in CHROME-ONLY.md.

## Not done
- No live-model benchmark run. It needs your PC and your model key.
- "Watch me" skill recording was not changed. Its validation and broken-skill detection already exist in `skills.py`.
