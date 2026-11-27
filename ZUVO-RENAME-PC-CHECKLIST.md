# Zuvo rename: PC checklist (untested on the real PC)

What changed: everything you see or hear now says Zuvo (HUD, tray, setup window, installer pages and pictures,
setup/start banners, phone app and its home-screen name, notifications, what the assistant calls itself, README).

Kept on purpose, so nothing breaks:
- Data stays in %APPDATA%\Jarvis and %LOCALAPPDATA%\Jarvis, plus Documents\Jarvis and Documents\Jarvis Meetings.
- JARVIS_* settings in .env, the X-Jarvis-Token header, setup-jarvis.bat / start-jarvis.bat / check-jarvis.cmd names.
- The installed program file is still Jarvis.exe, so "start with Windows" keeps working.
- "Jarvis" still works as a wake word. New wake word: "Zuvo" (also "hey Zuvo").
- If your .env has JARVIS_NAME=Jarvis, it stays Jarvis. Delete that line to get Zuvo.

Tested in the cloud: backend 1284 passed, all 11 HUD test suites pass, installer pages compile.
Not tested: real voice wake on "Zuvo" (especially in Urdu), the built installer, the phone.

On the PC
1. Run start-jarvis.bat. The HUD title, tray tooltip ("Zuvo (Ctrl+Alt+J to talk)") and greeting say Zuvo.
2. Your memories, settings and connections are all still there.
3. Say "Zuvo, what time is it". Then "Jarvis, what time is it": both should wake it.
   If "Zuvo" isn't heard, add common mis-hearings in Settings > Words I use, or JARVIS_WAKE_ALIASES in .env.
4. Ask "what's your name?": it says Zuvo.
5. Phone: reopen the app. The name inside says Zuvo. The home-screen icon label changes only after you re-add it.
6. Run build-installer.cmd: you get frontend\release\Zuvo-Setup-3.2.0.exe with "Meet Zuvo." pages and the
   Zuvo sidebar. Installing it over the old version keeps your data. The Start menu shortcut is now "Zuvo".
If anything breaks, the old files are in backend\logs\claude-zuvo-bundle.tgz.
