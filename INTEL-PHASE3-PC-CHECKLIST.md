# Intelligence Phase 3 (GitHub): check on the PC

Tested in the cloud copy against a fake GitHub only. It is NOT VERIFIED ON REAL PC or against real GitHub.

1. In `backend`, run: `venv\Scripts\python -m pytest -q tests\test_intel_github.py tests\test_intel_foundation.py` and you should see 48 passed.
2. Start Zuvo. In Settings > Connections > GitHub, put one or two of your repos in **Repos to watch** and press Connect/Save.
   Your token needs Actions read and Deployments read for CI and deployments.
3. Open `http://127.0.0.1:8000/api/intel/status` with your Zuvo token header (or ask Claude to check it). It should list
   `github:repo/<your repo>` with `last_ok` set and no `last_error`.
4. Open an issue in a watched repo from another account (or ask someone), wait about 5 minutes, then check
   `/api/intel/events`. The issue should be there once.
5. Ask Zuvo: "why did the last CI run on <repo> fail?" It should use `github_runs` and `github_run_failure` and must not change anything.
