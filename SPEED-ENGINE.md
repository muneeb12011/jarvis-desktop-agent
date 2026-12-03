# Speed and token engine

Zuvo uses a cheap, fast model for routine steps and keeps your main model for the hard ones. Big jobs get a short
plan, and screens are read as text whenever text is enough.

## What it does

| Part | File | What it does |
|---|---|---|
| Model tiers | `backend/app/router.py` | Before each step, `StepPolicy.tier` sends routine steps such as "click Save" or "open the file" to the **fast** model. Some steps go to the **strong** model: code work, reading values from a picture, fixing a failed step, and fixing after a self-check. If the fast model starts writing a long message, a document or code, its answer is thrown away and the strong model writes it (`escalate`). |
| Planner | `router.make_plan` | Big multi-part requests get a short plan from the fast model. The plan is written while step 1 already runs, so it costs no waiting. Steps marked `[together]` run at the same time. |
| No-model steps | `agent._run_compiled`, `sales/playbooks.route` | Saved jobs ("run daily orders"), learned shortcuts and entry templates replay with no model call. |
| Text-first screens | `backend/app/screentext.py` | Controls are read through Windows UI Automation (UIA). A screenshot is sent only when it's needed: a visual question, a failed step, too few named controls, or every 4th look. |
| Parallel steps | `Tool.parallel_safe`, `agent._can_run_together` | File builders (Excel, Word, PDF, reports) writing to different files run together. |
| Prompt caching | `providers.py` | Anthropic uses cache_control. Gemini and OpenAI cache automatically. Cached tokens are counted for every provider. |
| Meter | `backend/app/meter.py`, `frontend/src/office-ui.ts` | A live pill in the top bar shows tokens, seconds, cost and tier. Today's totals are under Settings > Office & sales. History is kept in `DATA_DIR/meter.json` for 30 days. |

## Settings (Settings > Office & sales > Speed and cost)

- **Smart model routing** (`speed_router`, env `JARVIS_ROUTER`). When it's off, every step uses your Brain model.
- **Read screens as text** (`text_first`, env `JARVIS_TEXT_FIRST`).
- **Fast model** (`fast_model`). Leave it empty for automatic: gemini-2.5-flash-lite, claude-haiku-4-5, gpt-4.1-mini, and so on. You can also use `provider:model`.
- **Strong model** (`strong_model`). Leave it empty to use your Brain model. It can be on another provider, for example `anthropic:claude-sonnet-5-5`.

A picked model lives for one call only. If a picked model fails (404 or 400), it is never tried again, and the
configured model answers instead.

Tests: `backend/tests/test_speed_engine.py`, `frontend/ui-test/office.test.js`.
