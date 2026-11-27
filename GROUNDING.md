# Screen grounding and click calibration (Phase 1)

Status: built and tested in the cloud copy. **NOT VERIFIED ON REAL PC.**

## The problem it fixes
Real logs showed clicks at y=960 on a 1280x720 screenshot, and clicks on the wrong element. After this phase,
**a click can only land on a screen, inside the window Zuvo is working in (or a menu/dialog of that same app), and
never on Zuvo's own window.** Any other point is refused with a reason the AI can act on. Nothing is clamped.

## One owner: `backend/app/grounding.py`
Every coordinate change goes through it:

| Space | What it is |
|---|---|
| model | what the AI answers: pixels of the screenshot it saw, or a 0-1000 grid (Gemini) |
| screenshot | pixels of the downsized image the AI saw (`capture.Frame.scaled_size`) |
| physical | real desktop pixels (mouse, UI Automation, window rectangles). Per-monitor DPI aware, so 100%..200% scaling doesn't change it. Monitors left of / above the primary are negative |
| logical | 96-DPI pixels of a DPI-unaware program; physical = logical x that monitor's scale |
| window | fractions of a window's rectangle (recorded skills) |

`capture.Frame.to_screen/to_image`, `actuator.rescale_point`, the skill recorder/replayer and the phone's tap all
call grounding now; none does its own maths.

Screenshot -> physical maps to the **centre** of the block of real pixels a screenshot pixel stands for (before: its
top-left corner, which drifted clicks up and left by up to 1 px at 150% and 2 px at 300%).

## Inputs and outputs
`grounding.resolve(x, y, frame, target)` -> `Resolved(model, shot, physical, send, monitor, window, note,
calibrated)` or `OutOfBounds(reason)`.
- `frame`: the screenshot the AI planned on (size, real size, monitor offset).
- `target`: the window it was taken for (`frame.target`, set by the screen tools at capture: hwnd, pid, title,
  rectangle).
`grounding.physical_send(x, y)` for points that are already real pixels (UI Automation centres, replayed skill
steps, phone taps): screen check + Zuvo-window check + input correction + log.
`actuator.click/drag/scroll` refuse any point off every screen (`actuator.OffScreen`) unless grounding already
checked it.

## State machine of one click
```
model point
  -> inside the screenshot?            yes: use it
                                       no, but fits 0..1000: read as a grid (note added)
                                       no: REFUSED "outside the WxH screenshot"
  -> screenshot -> physical (centre of pixel block), + capture correction if calibrated
  -> target window now: gone/minimized: REFUSED; resized: REFUSED "take a new screenshot";
                        moved (same size): follow it (note added)
  -> on a monitor?                     no: REFUSED "off every screen" (lists the monitors)
  -> window under the point:           Zuvo's own: REFUSED
                                       the target, or same process (menu, dropdown, dialog): OK
                                       unknown and inside the target: OK
                                       another app inside the target's area: REFUSED "X is on top"
                                       another app outside: REFUSED "outside the window ... would land on X"
  -> input correction if calibrated -> logged -> mouse
```
`click_element(n)` and `type_text(element_id=n)` take the same path from the control's centre.

## Invariants
1. No mouse action reaches pyautogui at a point outside every monitor (actuator check; always on).
2. No screen tool clicks outside its target window unless `JARVIS_CLICK_WINDOW_CHECK=off`.
3. Never clamps: out-of-range points are errors.
4. Every resolved or refused click is logged once: logger `jarvis.grounding`, JSON with `model`, `shot`,
   `physical`, `send`, `monitor`, `window`, `calibrated` (or `refused` and the reason), with `trace_id`; the same
   values go on the tool's trace span (`click_model`, `click_px`, `click_sent`, `click_refused`).
