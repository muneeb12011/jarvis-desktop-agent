# Screen safety: clicks, scope, sends

Fixes for the problems you saw on your PC on 2026-11-27. Status: **written and tested in the cloud copy; NOT VERIFIED ON REAL PC.**
Builds on Phase 2 (`INJECTION-DEFENSE.md`): the same policy engine and capability token, no parallel system.

Files: `backend/app/tools/screen.py`, `capabilities.py`, `policy_engine.py`, `agent.py`, `verify.py` (changed),
`backend/app/outbox.py` (new). Tests: `backend/tests/test_screen_safety.py` (28).

## 1. Click accuracy

Cause (inferred from the log, not measured on your PC): the screenshot the model sees is at most 1280 px wide
(1280x720 for a 16:9 screen), and Gemini models tend to answer in a 0-1000 grid whatever the image size, so
"y=960" meant 96% of the way down. Jarvis took it as a pixel and clicked below the image. Windows scaling was
already handled (the backend is per-monitor DPI aware and maps the screenshot back to real pixels).

- `screen.to_pixels`: a point inside the screenshot is used as it is. A point outside it that fits a 0-1000
  grid is read as one (both axes) and the result says so. Anything else is refused ("Not clicked: ... outside
  the 1280x720 screenshot"), never clicked. Used by click, scroll and drag.
- Every screenshot's text now states its pixel size and the valid x/y range, and says it is not a 0-1000 grid.
- Property test: 3,000 random points on four screen shapes never map outside the image.

## 2. Scope enforced in code

"only this Chrome page", "stay in WhatsApp", "sirf is page pe", "don't open other tabs" become part of the signed
capability (`apps`, `page_only`), from your words and the window you were looking at when you asked. Names that
are ordinary words (word, edge, teams...) count only as "in Word" or "Word app". While the scope holds, the
policy engine refuses (`capability.scope`):

- launching anything: open_app (any app with "this page"; other apps otherwise), open_url (it opens your
  default browser, which is how Edge appeared), open_path, downloads, skills, background jobs, teams;
- PowerShell commands that aren't read-only;
- focus_window / window_action / close_app on another app;
- leaving keys: Alt+Tab, Win, Alt+F4, and with "this page" also Ctrl+T/N/W/Tab/L, Ctrl+1-9, Alt+Left/Right, F6;
- clicking a tab in the tab strip ("this page");
- any mouse or keyboard action while the window in front isn't the scoped app (e.g. WhatsApp or another tab
  that came to the front).

Known gap: switching tabs by clicking a raw x,y on the tab strip, or a link that opens a new tab, isn't caught
until the next action finds a different window in front (Chrome keeps the same window, so a new tab in the same
Chrome window is only caught by the keys and tab-click rules).

## 3. Review card before any message to a person (`outbox.py`)

Typing with Enter, Enter on a box that holds typed text, or clicking Send / Post / Reply, while the window in
front is WhatsApp, LinkedIn, Messenger, Instagram, X, Slack, Teams, Discord, Telegram, Gmail, Outlook (and similar),
always shows a HardConfirm card: "Send this message? To: <window> ... Message: "<exact text>"". It shows even
in "work without asking". Outside messaging apps (Notepad, a search box) nothing changes.

## 4. No duplicates

The request remembers what it typed and sent in each app. The same text again (spaces and case ignored) gets a
card that says "ALREADY SENT at 14:02:11 in this request. Send it AGAIN?" or "I already typed this exact text...".
After a message went out, a failed self-check no longer makes Jarvis try again (the retry is what typed the
message three times); it says it isn't sure and asks you to check the chat.

## 5. "Sent" needs proof

After Enter, Jarvis reads the message box through UI Automation: a box that held the text and is now empty gives
`[send-check: cleared]`; a box that still holds it gives `[send-check: still-in-box]`; an app that doesn't expose
its box gives `unknown`. The self-check can say "done" for a reply that claims it sent something only with a
cleared box or an integration that reported the send; still-in-box makes it "not done"; no proof makes it
"unsure" ("No proof it was sent"). Code beats the screenshot opinion.

## 6. Flag and rollback

Part of the Phase 2 engine: `JARVIS_POLICY_ENGINE=off` turns off scope, review cards and duplicate checks. The
click conversion and the send-check always run (they only refuse or report). Full rollback: restore from
`backend\logs\claude-p3-bundle.tgz` and delete `app\outbox.py`, `tests\test_screen_safety.py`.
