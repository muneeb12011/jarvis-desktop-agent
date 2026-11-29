# Phases 3, 4 and 5: PC checklist

Everything below is NOT VERIFIED ON REAL PC yet. Restart Zuvo first (start-jarvis.bat) so the HUD is rebuilt.
The Trace view (click a request, then a step) shows each check as `contract` / `contract_status` / `evidence`.

## Phase 3: action contracts

1. Open Notepad, then say "type hello world in Notepad". Expected: it types it, and the Trace step for type_text
   shows `contract_status: met` (evidence `uia`).
2. Same, then "save it" (Ctrl+S) on a file that already has a name. Expected: `save` met (the * in the title goes away).
3. "Write 'total 42' to a file called check.txt". Expected: done, contract `write_file` met (evidence `fs`).
4. "Move check.txt to my Desktop". Expected: done, `move_file` met.
5. LinkedIn (or WhatsApp Web) chat open in Chrome: "message <a friend or yourself> test one". Approve the card.
   Expected: sent once; the step shows `send_message` met if the box emptied, or "not proven" if the app hides its box.
6. Straight after: "send test one to them" (without the word "again"). Expected: refused, "already sent ...";
   nothing typed. Then "send test one again". Expected: it asks with the card and sends.
7. Make a send fail on purpose: open a chat where you can't type (e.g. a closed group), ask Zuvo to send
   something there. Expected: the reply says it is not done ("Not done, checked in code" or "I stopped"), never "sent".
8. "Open example.com". Expected: Chrome opens it; `open_url` met (evidence `browser`).
9. Optional rollback: `JARVIS_CONTRACTS=off` in backend\.env, restart, repeat step 1: no contract in the Trace step.
   Remove the line afterwards.

## Phase 4: record / replay

10. After step 1, open the Trace view, click that request, press **Re-run with stubs**. Expected: within a few
    seconds "Same result: N tool steps and M safety decisions match the recording", and nothing on your screen moves.
11. Press **Promote to regression test**. Expected: "Saved as regression test ...". The file appears in
    `backend\tests\regressions\`. Then run `python -m pytest tests/test_regressions.py` in `backend`: it passes.
12. Press **Export bundle**. Expected: a zip downloads with events.jsonl, trace.json, replay-report.json,
    manifest.json. Open events.jsonl: e-mail addresses show as `[email:...]` and no API key is visible.
13. Check `backend\replay.db` exists and that starting Zuvo is not slower than before.
14. Optional rollback: `JARVIS_REPLAY=off`, restart, do a request: Re-run says nothing was recorded. Remove the line afterwards.

## Phase 5: resilience score

15. Receipts > Speed & benchmark > **Run the fault test**. Expected: a few seconds, then "Resilience 100%"
    (39 runs, 13 kinds of fault). Tell me the score and any run listed under it.
16. While it runs, use the PC normally. Expected: nothing on screen is clicked or typed (it only uses stubs).

## Tests on the PC (optional)
17. In `backend`: `python -m pytest -q`. Expected (cloud result): 1,432 passed, 5 skipped. Known: 2
    `tests/test_languages.py` tests fail on your PC only because they read your own `backend\.env` voice settings.
