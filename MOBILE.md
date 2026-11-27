# Jarvis on your phone

The phone app is a remote for the Jarvis running on your PC. A phone can't drive a Windows desktop, so the
agent stays on the PC; the phone lets you talk to it, watch it work and approve what it does, from the sofa or
from the other side of the world. It is a Progressive Web App served by the PC itself, so it installs on
Android and iPhone without an app store and always matches the Jarvis version you're running.

## What it does

- **Talk or type.** Tap the mic (it stops when you pause) or hold it. Two modes: **Do** hands the request to
  the full agent with its tools; **Talk** is the fast spoken conversation from the desktop's Talk mode, which
  hands off to the agent when something needs the computer. Replies can be read out on the phone.
- **Photos.** Attach pictures from the camera or gallery: "what's this error?", "add this receipt to my
  expenses sheet".
- **Share to Jarvis** (Android): share a link or text from any app to Jarvis to summarize or act on it.
- **Approvals.** Anything risky still asks first. The request pops up on the phone with Approve/Deny and a
  countdown. With notifications on, it reaches a locked phone; on Android you can approve from the notification
  itself.
- **Live progress.** What Jarvis is doing right now, background jobs (pause, resume, cancel) and agent teams
  with each agent's step, approvals and results. Start a new team from the phone.
- **Your screen.** A live view of the PC's screen (pause, 1 or 3 frames a second, three quality levels,
  multi-monitor, double-tap to zoom, full screen), plus "ask about what's on the screen". Optionally see the
  screenshots Jarvis takes while it works.
- **Memories.** Search, filter, pin, forget and teach Jarvis new things.
- **Connections.** Which apps are connected, what Jarvis can do with each, and a Test button.
- **Notifications** for approvals, finished jobs and teams, reminders, and replies to what you asked from
  the phone while it's in your pocket.

## Set it up (2 minutes)

1. On the PC: Jarvis > Settings > **Phone** > switch on **Let my phone connect to Jarvis**. Windows may ask
   whether Python can use the network: allow it on **Private** networks.
2. Press **Pair a phone** and scan the QR code with the phone's camera. Name the phone and press Pair.
3. Install it: Android shows **Install** (or use the browser menu > Install app); on iPhone use Safari >
   Share > **Add to Home Screen**. Then turn on notifications in the app's **More > This phone**.

### Away from home, voice and notifications: the secure address

Phone browsers only allow the microphone, installing and push notifications on an **https** address. On plain
Wi-Fi (`http://192.168.x.x:8787`) chat, approvals and the screen work; for everything else use Tailscale:

1. Install [Tailscale](https://tailscale.com/download) on the PC and the phone and sign in to both with the
   same account (free for personal use).
2. In the Tailscale admin console, DNS page: turn on MagicDNS and HTTPS Certificates.
3. In Settings > Phone press **Turn on secure address (Tailscale)**. It runs
   `tailscale serve --bg --https=443 http://127.0.0.1:8787`, giving the PC an address like
   `https://my-pc.tail1234.ts.net` that only your own devices can reach. Pair (or re-pair) the phone using that
   address in the QR code.

Prefer your own tunnel (Cloudflare Tunnel, a reverse proxy)? Point it at `http://127.0.0.1:8787`, set
`JARVIS_MOBILE_PUBLIC_URL=https://your.host` and, if you like, `JARVIS_MOBILE_BIND=local` so the port isn't on
your Wi-Fi at all.

## How it stays safe

- **A separate front door.** The HUD's backend on `127.0.0.1:8000` is unchanged: its token, Host and Origin
  checks still refuse anything that isn't this PC. Phones use a second port (8787) that is **off** until you
  switch it on and only exposes the phone API.
- **One key per phone.** Pairing codes are single use, expire after 5 minutes and only exist while the QR is
  on screen; five wrong 6-digit codes close the window. Each phone gets its own random key; the PC stores only
  its SHA-256 hash (`mobile.json` in the data folder). Remove any phone in Settings > Phone and it is cut off
  at once, including an open app. The PC's own token never goes to a phone and phone keys don't work on 8000.
- **Narrower powers.** A phone can chat, stop, approve, manage jobs/teams/memories and view the screen. It
  cannot change settings, keys, brains or connection credentials, wipe all memories, or switch on
  work-without-asking (`JARVIS_MOBILE_ALLOW_AUTONOMY=1` allows that). Viewing the screen can be switched off.
- **Front-door checks.** Only IP addresses, `*.ts.net` and hosts you list are answered (no DNS rebinding);
  browser requests must come from the app's own origin; ten bad keys or codes lock that address out for ten
  minutes; strict Content-Security-Policy; API answers are never cached; bodies are size-capped.
- **Push is end-to-end encrypted** (RFC 8291) and signed (VAPID, RFC 8292); the push service only sees
  ciphertext, and the PC only sends to the real push services (Google, Apple, Mozilla, Microsoft).

## For developers

- Backend: `backend/app/mobile.py` (gateway, pairing, live bridge, push triggers, `/api/mobile` admin routes),
  `webpush.py`, `qr.py`. Wired into `main.py` with three lines. Tests: `tests/test_mobile.py`,
  `tests/test_webpush.py` (includes the RFC 8291 test vector).
- App: `mobile/src/app.ts` compiles to `backend/app/mobile_web/app.js` with `npm run build:mobile` in
  `frontend/` (TypeScript 5.9). The rest of `mobile_web/` (HTML, CSS, service worker, manifest, icons) is
  plain files. The compiled `app.js` is checked in, so the installer needs no extra step.
- PC panel: `frontend/src/phone-ui.ts`; UI test `frontend/ui-test/phone.test.js`.

## Added 2026-11-26: Jarvis can reach you, and you can drive the PC

- **Tasks from the phone run on the PC.** Jarvis keeps working as long as the PC is on and Jarvis is running. While
  phone access is on, the PC is kept from going to sleep (the screen can still turn off). `JARVIS_KEEP_AWAKE=0` turns that off.
- **Everything that needs you is pushed:** approvals (with Approve / Deny on the notification, ringing again every
  25 s until answered), questions ("Which folder?"), finished-task summaries and problems. Answers to what you asked
  from the phone always arrive; other ones arrive when you're away from the PC (no mouse/keyboard for 2 minutes) or
  the task took over 2 minutes. `JARVIS_PHONE_NOTIFY=always|away|phone` changes that.
- **"Jarvis needs you"**: Jarvis can call you with the `alert_phone` tool. Urgent ones ring every 45 s for up to
  30 minutes until you tap **I'm on it** (on the notification or the red banner in the app).
- **Desktop controls** (Screen tab): volume, media, show desktop, switch window, a key row, type into the PC, Lock
  PC, Stop everything, and **Control mode** (tap the live screen to click there). Taps/typing pause while Jarvis is
  using the screen. `JARVIS_MOBILE_REMOTE_INPUT=0` switches tapping/typing off.
- **Lock Jarvis** from the phone blocks every change until you unlock it at the PC (Settings > Security). A phone can
  lock but never unlock.
- **Sign-ins expire**: a phone that hasn't connected for 30 days (`JARVIS_MOBILE_TOKEN_IDLE_DAYS`) or was paired over
  180 days ago (`JARVIS_MOBILE_TOKEN_MAX_DAYS`) must pair again. Every new pairing alerts your other phones.
  Settings > Security > "Sign out every phone" revokes them all.
