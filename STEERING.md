# Steering, own-voice guard, safer clicks, people lists, phone link (round 3)

NOT VERIFIED ON REAL PC. Built from the LinkedIn session log of 2026-11-28 and tested in the cloud only.

## 1. "He stopped again and again even though I didn't stop"

**Cause.** Every phone message sent while a task was running started a new request. That stopped the old one,
and the old one replied "Stopped, Muneeb." "Hey Zuvo, stop the task." also didn't count as a stop word, so it went
the same way and the log showed "Stopped" twice.

**Fix.** A message sent while a task runs now *steers* it (`Agent.steer`):

- The message joins the conversation before the next step, as "[New message from the user while you were working: ...]".
- The model call that is already in flight is asked again with the new message.
- Steps still queued from the old plan are skipped.
- The goal, the capability (what you allowed) and the destructive-click check all pick up your new words.
- A message that arrives just as the task finishes runs next as its own request.

**When it still stops.** Only stop words stop a task: stop, cancel, ruko, bas, and now also "hey Zuvo, stop the
task", "stop it now please". "No, don't stop" is a correction, not a stop. A stop gives one reply, not
"Stopping." plus "Stopped.".

**A new request.** A new request that does replace a task (from the HUD or the API) no longer prints the old one's "Stopped".

Voice while a task runs:

- Corrections ("no", "don't", "instead"...) steer it.
- Anything else still waits its turn, as before.

## 2. Nova "making up" things you didn't say

**Cause.** Her reply plays from the speakers and the microphone hears it. Speech-to-text writes it down, and it was
taken as your words. A "stop" inside her own sentence stopped tasks the same way.

**Fix.** Both the HUD (`echo-guard.ts`) and the backend (`echo.py`) keep what she said in the last 14 seconds. A
transcript is dropped when most of its words, in order, are in something she just said. One or two words need an
exact run inside her sentence.

- In Talk mode, the backend also drops noise (`speechcheck`), and the HUD goes back to listening.
- The Urdu/English re-run of local Whisper now keeps the low-confidence filter. It used to skip it, which let noise through.

`JARVIS_ECHO_CHECK=off` turns it off.

## 3. Clicks

**The HUD stepped aside (`grounding.step_aside`).** The HUD is hidden from screenshots, so the model saw LinkedIn's
Send button under it, and every click there was refused. Now, when a click (or a scroll, or a button press by code)
lands on the HUD:

- The HUD moves to the screen corner farthest from the point, or minimizes if it is too big to fit anywhere else.
- The click goes through.
- The HUD goes back when the task ends.

`JARVIS_HUD_DODGE=off` turns it off.

**Send and Close buttons always get a number (`uia.prioritise`).** The list used to stop at the first 90 controls in
page order, and the message box comes at the end of the page. Now up to 320 controls are walked and 110 are
numbered. Key buttons (Send, Close, Cancel, OK...), text boxes and the last 30 controls on the page (pop-ups) always
keep a number.

**Enter doesn't send? The Send button does (`screen.send_with_button`).** When the send-check says the text is still
in the box, Zuvo finds the box's own Send button, presses it, and checks the box again. The result is honest:

- cleared: it was sent;
- still in the box: it was NOT sent;
- otherwise: unknown.

`JARVIS_SEND_BUTTON=off` turns it off.

**No destructive buttons unless you asked.** "Remove connection", Delete, Unfollow, Block, Report, Withdraw, Sign
out, Unsubscribe, Archive and the like are refused unless your words in this task asked for that action. The model
is told to press Esc or Cancel instead. `JARVIS_DESTRUCTIVE_GUARD=off` turns it off.

**No clicking around when stuck.** A third click on the same spot (within 14 px) in one task is refused. The model
is told to use a numbered control, the keyboard (Esc, Tab, Enter) or to ask you.

## 4. Learned tricks per site

When Enter fails and the Send button works, Zuvo keeps a trick for that site: "Enter doesn't send messages here".

When you say "learn it", "remember this" or "yaad rakhna" right after something worked:

- Zuvo keeps the plain steps that worked after the last failure, for example "press tab+tab+tab+tab+tab+enter".
- The text you typed is never kept, and neither are passwords or addresses.
- You get a notice: "Learned for linkedin: ...".

Whenever Zuvo works on that site again, its tricks are shown to the model first ("WHAT WORKS ON THIS SITE"). They are
listed in Settings > Rules and learning, where each one can be switched off or deleted. Turning learning off turns
tricks off too.

## 5. Finding the right people on LinkedIn

**`people_on_page(want, count, max_scrolls)`.** It reads the whole loaded list as text from Chrome's accessibility
tree (each person's name and headline), scrolls by itself to the left of the HUD, and stops at the end of the list.
It ranks who fits, for example "recruiters and founders in IT":

| Who | Points |
|---|---|
| recruiter, HR, talent | 60 |
| founder, CEO, CTO, owner | 60 |
| engineering manager | 45 |
| works in IT | +30 |
| asked for IT, not clearly IT | halved |

**`open_chat_with(name)`.** It finds that person's "Send a message to ..." control, scrolls it into view and clicks it.
It never types or sends.

## 6. Phone

**Addresses.** Pairing offers only addresses a phone on your Wi-Fi can reach:

- Virtual adapters (WSL, Hyper-V, Docker, VirtualBox, VMware, VPNs) are dropped.
- 172.16–31.x is dropped when there is a 192.168.x or 10.x address.
- The internet-facing address comes first.

**Trusted link.** The Wi-Fi link uses Zuvo's own certificate, so Chrome warns until the phone trusts it. Pairing now
shows a first QR code for `http://<PC>:8787/trust`. That page:

- downloads the certificate;
- explains the Android steps (Settings > search "CA certificate" > Install) and the iPhone steps;
- shows the fingerprint to compare with the PC;
- links to the https address.

The certificate can only vouch for private addresses (name constraints), never for other websites. For a link
that's trusted everywhere without installing anything, use the Tailscale secure address (Settings > Phone).

**Hearing Nova.**

- Replies are spoken by default; the Speak switch still turns this off.
- Sound unlocks on any tap, and it only counts once a sound has really played.
- If the phone still blocks sound, a "Tap to hear Zuvo" button appears instead of silence.
