# Deterministic record / replay (Phase 4)

Status: built and tested in the cloud copy. **NOT VERIFIED ON REAL PC.**

## What it does
Every request leaves an event log (`DATA_DIR\replay.db`, keyed by the same trace id as the Trace view):

| Event | What is kept |
|---|---|
| request | your words, attachments, the window in front when it mattered, the page's site |
| model | each AI answer: text and tool calls (provider, model) |
| check | the self-checker's answers |
| decision | each policy decision (tool, allow/approve/deny, rule, stop, the window the step saw) |
| confirm | each card and your answer |
| tool | each tool call's arguments, ok, result text (with contract tags) |
| contract | each action contract's evidence |
| reply | the final reply and status |

**Redaction:** every string goes through `security.redact` (API keys, tokens, passwords, your auth token), and
e-mail addresses become `[email:abc123]` (a short hash, so the same address stays the same), and phone-like
numbers become `[number]`. Texts are capped at 8,000 characters. Screenshots are never stored.

**Writing** happens on its own thread from a queue. A full queue drops events (counted) and a broken database is
counted and retried; neither can slow or break a request.

**Retention:** runs older than `JARVIS_REPLAY_DAYS` (7) or beyond `JARVIS_REPLAY_MB` (200 MB, oldest first) are
deleted at start-up (on the writer thread, so start-up isn't slowed) and every 200 writes.

## Replay
Trace view > a request > **Re-run with stubs**. The backend starts a child process with a throwaway data folder
(your `.env` and tool policy copied in) and runs the **real** agent loop, policy engine, scope gate and contract
bookkeeping again, with:
- the model replaced by the recorded answers,
- every tool replaced by a stub that returns the recorded result (nothing touches the desktop, files or the web),
- your recorded card answers,
- the window in front as each step recorded it,
- audit log, undo journal, proof mode and recording switched off.

The report says **Same** (identical tool calls, results and safety decisions) or lists the differences, e.g. a
decision that changed because a rule changed.

**Promote to regression test** writes `backend\tests\regressions\<name>.json` (events + expected sequence).
`tests/test_regressions.py` replays every file there on each test run. Two are included: the known problems 2
(Chrome page opened Edge/WhatsApp) and 3 (same message typed again, "done" for an unsent message).

**Export bundle** downloads a zip: `events.jsonl`, `trace.json` (spans, redacted), `replay-report.json`,
`manifest.json` (flags and SHA-256 of each file).

## Invariants
1. A replay never runs a real tool and never calls a model (tests check a real tool stays untouched).
2. Nothing is recorded while a replay runs (`SUSPENDED`), and the API replay runs in a separate process and data folder.
3. Recording never raises into the agent and never blocks it.
4. Redaction is deterministic, so a replay of a redacted log compares equal with itself.
5. `replay.py`, `replay.db`, `test_regressions.py` and `tests/regressions/*.json` are protected from Zuvo's tools.

## Limitations
- Requests that rehearsed in proof mode are replayed with proof mode off (the sandbox and independent checker
  process aren't replayed), so they show differences.
- Background jobs, teams and Talk mode record through the same agent, but only single requests can be re-run.
- The live time of each step isn't replayed (it runs as fast as it can).

## Flag and rollback
`JARVIS_REPLAY=on` (default) | `off` (nothing recorded; old logs can still be replayed). Rollback: delete
`backend\app\replay.py` and restore the changed files from `backend\logs\claude-z3-bundle.tgz`.

New dependencies: none (sqlite3 and zipfile are part of Python).
