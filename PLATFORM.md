# Zuvo on Windows, macOS and Linux: what was actually tested

This file only says something works if it was run. "Not tested" means exactly that.

## What changed (2026-12-03)

- **`backend/app/platforms.py`** probes the computer:
  - the OS and version
  - the desktop session: Windows, macOS, X11, Wayland or none
  - admin rights, CPUs, RAM and GPU
  - Chrome, the shell, and helpers: git, ffmpeg, 7z, tesseract, node, ollama
- **Tools that can't work on a computer are handled there, not left to crash:**
  - They are hidden from the model, so it never plans with them.
  - A call to one anyway is refused with a plain reason.
  - The prompt gets one line saying what the computer is and what is off there.
  - On a normal Windows desktop nothing changes.
- **The terminal on macOS and Linux:** `run_powershell` runs bash (or sh) there, and its description tells the
  model to write bash.
  - It keeps the same tool name on purpose, so every existing safety layer still applies to it unchanged: the
    policy engine, the guard, undo, capabilities and lockdown.
  - It follows POSIX rules as strict as the PowerShell ones:
    - Read-only commands run.
    - Anything that changes something asks.
    - `sudo`, `rm -r`, `curl | sh`, `dd of=`, `git push --force`, and anything touching `.ssh`, `.env` or the
      keychain always ask, even in "work without asking".
- **Zuvo's own Chrome on macOS and Linux:**
  - Chrome is found on macOS, and Chrome or Chromium on Linux. `JARVIS_CHROME_PATH` overrides both.
  - On a computer with no screen it runs headless, with `--no-sandbox` when running as root.
  - With no screen, background web work is always on, since it is the only way to the web there.
- **Tests:** the existing tests describe the Windows desktop, so they now say so explicitly (conftest).
  `tests/test_platforms.py` tests the real macOS/Linux behaviour.

## Matrix

| | Windows 10/11 desktop | Linux, no screen (server) | Linux desktop (X11/Wayland) | macOS |
|---|---|---|---|---|
| Backend starts, agent loop, memory, plans, procedures | Used daily on the user's PC | **Tested here:** server boots and answers `/health`; 238 tools load, 199 usable | Not tested | Not tested |
| Files, documents, Excel/Word/PDF, data | Used on the PC | **Tested here** (unit tests, 1,913 pass) | Not tested | Not tested |
| Terminal | PowerShell, used on the PC | **Tested here, live:** bash runs, timeouts, exit codes, working folder; approval rules tested | Should behave like no-screen Linux (same code), not tested | bash/zsh path exists, not tested |
| Web in Zuvo's own Chrome | Used on the PC | **Tested here, live:** headless Chromium opened a page, read it, typed into a field, clicked Save and read the result | Not tested | Chrome lookup written, not tested |
| Mouse, keyboard, screenshots | Used on the PC | Off (no screen); hidden and refused with a reason, **tested** | Not tested. X11 probably works; Wayland usually blocks synthetic input | Not tested; needs Accessibility and Screen Recording permission |
| UI Automation, Outlook, volume, brightness (21 tools) | Used on the PC | Off, **tested** | Off | Off |
| HUD app (Electron) and installer | NSIS installer, Windows only | No packaging | No packaging | No packaging |
| Voice (TTS/STT) | Used on the PC | Not tested | Not tested | Not tested |

## Unsupported (honestly)

- There is no macOS or Linux installer, and the HUD has never been run on either.
- macOS has not been run at all: no Mac was available.
- On Linux and macOS, the desktop control that Windows does through UI Automation (`read_app`, `fill_form`,
  `scan_app_form`) has no equivalent yet. AT-SPI on Linux and the Accessibility API on macOS would be the way to
  add it.