5. A calibration is used only for the exact desktop it was measured on (every monitor's position, size, scale),
   and only when the fit is plausible (scale within 20% of 1, points agree within 4 px, at least 3 points).
6. Zuvo's tools can't change its own safety code (new policy rule `self.protected`, on even with
   `JARVIS_POLICY_ENGINE=off`): policy engine, guard, policy, capabilities, provenance, verify, proof judge, audit,
   grounding, calibrate, outbox, actuator, screen lease, the audit key/log and `calibration.json`.

## Calibration (`backend/app/calibrate.py`)
A borderless "Click check" window (480x300) in the middle of the primary monitor with five magenta squares and
"Zuvo is checking where its clicks land. Please don't touch the mouse."
1. Capture check: a screenshot through the normal path; each square found (pixels go to the nearest expected square,
   so a third-size screenshot still separates them); mapped centre vs real centre.
2. Input check: a plain click on each square; the window records where it arrived (its own pixels).
3. Per-axis straight-line fit, stored in `DATA_DIR\calibration.json` (at most 12 setups). Mouse put back, focus
   returned to the window that had it. About 3 seconds; it runs on the one GUI thread, so no task can click in the
   middle of it, and a click that arrives meanwhile waits.

When: `JARVIS_CALIBRATE=auto` (default): 45 s after start-up, then whenever a click happens on a screen setup with no
calibration (resolution or scale changed, monitor plugged in). Only when you haven't touched mouse/keyboard for
20 s, no task holds the screen, Zuvo isn't busy and no full-screen app is in front. A failed run waits 30 minutes.
`ask`: only Settings > Clicks > "Check click accuracy". `off`: never measures and stored ones aren't used.

## "Zuvo" must not be misheard (`backend/app/wakeword.py`)
- 28 English-letter spellings (zoovo, zubo, suvo, zu vo, juvo...) and 12 Urdu-script ones (زوو, ذوو, زُوو...), plus
  a sound-folding rule for others (only exact "zovo" after folding, so "subah", "so", "zoo", "Java" are safe).
- `/stt`: the name at the very start (alone or after hey/hi/ok/ارے/سنو) is rewritten to "Zuvo" for wake, command,
  talk and listen. Dictation is never touched. Only when the assistant's name is Zuvo.
- The HUD gets every spelling in `wake_aliases` (hello message), on top of its own list.
- Hints: Gemini is told the spelling in both scripts; with your own "Words I use", Zuvo is always first (so a long
  list can't push it out); the mixed-language Whisper hint no longer contains "Hey Nova" (an unrelated name in a
  hint is a name Whisper may write for Zuvo).
- `JARVIS_WAKE_FIX=off` passes transcripts through unchanged.

## Failure modes
| What fails | What happens |
|---|---|
| Monitor list unavailable | Logged warning; the window check still applies; actuator can't check bounds |
| Window lookup raises | Treated as unknown; a click for a target whose window can't be confirmed is refused |
| `calibration.json` damaged / implausible values | Not used (plain maths); a new measurement can replace it |
| Calibration: not Windows, no Tk | "only works on Windows"; plain maths |
| You move the mouse to a corner / another window covers the test | "interrupted"; nothing stored; old calibration kept |
| Squares not found, points disagree | Stored as not usable, reason shown in Settings |
| Policy self-protection check crashes | The call is denied (engine.error) |

## Flags and rollback
- `JARVIS_CLICK_WINDOW_CHECK=off`: only off-screen and Zuvo-window clicks refused (screen bounds can't be switched off).
- `JARVIS_CALIBRATE=off`: no measuring, no correction.
- `JARVIS_WAKE_FIX=off`: transcripts unchanged.
- Full rollback: restore the changed files from `backend\logs\claude-z1-bundle.tgz` (taken before this phase) and
  delete the new files: `backend\app\grounding.py`, `calibrate.py`, `wakeword.py`, `frontend\src\clicks-ui.ts`,
  `backend\tests\test_grounding.py`, `test_wakeword.py`, `frontend\ui-test\clicks.test.js`; rebuild the HUD.

New dependencies: none (tkinter ships with Python on Windows).
