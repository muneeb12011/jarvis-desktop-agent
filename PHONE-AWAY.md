# Phone: Home screen, PC on/off, reaching the PC from anywhere

## Home (new first tab in the phone app)
- Is the PC on: name, since when Zuvo runs, when Windows started, battery, busy/free, and when it was last off.
  When the phone can't reach the PC it says so, with "last seen" and what to check.
- Waiting for you: approvals count (tap to open Chat).
- WhatsApp replies the autopilot drafted: what the customer wrote, the draft (edit it), Send or Discard.
  Send goes through chat, so Zuvo re-checks the chat and asks for approval as always.
- Money this month: sales, received, owed, overdue invoices (Chase drafts a reminder), follow-ups due.
- Left unfinished: Continue or Drop.
- Diary: today, yesterday, this week, last month, any day ("2 Nov") or a word ("K-Electric").
- Autopilot switches, and the last bank reconciliation and payroll.

## From another city
Tailscale makes a private network between your own devices; nothing is opened to the internet.
1. PC: install Tailscale (tailscale.com/download), sign in (Google is fine).
2. Phone: install the Tailscale app, sign in with the same account, switch it on.
3. Phone app > More > This phone > "Use it from anywhere" > Fix on the PC (or tell Zuvo "set up my phone for
   outside"). It turns on HTTPS on the Tailscale address, keeps Tailscale connected before Windows sign-in, and
   makes Zuvo start with Windows. In the Tailscale admin (DNS page) MagicDNS and HTTPS Certificates must be on.
4. Pair the phone once more on the https://<pc>.<tailnet>.ts.net address. That one works on Wi-Fi, mobile data,
   anywhere.

## PC on / off
Phones get "Your PC is on" (with how long it was off), "Your PC woke up" and "Zuvo is closing". Switch in
More > This phone. A PC that is shut down or without power can't be reached by anything; if power cuts are
common, set "Restore on AC power loss" in the BIOS.

Files: backend/app/phone_extra.py, tools/away_tools.py, mobile/src/app.ts (Home), mobile_web/*, apply_phone.py.
