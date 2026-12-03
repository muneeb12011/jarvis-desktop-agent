# What big software has, and what Zuvo has (checked 2026-12-03)

The list below compares Zuvo with what established desktop apps ship. Each item was checked in the code.

## Already in Zuvo
- **Updates:**
  - auto-update from GitHub releases
  - signed hot patches, with a backup and automatic restore if one fails
- **Safety:**
  - approvals, the policy engine, lockdown, a tamper-evident action log, undo
  - prompt-injection defence
- **Privacy:**
  - the release gate (`privacy_scan.py`)
  - scrubbed crash logs; Sentry only when you set it up, and off by default
  - a key vault for API keys
- **Reliability:**
  - backend watchdog, HUD reload, supervised tasks
  - log rotation with secrets redacted
  - one copy of the app at a time
  - Settings > Check everything
- **Product:**
  - first-run wizard
  - English and Urdu
  - licence and privacy documents
  - phone companion with notifications
  - accessibility labels on the HUD controls
- **Security:** API token on every request; phone limits and rate limits.

## Missing before, added now
- **Backups:** one a day automatically, the newest 7 kept, and "back up now" (`datacare.py`). Before this, a damaged
  disk or a bad update could lose every memory, skill and rule.
- **Restore:** it runs at the next start, and what is there now is backed up first, so a restore can be undone.
- **Download my data:** a zip with a README explaining every file.
- **Erase my data:** only by typing "ERASE MY DATA" (API or Settings), never something the AI can do. It runs at
  the next start.
- **Support report:** versions, platform, checks and recent logs, with personal details scrubbed and no databases.
  Nothing is uploaded.
- **Damaged databases heal** (`dbheal.py`). The damaged copy is kept aside.
- **Background tasks survive restarts, are never done twice, and have an emergency stop** (BACKGROUND-ENGINE.md).
- **Automatic tests on GitHub** (`.github/workflows/ci.yml`): the test suite on Windows and the privacy gate, on
  every push. It hasn't run yet; the first run may need small Windows setup fixes.

Keys, passwords, phone pairings and the browser profile are never in a backup or export.

## Still missing (your call or later)
- **A code-signing certificate.** Windows shows "unknown publisher" until the installer is signed. It costs money,
  and you said you can't buy one now.
- **Installers for macOS and Linux** (PLATFORM.md).
- **A Settings page for Data.** Backups and the rest work by asking Zuvo ("back up my data", "make a support
  report") and through the API. Buttons in Settings would be the next step.
- **Database versions.** The stores add missing columns when they start, which works, but there are no numbered
  migrations.
- **A full screen-reader check of the HUD.**

## Tested (cloud, Linux)
- `tests/test_datacare.py`: 9 pass. They cover:
  - backup contents, with no keys
  - restore at the next start
  - a zip with a "../" path is refused
  - erase needs the exact words
  - cancel, pruning, export
  - a scrubbed support report
  - restore always asks
- Full suite: 1,942 pass. 7 fail, the same 7 that need Windows or Office and always fail in the cloud.
- One outreach test failed once around midnight and passed on every rerun. It looks time-of-day dependent and has
  been noted.

## Install
Last, after the background and hardening folders. `main.py` and `tools/automation.py` here are the newest versions.
Check the PC's `toolsets.py` against `toolsets.py.orig`. Put `.github/` in the repository root.
