# Zuvo user guide

Zuvo is an assistant that uses your Windows PC for you. You talk or type, and it opens apps, works in Chrome,
reads and writes email, finds jobs and clients, and tells you what it did. This guide gets you from install to
your first real task in about ten minutes.

## 1. Install

1. Run `Zuvo-Setup-<version>.exe`. If Windows shows "Windows protected your PC", click **More info > Run anyway**
   (this goes away once the installer is code-signed).
2. Read and accept the license and privacy page.
3. The first start sets up Zuvo's own private Python. That takes a few minutes and needs internet once.

## 2. Set up (the first-run screens)

1. **Pick a brain.** Paste an API key from the AI provider you want. Google Gemini has a free tier, so it's the
   easiest place to start. Claude and OpenAI are stronger on hard tasks. Ollama runs on your PC with no key.
   Keys are saved encrypted with Windows.
2. **Your profile.** Say what you do and what you're looking for (for example "Node.js developer looking for
   remote roles and freelance clients"). Zuvo uses this to judge which jobs, leads and emails matter to you.
3. **Voice.** Choose English, Urdu or both, and say "Hey Zuvo" once so it learns your voice level.
4. **Connections (optional).** Settings > Connections: Gmail and Calendar, Slack, GitHub, Notion, Telegram and
   more. Each one uses your own account.

## 3. Things to try first

| Say or type | What happens |
|---|---|
| "Open Notepad" | opens in under a second, with no AI call |
| "Show me today's important emails" | ranks today's mail and tells you the few that matter, and why |
| "Any job or client emails this week? Open the apply link for the best one" | finds them, lists the apply links, opens the one you pick |
| "Email the founders of these 3 startups about freelance work" | finds their addresses in your mail, writes one personal email each, shows a single approval card |
| "Find 10 recruiters hiring Node.js developers on LinkedIn" | reads the page as text and ranks who fits |
| "What's on my calendar tomorrow?" | your agenda, with clashes |
| "Read this PDF and put the invoice rows in Excel" | data entry with a check of every row |

Typed something messy? "opne gmial tomorow emials" is read as "open gmail tomorrow emails", and Zuvo shows
what it read.

## 4. Staying in control

- **Stop:** say "stop" or "ruko", or press the stop button. It stops at once.
- **Approval cards:** anything that sends, posts, pays, deletes or installs waits for your OK.
- **Undo:** "undo that" reverses file changes and other steps that can be undone.
- **See what it did:** the Trace button shows every step, screenshot and tool call.
- **Work without asking:** "work without asking for 30 minutes" skips the small questions. Sending still asks.

## 5. Phone

Settings > Phone shows a QR code. Scan it on the same Wi-Fi (or Tailscale) to send tasks, get alerts and approve
cards from your phone.

## 6. When something goes wrong

- **Zuvo doesn't answer:** it restarts its own engine by itself. If it stays stuck, quit it from the tray and
  start it again.
- **Wrong click or wrong window:** say "stop", then tell it what was wrong. It learns from the correction.
- **Crash:** reports are saved in `%APPDATA%\Jarvis\crashes`. Attach the newest one to a bug report on GitHub.
  Nothing is uploaded unless you set up Sentry yourself.
- **Logs:** `%APPDATA%\Jarvis\logs\jarvis.log`.

See [PRIVACY.md](PRIVACY.md) for exactly what leaves your PC.
