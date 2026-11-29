# Intelligence Phases 6 to 8: check on the PC

These were tested in the cloud copy only: backend tests, the HUD and the phone app in a simulated browser, and the benchmark. They are NOT VERIFIED ON REAL PC. `start-jarvis.bat` rebuilds the HUD; the phone app's `app.js` is already built.

1. **Run the tests.** In `backend`, run `venv\Scripts\python -m pytest -q tests\test_intel_comms.py tests\test_intel_alerts.py`. You should see 37 passed.
2. **Run the UI checks.** In `frontend\ui-test`, run `node intel.test.js` and `node phoneapp.test.js`. Both should end with "ALL ... PASSED".
3. **Run the benchmark.** In `backend`, run `venv\Scripts\python -m evals.intel_bench --quick`. It prints a few lines and writes `logs\intel_bench.json`.
4. **Gmail.** If Google is connected, Settings > Intelligence lists **Gmail inbox** and **Calendar: meetings starting soon**. Send yourself a starred mail from another account. It appears within about 2 minutes.
5. **Meeting suggestion.** From another account, email yourself "Can we meet tomorrow at 3pm?". The email needs to be Important, or choose **Normal and up**.
   - A suggestion appears at the top of Settings > Intelligence.
   - **Approve** on the reply saves a Gmail **draft**. Check Gmail > Drafts; it is not sent.
   - Try a time when you're busy as well. You should get a "Calendar clash" alert and a draft that offers another time.
6. **Slack.** In Settings > Connections > Slack, add a channel under **Channels to watch** (the app must be in that channel). Then @mention the app there. A High event appears.
7. **Discord (optional).** Add a bot token and a channel id, and switch on Message Content Intent for the bot. Then @mention the bot.
8. **CI failure.** If a watched GitHub repo has a failed run, its event shows the error line and "What failed". **Approve** on "Find the cause" starts a background job. It should ask you before changing any file.
9. **Phone.** Open the phone app and go to the **Tasks** tab. The Alerts card shows the same events and suggestions. Approve or Reject works from there. Lock Zuvo and try Approve again: it should be refused.
