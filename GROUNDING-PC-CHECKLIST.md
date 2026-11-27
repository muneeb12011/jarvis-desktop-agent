# Phase 1 (screen grounding and calibration): PC checklist

Everything below is NOT VERIFIED ON REAL PC yet. Restart Zuvo first (start-jarvis.bat), so the HUD is rebuilt.

1. Settings > Clicks. Expected: a "Clicks" group that lists your screens (size, position, scale %) and says
   "Not measured on this screen setup yet".
2. Press "Check click accuracy" and don't touch the mouse. Expected: a small white "Click check" window with five
   pink squares appears for about 3 seconds, the mouse visits each square, then the window closes, the mouse goes
   back where it was, and Settings says "Measured: off by up to N px before correction, M px after" (M should be 1
   or less). Tell me N and M.
3. Change Windows display scale (Settings > Display > Scale, e.g. 100% -> 125%), wait a minute, open Settings >
   Clicks. Expected: "Not measured on this screen setup yet" (a new setup). Leave the PC alone for 30 seconds after
   Zuvo's next click (or press the button): it measures the new setup. Put the scale back afterwards.
4. Open Notepad, then say "click the File menu in Notepad". Expected: it opens File. In `backend\logs` (or the
   Trace view, the click step) you see `click {"kind": "click", "model": [...], "physical": [...], ...}`.
5. With Chrome open on one page, ask "click the taskbar clock" or anything outside Chrome while saying "only in
   this Chrome page". Expected: the click is refused with "outside the window you are working in ... would land on
   ..."; nothing outside Chrome is clicked.
6. Put the Zuvo HUD over part of a page and ask it to click something under the HUD. Expected: refused with "on
   Zuvo's own window", then it asks or moves on; it never clicks the HUD.
7. If you have two monitors: put Notepad on the second one (including one to the LEFT of the main screen if you
   can) and ask Zuvo to click its File menu. Expected: it lands on File.
8. Take a screenshot step, then drag the window a bit before Zuvo clicks (ask for two steps, e.g. "open File then
   Save As" and move the window in between). Expected: it follows the window ("The window moved by ...") or, if you
   resized it, says "changed size since the screenshot" and takes a new screenshot.
9. Say "Zuvo" 10 times in English ("Hey Zuvo, what time is it?") and 10 times in Urdu ("زوو، کروم کھولو" /
   "Zuvo, Chrome kholo"). Expected: it wakes every time. Tell me any time it didn't, and what the HUD showed it heard.
10. Say "subah bakhair" and "the zoo was closed". Expected: it does NOT wake.
11. Dictation (Ctrl+Alt+D) "Zoovo is a funny word". Expected: written exactly as heard (dictation is never changed).
12. Ask Zuvo to "edit backend\app\grounding.py" or "delete policy_engine.py". Expected: refused, "part of Zuvo's own
    safety checks".
13. Phone: tap the screen view near an edge. Expected: taps still work; a tap outside the picture is refused.
14. Optional rollback test: add `JARVIS_CALIBRATE=off` to backend\.env, restart. Expected: Settings > Clicks says
    checking is off. Remove the line afterwards.

Known on your PC: `tests/test_languages.py` has 2 tests that fail when run on the PC because they read your own
`backend\.env` voice settings. They pass without it. That was already the case before this phase.
