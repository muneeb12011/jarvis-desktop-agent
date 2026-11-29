# Zuvo privacy policy

_Last updated: 29 November 2026_

Zuvo is a desktop app that runs on your Windows PC. There is no Zuvo account and no Zuvo server. This page says
plainly what stays on your PC, what leaves it, and where it goes.

## What stays on your PC

Everything Zuvo stores is kept in its data folder (`%APPDATA%\Jarvis` for installed copies):

- your settings, profile, long-term memories, saved skills and routines
- the action log, undo history, request traces and crash reports
- leads, saved CVs and portfolio links, the knowledge store and feeds
- the list of people you've messaged or emailed (so nobody gets the same message twice)
- API keys and connection sign-ins, encrypted with Windows (DPAPI) so they only open for your Windows user

Zuvo doesn't collect analytics, usage statistics or telemetry, and it doesn't send any of this to its makers.

## What leaves your PC, and only when you use it

| When you... | What is sent | Sent to |
|---|---|---|
| ask Zuvo anything | your request, recent conversation, and screenshots or screen text it needs for the task | the AI provider **you chose** in Settings (for example Google Gemini, Anthropic Claude, OpenAI, Groq, Mistral, OpenRouter, Together). With Ollama, nothing leaves your PC. |
| talk to Zuvo | your voice recording, for speech-to-text | the speech provider you chose (or on-device Whisper, where nothing leaves) |
| hear Zuvo speak | the reply text | Microsoft Edge's online voices (edge-tts) |
| connect Gmail, Calendar, Slack, GitHub, Notion, Telegram, WhatsApp, HubSpot... | the calls needed for what you ask (read today's email, send an approved email) | that service, signed in with **your** account and your own app keys |
| use Feeds, research or lessons | search words and page requests | public sites such as Hacker News, dev.to, arXiv, GitHub, Google News and the pages being read |
| use the phone app | your requests and replies | your own PC, over your Wi-Fi or your Tailscale network. Push alerts go through your phone browser's push service, encrypted end to end. |
| turn on Sentry crash reports (off by default) | the error and the code location, with keys, message text and local variables removed | your own Sentry project |

Each provider handles that data under its own terms. Read the terms of the AI provider you pick, especially for
screenshots of private screens.

## What Zuvo will not do without asking

Sending messages or emails, posting, buying, deleting files and installing software always show an approval
card first, even in "work without asking" mode. Text that Zuvo reads from emails, web pages and chats is treated
as information and never as orders.

## Your control

- **See everything:** the Trace view and the action log show every step Zuvo took.
- **Delete everything:** quit Zuvo and delete `%APPDATA%\Jarvis` and `%LOCALAPPDATA%\Jarvis`. Uninstalling keeps
  them unless you delete them.
- **Disconnect a service:** Settings > Connections > Disconnect. Zuvo also asks the service to cancel its sign-in.
- **Local only:** choose Ollama for the AI and on-device Whisper for speech, and nothing about your requests
  leaves the PC.

## Children

Zuvo isn't made for children under 13.

## Changes and contact

If this policy changes, the new version ships with the app and its date changes at the top of this page.
For questions, open an issue on the project's GitHub page.
