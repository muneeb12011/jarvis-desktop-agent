# Chrome only, clean replies, steadier listening (2026-11-28)

NOT VERIFIED ON REAL PC. Built and tested in the cloud from your session log of 2026-11-28.

## What changed

**Your open Chrome only (on by default)**
- `open_url` and `play_youtube` now open in your own, signed-in Chrome. If the Chrome window in front is a blank
  "New Tab" you opened, Zuvo types the address into that tab. Otherwise it adds a tab to your open Chrome window.
  It never falls back to Edge: if Chrome can't be found it says so.
- The Playwright "browser" tools (the separate, signed-out automation browser) are switched off in
  `backend/integrations.json`, hidden from the model, and refused in code if called anyway.
- Opening Edge is refused: `open_app("edge")`, `Start-Process msedge`, `microsoft-edge:` links, and
  `Start-Process "https://..."` (which opens your default browser, Edge). Closing Edge still works.
- "Use Chrome only" in the same message no longer blocks `open_url` under the scope lock, because the tab opens in
  that same Chrome.
- The rule is in the system prompt too, including: new Word/Excel/PowerPoint/Google file = `word.new`,
  `excel.new`, `powerpoint.new`, `docs.new`, `sheets.new` in your Chrome.
- Saved in `backend/standing_prefs.json`, so a restart keeps it. Saying "use Chrome only" / "don't use this
  browser" turns it on; "any browser is fine" turns it off. `JARVIS_BROWSER=any` in `.env` also turns it off.
- Chrome profile: "open the muneeb chrome" saves the profile name, and Zuvo passes `--profile-directory` for it
  (looked up in Chrome's Local State). `JARVIS_CHROME_PROFILE=Profile 1` or a name works in `.env` too.

**Replies stay pure**
- Leaked thinking ("吉thought ... Plan: ...") is cut, keeping only the real answer. Stray tokens like "श्रेष्ठ"
  between steps are dropped.
- A reply mostly in Chinese, Hindi or another script you don't use is sent back once to be rewritten in English.
- "Talk in English with me" is saved: replies are English only, even when you write Roman Urdu. "Urdu mein baat
  karo" switches back.
- A "Done, I've opened it" reply whose check failed is replaced by "I couldn't confirm that worked: ...", instead
  of showing "Done" and "(Not done...)" together.
- Opening a local file (`file:///C:/...`) is checked by the file name in the window title. The old host check gave
  "the address bar shows c, not ".

**Listening**
- Words heard by the PC microphone while a task runs no longer stop it, unless they are a stop or a correction
  ("stop", "no", "don't", "wait", "cancel", "nahi", "ruko"...). Anything else waits until the task finishes.
  Typed messages and phone messages still interrupt as before.
- Junk transcriptions are dropped as noise: other scripts ("下一步"), odd letters ("Glóðist ef, Zuvo"), and Whisper's
  repeat loops ("who is the sun, who is the sun, who is the sun").

**Word / Excel**
- `open_app("winword")` now means Word (same for excel, powerpnt). It checks App Paths in the registry and the
  Office16 folders, then the Start menu, including a OneDrive Desktop (yours is not at `C:\Users\USER\Desktop`).
- If Word/Excel/PowerPoint isn't installed, Zuvo is told to open `word.new` / `excel.new` / `powerpoint.new` in
  your Chrome instead.

## Files
New: `backend/app/chrome.py`, `backend/app/standing_prefs.py`, `backend/app/reply_clean.py`,
`backend/tests/test_chrome_only.py`. Changed: `agent.py`, `main.py`, `contracts.py`, `capabilities.py`,
`prompts.py`, `languages.py`, `speechcheck.py`, `policy_engine.py` (new files are protected), `tools/web.py`,
`tools/system.py`, `backend/integrations.json`, `backend/tests/conftest.py`.
Backup of the originals: `backend/logs/claude-chrome-src.tgz`.
