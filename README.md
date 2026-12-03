<div align="center">

<img src="docs/media/hero.svg" alt="Zuvo: runs your Windows PC for you. You talk, it does the work." width="100%">

<br>

[![Download](https://img.shields.io/github/v/release/muneeb12011/zuvo?label=download&style=for-the-badge&color=c8f53a&labelColor=11140f)](https://github.com/muneeb12011/zuvo/releases/latest)
![Beta](https://img.shields.io/badge/status-public%20beta-ff9a3c?style=for-the-badge&labelColor=11140f)
![Windows 10/11](https://img.shields.io/badge/Windows-10%20%7C%2011-c8f53a?style=for-the-badge&labelColor=11140f)
![Tests](https://img.shields.io/badge/tests-1%2C700%2B%20passing-c8f53a?style=for-the-badge&labelColor=11140f)
![Red team](https://img.shields.io/badge/injection%20attacks%20blocked-66%2F66-ff9a3c?style=for-the-badge&labelColor=11140f)

**[Download](https://github.com/muneeb12011/zuvo/releases/latest)** ·
**[See it work](#see-it-work)** ·
**[How it's built](#how-its-built)** ·
**[Safety](#safety-is-enforced-in-code)** ·
**[Install](#install)** ·
**[Guide](GUIDE.md)** ·
**[Privacy](PRIVACY.md)**

<br>

<a href="docs/media/zuvo-promo.mp4"><img src="docs/media/zuvo-promo-preview.gif" alt="Zuvo at work: chasing overdue invoices across Excel and Gmail, refusing orders hidden in a web page, fixing a failing build from a phone request, then checking the result before it says done." width="100%"></a>

<sub><b><a href="docs/media/zuvo-promo.mp4">▶ Watch the full 57-second video</a></b></sub>

</div>

---

> **Zuvo 4.0 is in public beta (latest: 4.0.0-beta.2).** It works, it is tested (1,700+ automated tests), and it is still being proven on more PCs. Windows is the main platform. Experimental macOS and Linux builds are new in beta.2 and haven't been tested on real machines yet. Expect rough edges and [report them](https://github.com/muneeb12011/zuvo/issues).

Most assistants answer questions. **Zuvo finishes the job.** It is a voice-first agent that sees your screen,
drives the mouse and keyboard, works in Chrome, reads and writes your email, runs code, and reports back, in
English, Urdu or a mix of both. It's built like infrastructure rather than a demo. Every action is planned,
checked against a policy engine, logged to a tamper-evident journal, proven by an independent checker, and
can be undone where that's possible.

<table>
<tr>
<td width="50%" valign="top">

### Say it once

> *"Show me tomorrow's important emails."*

Zuvo ranks the day's mail in code (people over robots, interviews and client requests over newsletters),
pulls the **apply links** out of job and client emails, and tells you the three that matter and why.

</td>
<td width="50%" valign="top">

### It does the busywork

> *"Email the founders of Nimbus and Kora about freelance work."*

It finds their real addresses in your mail history and writes one email per person. A code check catches the
wrong name, filler, repeats and anyone you already emailed. Then one card shows every email before anything
is sent.

</td>
</tr>
</table>

## See it work

<div align="center">

<img src="docs/media/zuvo-email-demo.gif" alt="Zuvo reading a messy typed request, ranking tomorrow's emails, then drafting founder emails behind an approval card" width="360">

<sub>The real HUD. A messy request (<i>"opne gmial and show me tomorow emials"</i>) is read as
<i>"open gmail and show me tomorrow emails"</i>, the inbox is ranked, then two founder emails wait for approval.</sub>

<br><br>

| Understands what matters | Plans, then shows every step | Asks before it reaches people |
|:---:|:---:|:---:|
| <img src="docs/media/important-emails.png" width="260" alt="Important emails for tomorrow"> | <img src="docs/media/plan.png" width="260" alt="Plan and tool steps"> | <img src="docs/media/approve-card.png" width="260" alt="Approval card for two emails"> |

</div>

---

## What it can do

<table>
<tr><td width="33%" valign="top">

**🖥️ Operates the whole PC**<br>
Apps, windows, files, settings, PowerShell, Office documents. It reads the screen through Windows UI
Automation first and falls back to OCR. Clicks are grounded and calibrated to your display. Common commands
skip the AI entirely ("open Notepad" took **0.64 s** on a real PC).

</td><td width="33%" valign="top">

**🌐 Works the web, in your Chrome**<br>
Search, read, fill forms, compare. It reads LinkedIn and Facebook feeds as text, ranks people and posts by
fit, and writes a personal message for each person. It stays on the page you scoped it to.

</td><td width="33%" valign="top">

**📬 Runs your inbox and calendar**<br>
Important mail by day, job and client mail with its apply links, personal outreach in batches, replies in
thread, free slots, invites, meeting-clash drafts. It all goes through the real Gmail and Calendar APIs, not
the screen.

</td></tr>
<tr><td valign="top">

**🎙️ Talks like a person**<br>
Wake word, streaming replies, barge-in, English, Urdu and Roman Urdu. It ignores its own echo and other people
talking nearby, and fixes typed typos before acting on them.

</td><td valign="top">

**🧠 Learns you**<br>
Long-term memory, "show me once" skills, a job/lead fit model that learns from what you keep and skip,
standing rules ("Chrome only"), a daily briefing, feeds ranked by what you open, and a career roadmap mentor.

</td><td valign="top">

**👩‍💻 Works on code**<br>
Indexes a codebase, edits with diffs and approval, runs tests, does git with push and pull guarded,
and explains a CI failure the moment it happens.

</td></tr>
<tr><td valign="top">

**👥 Puts a team on big jobs**<br>
Parallel agents with a screen lease, so only one of them touches the mouse at a time. With two or more AI
providers set up, one model checks another's answer.

</td><td valign="top">

**📡 Notices before you ask**<br>
GitHub, RSS and page watches, Gmail, Calendar, Slack and Discord feed one event store. Alerts follow quiet
hours, snooze and dedupe rules, and related events are linked (a failed deploy plus the email about it).

</td><td valign="top">

**📱 Lives on your phone too**<br>
A paired phone app (QR, per-phone tokens, Web Push) to send tasks, approve cards and get urgent alerts over
your Wi-Fi or Tailscale.

</td></tr>
</table>

---

## How it's built

<img src="docs/media/how-it-works.svg" alt="One request: say or type, understand, plan, act, check the risk, prove it, tell you" width="100%">

```mermaid
flowchart LR
    subgraph PC["Your PC (everything runs locally)"]
      HUD["Electron HUD<br/>TypeScript"] <-->|"WebSocket, token-auth,<br/>localhost only"| API["FastAPI backend"]
      API --> Loop["Agent loop<br/>plan · act · observe"]
      Loop --> Fast["Fast path +<br/>compiled skills"]
      Loop --> Tools["60+ tools<br/>UIA · OCR · Chrome · files · shell · code"]
      Loop --> Gate{"Policy engine<br/>capabilities · provenance · scope"}
      Gate -->|approve| Card["Approval card<br/>HUD or phone"]
      Loop --> Proof["Independent checker<br/>(separate process)"]
      Loop --> Store[("memory · traces · replay log<br/>audit chain · undo journal")]
    end
    Loop <-->|"failover"| LLM["Claude · Gemini · GPT · Groq<br/>Mistral · OpenRouter · Ollama"]
    Tools <--> SaaS["Gmail · Calendar · Slack · GitHub<br/>Notion · Telegram · HubSpot · MCP"]
    Phone["Phone PWA"] <-->|"paired, LAN or Tailscale"| API
```

### Engineering highlights

| | What it is | Why it matters |
|---|---|---|
| **Capability tokens** | An HMAC token derived in code from *your* words for each request: which apps, sites and files this task may touch. | A web page can't widen what the agent is allowed to do. |
| **Provenance ledger** | Every value is traced back to where it came from (you, a file, a web page, an email). | An instruction hidden in an email is data, not an order. **66 of 66** red-team attacks blocked. |
| **Proof of work** | Risky file and form work is rehearsed in a sandbox. A separate checker process then judges the result against strict evidence. | No false "done". "Sent" claims need a cleared message box or an API receipt. |
| **Action contracts** | Before and after conditions for every tool, checked in code. | Catches the click that did nothing and the message that never left. |
| **Replay and chaos** | Each run is recorded as an event log that can be replayed. A fault harness breaks providers, the network and the UI on purpose. | Regressions become tests. Resilience has a score, not a vibe. |
| **Observability** | Each request gets a span tree with tokens, cost, latency and screenshots, shown in the Trace view. | You can see exactly why it did what it did. |
| **Self-healing** | A backend watchdog, supervised tasks, HUD reload, provider failover and plain-language errors. | It keeps running for days. |
| **Fast path and prompt cache** | Common commands skip the model. Stable prompt rules are cached, and tool groups load only when needed. | Sub-second simple actions and smaller prompts. |
| **Typo-tolerant input** | Typed requests are fixed against command words. About 2,250 real English words and Roman Urdu are never changed. | "opne gmial" just works, and "clone" or "kholo" are never changed. |

Deep dives: [Injection defense](INJECTION-DEFENSE.md) · [Scope lock](SCOPE-LOCK.md) ·
[Screen grounding](GROUNDING.md) · [Contracts](CONTRACTS.md) · [Replay](REPLAY.md) · [Chaos](CHAOS.md) ·
[Observability](OBSERVABILITY.md) · [Intelligence](INTELLIGENCE.md) · [Knowledge](KNOWLEDGE.md) ·
[Email](EMAIL.md) · [Steering](STEERING.md) · [Phone](MOBILE.md)

---

## Safety is enforced in code

An agent that can use your computer needs limits it can't talk its way out of.

| | |
|---|---|
| **Asks first, always** | Sending, posting, paying, deleting, installing and calendar invites show an **Allow / Don't** card, even in "work without asking" mode. Every recipient and the exact text are on the card. |
| **Right person, once** | Before a personal message is typed or sent, code checks the chat on screen and the greeting name. People already contacted are skipped, and no two people get the same text. |
| **Stops instantly** | Say "stop" or "ruko", press **Ctrl+Alt+X** or **Esc**, or slam the mouse into a corner. |
| **Undoes** | File writes, settings, reminders, notes, memories, routines, layouts, clipboard and volume. Anything it can't undo, it says so. |
| **Can't edit itself** | The policy engine refuses any tool call that touches Zuvo's own safety code or records. |
| **Leaves a trail** | Every action, approval and refusal goes into a hash-chained, HMAC-signed log. Editing a line is detected. |
| **Keeps keys sealed** | API keys and sign-ins are encrypted with Windows DPAPI and scrubbed from every log, tool result and crash report. |
| **Collects nothing** | No account, no Zuvo server, no telemetry. See [PRIVACY.md](PRIVACY.md). |

---

## What's new in 4.0.0-beta.2

- **AI keys work on new PCs.** A key typed in Settings or in first-run setup is used straight away, with no
  switch to tick and no Ollama needed. First-run setup lets you pick any AI provider, and every saved key acts
  as a backup brain when another one hits its limit.
- **Fits Groq's free plan**, so a key that passes Test also answers real chats.
- **Office and sales work:** Excel, Word and PDF files, invoices and quotes, entry into company software, saved
  jobs, Outlook email without screen clicking, and HubSpot/CRM import files. See [OFFICE-SALES.md](OFFICE-SALES.md).
- **Zuvo.exe:** the program file is renamed from Jarvis.exe. Your settings and data are kept.
- **Small fixes reach the screens too**, without a new installer.
- **Proper Urdu** replies and voice in Urdu mode, plus HUD fixes and lighter drawing on low-end PCs.
- **First macOS and Linux builds** (experimental, see below).

---

## Install

Download the file for your computer from the [latest release](https://github.com/muneeb12011/zuvo/releases/latest):

| Computer | File | Status |
|---|---|---|
| Windows 10/11 (64-bit) | `Zuvo-Setup-<version>.exe` | Main platform, used daily |
| macOS, Apple Silicon (M1 and later) | `Zuvo-<version>-mac-arm64.dmg` | Experimental, not yet tested on a real Mac |
| macOS, Intel | `Zuvo-<version>-mac-x64.dmg` | Experimental, not yet tested on a real Mac |
| Linux (64-bit) | `Zuvo-<version>.AppImage` | Experimental, not yet tested on a real desktop |

The beta builds aren't code-signed yet, so the first start needs one extra step:

- **Windows:** run the `.exe`. If Windows shows **"Windows protected your PC"**, click **More info**, then
  **Run anyway**. It updates itself after that.
- **macOS:** open the `.dmg` and drag Zuvo to Applications. The first time, **right-click Zuvo and choose
  Open**, then confirm. Allow microphone and accessibility access when asked.
- **Linux:** make the file executable and run it: `chmod +x Zuvo-*.AppImage && ./Zuvo-*.AppImage`.

Then:

1. Accept the license and privacy page. The first start sets up a private Python (a few minutes, once).
2. Pick a brain: paste a key for Gemini (free tier), Claude, OpenAI, Groq and others, or use Ollama locally.
3. Say **"Hey Zuvo"**.

**Needs:** about 3 GB of disk space and internet the first time. On Windows, your data lives in
`%APPDATA%\Jarvis` and survives updates. The [user guide](GUIDE.md) covers the first ten minutes.
[PLATFORM.md](PLATFORM.md) says exactly what has been tested on each system and what is switched off on
macOS and Linux.

<details>
<summary><b>From source</b></summary>

```powershell
git clone https://github.com/muneeb12011/zuvo.git
cd zuvo
setup-jarvis.bat      # once: installs everything (log: setup.log)
start-jarvis.bat      # starts Zuvo; also restarts it
build-installer.cmd   # builds frontend\release\Zuvo-Setup-<version>.exe (signed if a certificate is set, see LAUNCH.md)
```
</details>

<details>
<summary><b>Models</b></summary>

`LLM_PROVIDERS` is tried in order, and a provider that's rate-limited or down is skipped automatically.
Claude and Gemini get prompt caching. Groq, Mistral, OpenRouter, Together and any OpenAI-compatible API work as
backups. **Ollama** keeps everything on your PC.
</details>

<details>
<summary><b>Plug anything in</b></summary>

- **Connections** (Settings > Connections): Google (Gmail, Calendar, Sheets), Slack, Notion, GitHub, Telegram,
  WhatsApp Business, Discord and HubSpot. Keys are checked before they're saved and stored encrypted.
- **MCP servers**, **HTTP actions** and **Python plugins** go in `backend/integrations.json` and
  `backend/plugins/`, with no core changes.
- **Drive it from outside:** `POST /api/command` with the `X-Jarvis-Token` header, or drop a `.txt` in
  `backend/inbox/`.
</details>

<details>
<summary><b>Development</b></summary>

```powershell
cd backend
venv\Scripts\python -m pip install -r requirements-dev.txt
venv\Scripts\python -m pytest          # 1,700+ tests; none touch your mouse, keyboard or screen
cd ..\frontend\ui-test; npm test       # HUD suites in jsdom
```

The repo has three parts: `backend/` is the Python agent, `frontend/` is the Electron HUD and
`installer/` is the NSIS installer and bootstrap. `mobile/` is the phone app source.
</details>

---

## Honest limits

- **Best on Windows.** Screen control depends on Windows UI Automation and Windows APIs. The macOS and Linux
  builds are experimental: tools that can't work there are switched off and Zuvo says so. See
  [PLATFORM.md](PLATFORM.md).
- **Slower than you at long click-throughs.** Every step is look, decide, act, check. It wins on work you'd
  rather not do.
- **Some actions can't be undone** (a sent email, a shell command), and Zuvo says which.
- **Free AI tiers run out.** Add a second provider and failover covers it.
- **Beta, and not code-signed yet.** Windows SmartScreen warns on install, and macOS needs right-click > Open
  the first time, until certificates are in place.
- **Sites change.** LinkedIn and Facebook work is read as text and checked in code, but a redesign can still
  break a step. Zuvo stops and says so instead of guessing.

<div align="center">
<br>

Built by [Muneeb](https://github.com/muneeb12011) · [License](LICENSE) · [Privacy](PRIVACY.md)<br>
<sub>Use it responsibly, and follow the terms of any site you point it at.</sub>

</div>
