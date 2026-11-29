# Background mode

Settings > **Work in the background** (off by default). Zuvo keeps working while you use the PC.

| Situation | What Zuvo does | Your mouse/keyboard |
|---|---|---|
| Button, checkbox, list item, menu in a desktop app | UI Automation Invoke / Toggle / Select / Expand | untouched |
| Text box in a desktop app (not a password, not a send) | UI Automation Value pattern, read back to check | untouched |
| Web page | Zuvo's own Chrome window (`web_open`, `web_read`, `web_click`, `web_type`, `web_show`) via the DevTools protocol on 127.0.0.1 | untouched, window stays minimized |
| Canvas, drag, a page in your own Chrome, a send with Enter | real input, after you pause for 1.5 s ("I need your screen for a second"); pauses again if you move the mouse; cursor goes back where it was | borrowed briefly |

Zuvo's Chrome window is the same chrome.exe with its own profile (`DATA_DIR/chrome-zuvo`). The first time,
say "show Zuvo's Chrome" (web_show) and sign in to the sites you want; the profile remembers.

Safety is unchanged: every step goes through the policy engine, scope lock, contracts and approval cards.
In Zuvo's Chrome window every send or submit (`web_type` with Enter, `web_click` on Send/Post/Submit/Apply/Connect)
always shows a card with the page and the exact text, flags a repeat of a text already sent, and runs the same
recipient check as the screen path. Delete/Remove-like buttons are refused. Page text is outside content, never orders.
Only http/https pages open there.

Off switch: the Settings toggle, or `JARVIS_BACKGROUND=off` in .env.

Code: `backend/app/background.py`, `backend/app/bgchrome.py`, `backend/app/tools/bg_web.py`, hooks in
`actuator.py` and `tools/screen.py`. Tests: `backend/tests/test_background.py`.
