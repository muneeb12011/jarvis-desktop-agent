# Intelligence Phase 5 (alerts and dashboard): check on the PC

Tested in the cloud copy only (backend tests plus the HUD in a simulated browser). It is NOT VERIFIED ON REAL PC.
`start-jarvis.bat` rebuilds the HUD from `frontend/src`, so nothing extra needs building.

1. In `backend`, run: `venv\Scripts\python -m pytest -q tests\test_intel_alerts.py` and you should see 15 passed.
2. In `frontend\ui-test`, run: `node intel.test.js` and it should end with "ALL INTELLIGENCE UI CHECKS PASSED".
3. Start Zuvo and open **Settings**. An **Intelligence** section appears right after Connections and shows what is watched.
4. Add a feed there (for example `https://blog.python.org/feeds/posts/default`) and press **Check now** on it. Within a few seconds it shows "checked just now".
5. Choose **Normal and up**. Then add a page watch on a page that changes often (or wait for a GitHub event). An alert should pop up in the HUD, and on your phone if it's paired and the phone port is on.
6. Set quiet hours so they include the current time. A new alert should wait, then arrive as one "While it was quiet" message when the quiet hours end.
7. Press **Snooze all alerts 1 h** and then **Un-snooze**. Dismiss an event and it disappears from the list.
