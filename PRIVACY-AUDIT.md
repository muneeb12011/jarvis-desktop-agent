# Privacy audit, 2026-12-03

**Scope:**
- The public GitHub repository (default branch, commit 2cbdb6d).
- The published installer `Zuvo-Setup-4.0.0-beta.1.exe`, unpacked down to every file it installs:
  - the NSIS payload
  - `app.asar`
  - the bundled backend
  - the Windows version strings of every `.exe`
- The new code from this round.

**Not yet scanned:** the PC copy (`<Zuvo folder>`, offline right now). That includes its local build
output, logs and backups. See "Still to do on the PC".

## How it was checked

`tools/privacy_scan.py` (new) does the checks. It looks for:

- Names: the developer's name and accounts, given through `ZUVO_PRIVACY_TERMS`. With `--identity`, it also learns
  the PC's login, computer name and git name/email on the machine that runs it.
- E-mail addresses and phone numbers.
- Home-folder paths (`C:\Users\<name>`, `/home/<name>`).
- Real-looking API keys and private keys.
- Tailscale names.
- Picture and video metadata.
- Files that must never ship: `.env`, databases, logs, keys, `.pyc` files and runtime data folders.

It unpacks installers with 7-Zip and reads `app.asar` directly.

## What was found

| Where | What | Exposed publicly? |
|---|---|---|
| `LICENSE`, `installer/LICENSE.txt` | "Copyright (c) 2026 <your name>" | Yes, in the repo and the installer |
| `frontend/package.json` | `author` = your name; `appId` = `dev.<your name>.jarvis` | Yes |
| Installer, `Jarvis.exe`, uninstaller | Windows CompanyName and LegalCopyright = your name (taken from package.json) | Yes, visible in file Properties |
| `README.md` | "Built by <your name>" link | Yes |
| 6 backend files (comments, examples, a bench) | Your name in examples ("Done, <name>. I've opened Word") | Yes, also inside the installer |
| `frontend/src/index.html` | Your name as an input placeholder example | Yes, inside the installer |
| 17 test files | Your name, your full name, "<name> Web Studio", "<name>_CV_2026.pdf", `C:\Users\<name>`, a named employer in a memory test | Yes, in the repo |
| `backend/integrations.json` (shipped in the installer) | Your folder `D:\transfer`, and a note about what you personally asked for | Yes, inside the installer |
| PC checklists, `test_guard.py` | `<Zuvo folder>` | Yes, in the repo |
| `app-update.yml`, `hotpatch.py`, README links, package.json `publish` | GitHub account name in the update address | Yes |
| Git history | Your name as the author of every commit (with a GitHub no-reply e-mail) | Yes |

**Not found** (each checked, with nothing to report):
- No personal e-mail address and no real phone number in the repo or the installer. The numbers that appear are
  placeholders like `+92 300 1234567`.
- No API keys. The ones in tests are clearly fake.
- No `.env`, database, log, crash report, memory or trace file in the repo or the installer.
- No metadata in the README pictures. The MP4 only has encoder tags.
- No `.pyc` files with build paths in the installer.

## What was removed or replaced

This is `apply_privacy.py`, staged for the PC. It was dry-run on a copy of the GitHub code: 31 files changed, the
scanner then reports 0 findings, and the 323 tests in the changed test files pass.

- **Your name:**
  - In tests, examples and docs it becomes the made-up "Sam" ("Sam Carter", "Sam's Web Studio",
    "Sam_CV_2026.pdf", `C:\Users\Sam`).
  - The employer name in a memory test becomes "Northwind".
- **Author credit kept (your decision, 2026-12-03):** the licences, the package.json author and appId, the
  `.exe` properties and the README credit still name you as Zuvo's author. The scanner allows exactly these
  places, so the gate doesn't fail on them.
- **Folder paths:** `<Zuvo folder>` becomes `<Zuvo folder>` in docs, and `C:\Zuvo\...` in the guard
  test.
- **integrations:**
  - Installers now ship a clean `integrations.example.json`: no personal path, no personal notes, everything off.
  - Your own `backend/integrations.json` (your live settings) is not touched.

## Protection added (permanent)

- **Release gate:**
  - `frontend/privacy-gate.js` runs the scanner on the packed app during every installer build (electron-builder
    `afterPack`). Any finding stops the build. There is no switch to skip it, and a missing Python also stops the
    build.
  - `tools/make_patch.py` runs it on every hot patch before signing.
  - The rule is written into `LAUNCH.md`.
- **Every change:** `tests/test_privacy.py` scans the whole tracked source tree on each test run.
- **Crash reports and Sentry** (`backend/app/privacy.py`, `crashlog.py`):
  - Your home folder becomes `~`.
  - Your login, computer name, the name set in Settings, e-mail addresses and phone numbers are replaced.
  - Sentry gets `server_name = "zuvo"`, and no contexts, tags, breadcrumbs or local variables.
- **Exported traces:** scrubbed the same way.
- **Your own private words** go in `~/.zuvo/privacy-terms.txt`, outside the repo, so they are checked without
  ever being written into the code.

## What remains, and why

1. **The GitHub account name in the update address.** Updates are downloaded from that repository, so removing
   the name would break updates. To remove it, move the repository to a GitHub organisation (for example
   `zuvo-app`), then change `publish.owner` and `hotpatch.DEFAULT_URL`. GitHub redirects old addresses, so
   existing installs keep updating. The scanner prints this as a note, not a failure.
2. **Git history.** Every old commit still has your name as author and the old file contents. Removing it means
   rewriting the history and force-pushing. That can't be undone and breaks existing clones, so it's your call.
   Setting a different git `user.name` stops it for future commits.
3. **The published v4.0.0-beta.1 installer** on GitHub still contains everything in the table above. It goes away
   when a new clean build is published and the old download is deleted. Deleting it is a public step for you to
   take.
4. **City names** (Lahore, Karachi) stay in tests and examples. They are generic examples for Zuvo's Urdu and
   Pakistan features, and the job-fit code uses them to match locations. They aren't your address.
5. **Your own data on the PC** stays where it is: `.env`, `memory.db`, logs, `integrations.json`, saved jobs.
   That's your data, not developer identity. The build never includes it: the build filter leaves it out, and the
   gate would stop a build that did.

## Still to do on the PC (it's offline)

1. Copy the staged files, then run `python apply_privacy.py` and `python tools/privacy_scan.py --identity`.
2. Scan the PC's build output (`frontend/release`) and `frontend/dist`.
3. Check the `backend/logs/claude-*-backup.tgz` files. These are local backups: they may hold older code with
   your name, and they are never shipped.
4. Build once to confirm that the gate passes a clean build. A clean build has not been verified yet.
