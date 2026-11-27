# Phase 1 (request traces) — test it on your PC

Everything below was only tested in a cloud copy (Linux). **NOT VERIFIED ON REAL PC.** Please go through it and
tell me which numbers passed and which didn't (a screenshot of the Trace view helps).

## Setup

1. Close Jarvis completely (tray icon > Quit), then run `start-jarvis.bat`.
   **Expect:** it starts as fast as before. `start-jarvis.bat` rebuilds the HUD, so the new Trace view is included.
2. Open `backend\logs\hud.log`.
   **Expect:** no TypeScript errors.
3. Run the tests: open a terminal in `D:\transfer\screen-agent\backend` and run
   `venv\Scripts\python -m pytest -q tests\test_tracing.py tests\test_contract.py`
   **Expect:** `58 passed` (the cloud copy got 58 passed, 0 failed). Then the full suite,
   `venv\Scripts\python -m pytest -q`. **Expect:** the cloud copy got 1095 passed, 5 skipped. Your PC may skip or
   fail a different handful of Windows-specific tests than before; tell me any failure by name.

## The Trace view

4. In the HUD header, find the new **Trace** button (a pulse-line icon, left of Receipts). Click it.
   **Expect:** a "Trace" sheet. It may say "No traces yet".
5. Type a request that uses a tool, e.g. `what's the weather in Lahore` or `list the files in my Downloads`.
   Open Trace again (or press Refresh).
   **Expect:** a row with your request as its title, `ok`, a total time, the number of steps and either an
   estimated cost like `$0.0012 est.` or `cost unknown` (for a model that isn't in the price table).
6. Click that row.
   **Expect:** a list of steps in order: `request`, `think (step 1)` with the provider underneath (e.g. `gemini`),
   the tool (e.g. `web_search`), another `think`, each with its time in ms or s, and a bar showing when it ran.
7. Click **Next step** a few times, then **Replay**.
   **Expect:** one step at a time is highlighted with its details (provider, model, tokens in/out, cost, the tool's
   arguments with anything private shown as `[N chars]`). Replay steps through on its own; Pause stops it.
8. Click **Export JSON**.
   **Expect:** "Saved to C:\Users\<you>\Downloads\jarvis-trace-xxxxxxxx-<time>.json". Open the file in Notepad: it
   has `"format": "jarvis-trace"`, your steps, and a `sha256` line.

## Voice joins one trace

9. Press the mic (or say the wake word) and ask something short, e.g. "what time is it". Let it answer out loud.
   Open Trace, click the newest row.
   **Expect:** source `voice`, and the steps start with **Speech to text** and end with **Speech** (text to speech),
   in the same trace as the `request` and `think` steps.
10. Turn on Talk mode and say a sentence. Open Trace.
    **Expect:** a `talk turn` row with Speech to text, a streamed model call and one Speech step per sentence.
11. Leave the wake word listening for a few minutes while people talk or the TV plays (don't say the wake word).
    **Expect:** **no** new rows appear for that background speech.

## Failures and alerts

12. Ask for something that fails, e.g. `open the file C:\does\not\exist.txt`. Open Trace and press
    **Failures only**.
    **Expect:** that request is listed (red outcome or "1 failed"), the others are hidden. Inside it, Failures only
    shows just the failed step with its error class (e.g. `NotFound`).
13. Ask for something that needs approval (e.g. `close Notepad` with Notepad open) and press **No**.
    **Expect:** the step shows as `cancelled` / `Declined` and a "Your approval" step under it with the time you
    took. It is *not* counted as a failure.
14. Repeat step 12 three times within 10 minutes.
    **Expect:** a chat notice like "read_file keeps failing (NotFound)", a red number on the Trace button, and the
    alert at the top of the Trace list. **Mark seen** clears the number.
15. (Optional, provider flapping) Disconnect Wi-Fi for ~10 seconds and reconnect, a few times, while asking short
    questions. **Expect:** possibly a "<provider> is unreliable right now" alert. It's fine if it doesn't trigger;
    tell me what you saw.

## Proof cards join the trace

16. Ask `tidy my Downloads folder, rehearse it first`, then approve the proof card.
    **Expect:** in that request's trace: tool steps marked **Rehearsal**, a **Check** step ("independent check" with
    "checker process (files)" inside), and after you approve, an **Apply** step (`apply proof`) at the end, even
    though you approved later.

## Crash safety, off switch, privacy

17. Start a long request (e.g. `research the top 5 laptops under 1500 dollars`) and, while it runs, kill the
    backend: Task Manager > end the `python.exe` that runs Jarvis (or close the backend window). Start Jarvis again.
    **Expect:** Jarvis starts normally. In Trace, that request shows `interrupted`, and the step that was running
    shows `interrupted` / `ProcessEnded`.
18. Settings > **Request traces** > **Off**. Ask something. Open Trace.
    **Expect:** "Request traces are off". Turn it back **On**; new requests show again.
19. Ask something containing a fake secret, e.g. `remember my test password is Banana123 and mail test@example.com`.
    Export that trace (step 8) and search the file for `Banana123` and `test@example.com`.
    **Expect:** neither appears (you'll see `[redacted]` and `[email]`).
20. Check the size: `backend\traces.db` (or `%APPDATA%\Jarvis\traces.db` for the installed app).
    **Expect:** small (kilobytes to a few MB). It never grows past 64 MB; traces older than 7 days are deleted.

## If something goes wrong

- Turn it off: Settings > Request traces > Off, or add `JARVIS_TRACE=off` to `backend\.env`. Jarvis works exactly
  as before with it off.
- `traces.db` can be deleted at any time while Jarvis is closed.
- The files as they were before this change are in `backend\logs\claude-obs-bundle.tgz`.
