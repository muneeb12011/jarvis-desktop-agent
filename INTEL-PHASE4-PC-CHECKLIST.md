# Intelligence Phase 4 (feeds and pages): check on the PC

Tested in the cloud copy against fake sites only. It is NOT VERIFIED ON REAL PC or on real websites.

1. In `backend`, run: `venv\Scripts\python -m pytest -q tests\test_intel_watches.py tests\test_intel_github.py tests\test_intel_foundation.py` and you should see 61 passed.
2. Start Zuvo and say: "watch the feed https://blog.python.org/feeds/posts/default for security". Approve the card.
3. Say: "list my watches". It should show #1 with "last checked" after a minute or so, and no problem.
4. Say: "watch the page https://example.com and tell me when it says Hello". Approve. Then say "stop watching #2".
5. After a new post appears on a watched feed (you can wait or use a busy feed), say "what's new on my feeds?". It should use recent_intel_events.
