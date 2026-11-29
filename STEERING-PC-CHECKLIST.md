# Round 3 PC checklist (NOT VERIFIED ON REAL PC)

Restart Zuvo first (close it and run start-jarvis.bat), so the backend, HUD and phone app reload.

1. **Steering.** Start a long task from the phone, for example "go to my LinkedIn connections and find recruiters".
   While it works, send "don't message anyone, just list them".
   - Expected: "Got your message. Adjusting what I'm doing." and the task carries on that way. No "Stopped, Muneeb."
2. **Stop.** Send "Hey Zuvo, stop the task."
   - Expected: one "Stopped" reply, not "Stopping." plus "Stopped".
3. **Not a stop.** During a task, say or send "No, don't stop."
   - Expected: the task carries on.
4. **Nova's echo.** Open Talk mode with the speakers loud (no headphones) and ask something with a long answer.
   - Expected: she doesn't answer her own sentences.
   - backend/logs shows "[echo] ignored own voice" (HUD log) or "Talk: ignored echo/noise" (backend log) when it caught one.
5. **HUD steps aside.** Open a LinkedIn message box, the one at the bottom right under the HUD, and ask "send it".
   - Expected: the HUD jumps to the top-left corner, the Send button is clicked, and the HUD comes back after the task.
6. **Send button.** Type a message where Enter doesn't send.
   - Expected: "[send-check: cleared] Enter didn't send it, so I pressed the 'Send' button".
7. **Destructive guard.** Ask "find recruiters on my connections page".
   - Expected: it never clicks "Remove connection". If it opens that menu by mistake, it's refused and it presses Esc.
8. **Same spot.** Watch a stuck moment.
   - Expected: no more than two clicks on the same spot, then the keyboard (Esc, Tab, Enter) or a question to you.
9. **Learn it.** After Tab+Enter works, say "learn it".
   - Expected: the notice "Learned for linkedin: press ...", and the trick appears in Settings > Rules and learning.
10. **People.** On My Network > Connections, ask "find recruiters and founders in IT".
    - Expected: one people_on_page call that scrolls by itself and returns a ranked list with headlines.
11. **Phone addresses.** In Settings > Phone > Pair a phone, check the addresses.
    - Expected: only 192.168.x (and Tailscale 100.x if you use it). No 172.x.
12. **Trusted link.** Scan the first QR code ("make the link trusted"), download the certificate and install it as a
    CA certificate. Then scan the pairing code.
    - Expected: the https address opens with a lock and no warning.
13. **Phone voice.** On the phone, send a message.
    - Expected: the reply is spoken. If the phone blocks sound, tap "Tap to hear Zuvo".
