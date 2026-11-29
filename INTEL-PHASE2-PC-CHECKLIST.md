# Intelligence Phase 2: check on the PC

Everything below was tested in the cloud copy only. It is NOT VERIFIED ON REAL PC.

1. `start-jarvis.bat`. Zuvo starts as before. The backend log has no error mentioning "intelligence monitor".
2. Settings > Connections: every connection you had still shows connected and still works (try one GitHub or Gmail request).
3. In `backend`, run: `venv\Scripts\python -m pytest -q tests\test_intel_foundation.py` and you should see 31 passed.
4. Optional, the full suite: `venv\Scripts\python -m pytest -q`. The only failures should be ones that failed before.
5. A file `events.db` appears in the data folder. It stays empty until Phase 3 adds GitHub watching.
