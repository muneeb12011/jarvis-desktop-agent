<div align="center">

# Zuvo

**NOT PRODUCTION READY, SOON**<br>

**A voice first AI agent that uses your Windows PC the way you do.**<br>
If you can do it with a mouse, a keyboard or a command line, Zuvo can too.

[![Latest release](https://img.shields.io/github/v/release/muneeb12011/jarvis-desktop-agent?label=download&style=flat-square&color=0ea5e9)](https://github.com/muneeb12011/jarvis-desktop-agent/releases/latest)
![Windows 10/11](https://img.shields.io/badge/Windows-10%20%2F%2011-0078d4?style=flat-square)
![Python](https://img.shields.io/badge/backend-Python-3776ab?style=flat-square)
![Electron](https://img.shields.io/badge/panel-Electron%20%2B%20TypeScript-47848f?style=flat-square)
![Tests](https://img.shields.io/badge/tests-970%2B%20passing-22c55e?style=flat-square)

[**Download**](https://github.com/muneeb12011/jarvis-desktop-agent/releases/latest) ·
[What it does](#what-it-does) ·
[Install](#install) ·
[Integrations](#plug-anything-in) ·
[Roadmap](ROADMAP.md)

<!-- Add a screenshot or GIF of the panel here: docs/panel.png -->

</div>

---

## Why this exists

Most assistants answer questions. Zuvo finishes the job.

Say *"Zuvo, find the PDFs I downloaded this week and open the newest"* and it
searches the folder, opens the file and tells you which one it picked. Say
*"research the companies hiring React devs in Lahore and make me a list"* and it
goes off to do that in the background while you keep working.

Three ideas shape everything in it:

1. **It shows its receipts.** Before touching your real files it rehearses on
   shadow copies (or in a throwaway browser for web forms), an independent
   checker in its own process judges the evidence, and only what you approve on
   the proof card (PC or phone) is applied. Live actions still get a skeptical
   second look, and a missed click is retried once, then reported plainly.
2. **Everything it does can be taken back.** Before changing a file, setting,
   reminder or window layout it saves what was there. "Undo that" works.
3. **Your PC stays yours.** Speech recognition, screen reading, meeting
   transcripts and your activity history all stay on your machine. The AI
   model only sees what a request needs, and you can run the model itself
   locally too: Zuvo works with **Ollama**, so nothing has to leave your PC.

---

## What it does

### Proves its work, and gets faster every time (Proof of Work)

Every other assistant says "done!" and you hope it's true. Zuvo rehearses,
proves, and compiles what it does:

1. **Rehearse.** File changes (write, move, copy, rename, tidy, add rows) land in
   a shadow copy of just the files and folders involved, never your real ones.
   Web forms are filled in a throwaway copy of Zuvo's browser profile, and
   whatever the page tries to send is held back and recorded.
2. **Prove.** A separate checker process, ideally on a different AI model, gets
   only your request and the evidence it gathers itself: exact diffs, hashes,
   table row counts, before/after pictures, the screenshot of the filled form
   and the exact data it would send. It never sees Zuvo's own "Done!". Hard
   facts are checked in code first (nothing changed, empty files, deletes,
   overwrites), and a fail sends Zuvo back to fix it in the sandbox once.
3. **Commit.** One proof card replaces a string of popups: verdict, reasons,
   diffs and pictures, Approve or Reject, in the HUD or on your phone (push
   notification). Approving applies exactly what was checked: if your real
   files changed since the rehearsal, or the sandbox changed after the check, it
   refuses. Deletes go to the undo trash, and "undo that" reverses the whole
   commit. Every rehearsal and decision is in the signed action log.
4. **Compile.** After the same kind of request has worked three times, Zuvo
   turns it into a script with no AI in it: values that changed are traced back
   to the words of each request ("move {file} into the {folder} folder"), and a
   value it can't explain means it won't compile (no guessing). A new script's
   first run is always rehearsed and checked; then it's trusted, routed before
   the model, and runs in a second or two, the same way every time.
5. **Benchmark.** 41 real tasks (file organizing, data entry, code edits, form
   filling on a local test site) run through the whole loop with your model.
   Receipts > Speed shows the success rate and speed curve, compiled shortcuts
   and how often the checker agreed with the real outcome. Run it on demand or
   each night at 03:00 when the PC is idle.

Settings > Proof of work: **When it matters** (default: rehearse file changes
that would otherwise ask, anything you say "rehearse" / "dry run" about, and
every routine or trigger), **Always**, or **Off**. `JARVIS_PROOF_AUTOCOMMIT=on`
applies passed rehearsals that only add new files without asking.

### Shows its work: request traces
Every request gets one trace: speech to text, each model call (and each provider
it fell back through, with tokens and estimated cost), every tool, rehearsal,
check, commit and the speech that answered. The **Trace** button in the header
replays a request step by step with per-step latency, filters to failures, and
exports one request as a checksummed JSON file. Detectors raise an alert when a
step is slow, the same step keeps failing, or a provider keeps flapping between
working and failing. Stored on this PC only (`traces.db`, 7 days / 64 MB);
keys, passwords, e-mail addresses and what you type are never saved. Settings >
Request traces turns it off. Details: [OBSERVABILITY.md](OBSERVABILITY.md).

### Can't be steered by what it reads
Pages, PDFs, spreadsheets, file names, the clipboard, posts and emails are data,
never orders. Every piece of text carries where it came from and how far it can
be trusted; each request gets a signed, short-lived permission derived from your
own words ("summarize this PDF" may read that one file and nothing else); and a
deterministic policy engine, outside the AI, decides allow / ask / refuse for
every step. A command, message, purchase, install, delete, overwrite or setting
change whose details came from outside content is refused when that content was
giving orders, and otherwise asks you first, showing where it came from (even in
"work without asking"). Text saved to notes or memory while reading the web stays
tainted later. A red-team set of 66 attacks (hidden, encoded, look-alike letters,
Urdu and Roman Urdu) runs in Receipts > Speed & benchmark. Details:
[INJECTION-DEFENSE.md](INJECTION-DEFENSE.md).

**Finding clients and jobs.** Lead finding scores every post against what you want
(clients or jobs, remote or on-site, your city, your words), drops people selling
their own services, keeps scrolling a feed until it has enough good ones, suggests
other searches when results are thin, and learns from the leads you keep or skip.
Every message still goes through the review card. Details: [LEAD-FIT.md](LEAD-FIT.md).

**Clicks that land where they should.** One module turns the AI's point into real
pixels for every screen, scale (100%-200%) and monitor layout. Zuvo measures where its
clicks really land (a 3-second test window when you're away, or Settings > Clicks) and
corrects for it. A click off the screen, outside the window it's working in, or on
Zuvo's own window is refused with the reason, never pulled onto the edge. Every click
is logged with the AI's point and the real pixels. Details: [GROUNDING.md](GROUNDING.md).

### Controls the whole PC
Opens apps, clicks, types, manages windows and files, runs PowerShell, controls
media, volume, brightness, power and the clipboard. It reads each app's real
buttons through Windows UI Automation. In apps that don't expose any (games,
canvas tools, remote desktops), **pixel eyes** numbers the text and icons it
finds on screen, so it clicks "Export" by position instead of guessing.

### Understands your code
Point it at a project folder (or drag the folder onto the panel) and it builds
a local index: files, languages, layout, scripts, tests, and every function and
class. Then ask *"where is login handled?"*, *"what does checkout do?"* or
*"rename this setting everywhere"*. Edits replace exact text, keep your line
endings, show you the diff and ask first, and *"undo that"* puts the file back.
It never commits, pushes or deletes unless you ask. Nothing leaves your PC.

### Takes your files and folders
Drag files or folders onto the panel, or use the paperclip and folder buttons:
documents and small text files are read with your request, and a code folder is
indexed straight away. From the phone app, tap + to send any file to the PC; a
.zip arrives as a folder, so you can hand over a whole project.

### Works the web
Through a built-in Playwright integration it drives websites by their
structure: fills forms, follows links, reads pages. That is far more reliable
than clicking pixels, and it means anything you do in a browser (research,
outreach, posting, data entry) is something Zuvo can do for you. Risky actions
ask first, and you should read anything before it goes out under your name.

### Works while you work
Hand it anything long and it runs as a **background job**: up to three at once,
each with a live step and a cancel button. Jobs never touch your mouse or
keyboard, so they never fight with you.

### Runs on its own
**Routines** are automations written in plain English:

| Trigger | You say |
|---|---|
| Time | "Every weekday at 9, brief me and open my standup notes." |
| Interval | "Every hour, remind me to stretch." |
| An app opens | "When I open VS Code, play my focus playlist and set volume to 25." |
| A file lands | "Whenever a PDF lands in Downloads, tell me what it is." |
| A page changes | "Check the PS5 page every 30 minutes and tell me when it says in stock." |
| Startup | "When Zuvo starts, tell me today's reminders." |
| A name | "Make a routine called wrap up that saves my workspace and summarises my day." |

### Knows your work
It keeps a private **activity timeline** (which app and window you were in, idle
time skipped, deleted after 30 days) so you can ask *"how long was I in VS Code
today?"* or *"find that video I watched on Monday."* It also keeps profiles of
the **people and projects** in your life, including promises in both directions:
*"I promised Ali the API docs by 5pm"* sets the reminder, and *"who's waiting on
me?"* lists what you owe.

### Notices before you ask
**Heads-up** (off until you enable it) watches developer apps for text only,
never screenshots. When an error appears in a terminal or editor, a card
explains it in one sentence with a **Help me fix** button. It also catches
finished downloads and frozen apps. Each error is offered once, with a
one-minute cooldown, and it stays quiet while Zuvo is working.

### Learns a task by watching you once
Say *"Zuvo, watch me"* and do the task yourself: open the app, click, type, save. Press **Ctrl+Alt+R** when
you're done. Zuvo keeps *which* controls you used (their names and IDs from Windows UI Automation, not screen
positions) and turns the values that change into questions, so *"do the invoice skill for Sara, 7000"* replays
it in seconds, even after the window moved. Nothing typed into a password box is ever recorded; the replay
pauses there for you.

After any task Zuvo did itself, *"save that as a skill"* keeps its successful steps (its mistakes and
look-arounds are dropped). Next time it runs without asking the AI model at every click, so it is fast and free.
If a step can't be found, it stops at that exact step and Zuvo finishes the rest. Skills still ask before any
step that would normally need your approval. Settings > Skills lists, runs, renames and deletes them.

### Remembers what was on your screen (opt-in)
Switch on **Screen recall** in Settings and Zuvo keeps the *text* of the window in front (read locally with
Windows' own OCR; the picture is thrown away), so you can ask *"what was that price I saw this morning?"* or
*"find the error I had in the terminal an hour ago."* Password managers, private and incognito windows, banking
and sign-in pages, and any app or word you exclude are never read. Kept 14 days, one click forgets it all.

### Takes meeting notes
*"Take notes on this call."* Zuvo transcribes your mic as **You** and what the
PC plays as **Them**, locally with Whisper. *"Stop the meeting"* writes a
summary, decisions and action items, and one click turns your items into
reminders and other people's into things owed to you. Audio is never saved.
Tell people they're being transcribed.

### Fixes text anywhere
Select text in any app, press **Ctrl+Alt+Space**, and choose: explain,
summarise, fix, rewrite, shorten, make casual, translate (English ⇄ Urdu), draft
a reply, or type your own instruction. **Replace selection** pastes the result
back over the original and restores your clipboard.

### Learns from you
Teach it by talking to it. *"Remember I prefer VS Code over everything else."*
*"Call me boss."* A routine, a workspace, a profile for someone you work with:
each one is saved and used from then on, so you explain less every week and it
does more of the work your way. The more you teach it, the better it fits you.

It learns by building a memory of you on your own PC, not by retraining the AI
model. You stay in control: *"what do you know about me?"* shows it, and
*"forget that"* removes it.

### Remembers workspaces
Arrange your windows, say *"save this as my coding workspace."* Later *"set up
coding"* relaunches what's closed and puts every window back where it was.

### Talks back like a person
**Talk mode** is a one on one conversation with Nova, the figure in the Talk view. Replies are streamed and
spoken sentence by sentence, so the first words come out in about a second. You can talk over it to cut in.
With a Groq key it hears you through hosted Whisper, which is faster. If one AI stops answering, the next one
takes over before it starts speaking. Add your own names and terms under Settings > Listening > "Words I use"
so it spells them right.

### Types what you say, anywhere
Press **Ctrl+Alt+D** in any app and speak. Zuvo adds punctuation, removes filler words and pastes the text
where your cursor is.

### Reads your documents and remembers your clipboard
It reads Word, Excel, PowerPoint, PDF, OpenDocument and RTF files, and it can search inside all of them.
*"What did I copy ten minutes ago?"* works too. It keeps your last 40 clips in memory only, skips passwords and
password managers, and can put any of them back.

### Does data entry
Give it a CSV, a spreadsheet, a document or pasted text. It checks the data for problems, matches the columns
to your form or sheet, then types the rows in and reads each one back. It can also fill desktop forms field by
field. The phone app has a Data entry card for this.

### Comments on posts for you
*"Facebook is open, find the latest posts from people hiring and comment on 10 of them."* Zuvo reads the
feed as text, scrolls by itself until it has 10 matching posts, and writes a different comment for each one.
It shows you every comment and **asks once for the whole batch**. Then it posts them right in the feed. This
works on Facebook, Instagram, LinkedIn, X, Reddit and Hacker News. Replies on X go through its API when X is
connected. Pages can't give Zuvo orders: anything a page says is treated as text, never as an instruction.

### Puts a team on big jobs
For a big request, Zuvo splits the work into up to five parts and runs them **in parallel**. Only one part
uses the screen at a time, and your own requests always go first. Each part shows as a live card in the panel.
With two or more AI providers set up, the parts run on different providers, and another provider checks the
combined answer (see *AI team mode* below).

### Remembers you long term
Facts, preferences, people, projects and past tasks are kept in a local memory that it searches in
milliseconds (and by meaning, if Ollama is installed). It never stores secrets. When something changes
(*"I work at X now"*), the old value is replaced. Settings > Memory lets you search, edit, pin and forget
anything.

### Works on code like a developer
**Developer mode** opens projects in VS Code, starts new ones from templates, and maps a repo by how its files
depend on each other. It also explains PowerShell and handles git: status, diff, log, commit, branch, pull and
push. Commits skip `.env` and key files. Push and pull always ask first, and force-pushing to main is refused.

### Saves where you want
Settings > Save locations picks the folders for files, downloads, screenshots, meeting notes, exports and
attachments. *"Save it in Zuvo"* means your files folder.

### On your phone
Pair the **phone app** with a QR code (Settings > Phone). You can chat, talk, send files, watch jobs, approve
actions and get urgent alerts from anywhere through Tailscale, and each phone has its own key. The details are
in [MOBILE.md](MOBILE.md).

### Keeps itself running
If the backend crashes, it restarts on its own. If the panel freezes, it reloads. If a background loop fails,
it starts again after a pause. AI errors are explained in one plain sentence ("your Gemini quota is used up").
When one AI's safety filter refuses a page, Zuvo hides that page and asks another AI. It then forgets the
page, so your next request works.

### Looks the part
The panel uses the **Signal** look: ink black, a lime accent, tangerine while it's busy and aqua when it's
done, in the Geist font. The logo is a lime orb with an orbit ring. A small "working on your screen" view
shows the step and the time while Zuvo uses your PC.

---

## Trust model

An agent that can use your computer needs honest limits. Here are Zuvo's.

| | |
|---|---|
| **Asks first** | Closing apps, overwriting files, shell commands that change things, shutdown, and anything an integration marks destructive. An **Allow / Don't** card appears; ignore it for 60 s and nothing happens. |
| **Stops instantly** | **Ctrl+Alt+X**, **Esc**, the Stop button, or slamming the mouse into a screen corner. |
| **Undoes** | File writes (old version restored; files Zuvo created go to `backend\undo\trash`, never deleted), settings, reminders and timers, notes, remembered facts, routines, workspaces, window layouts, clipboard, volume. Backups are kept 7 days. |
| **Admits what it can't undo** | Shell commands, typing and integration calls. It says so instead of pretending. |
| **Stays local** | Whisper speech recognition, screen reading, meeting transcripts and the activity timeline. |
| **Shares with the model** | Only what a request needs. Heads-up sends just the last lines of an error. |

Ask *"what did you change today?"* to see the full journal.

---

## Install

### For users

1. Download `Zuvo-Setup-<version>.exe` from the
   [latest release](https://github.com/muneeb12011/jarvis-desktop-agent/releases/latest).
2. Run it. Windows may say **"Windows protected your PC"** because the installer
   isn't code-signed yet. Click **More info → Run anyway**.
3. First launch downloads a private Python and Zuvo's packages (about
   600 MB, a few minutes). Nothing touches your existing Python.
4. The setup wizard asks for your name, a free
   [Gemini API key](https://aistudio.google.com), a mic test, a voice and
   privacy choices.

**Needs:** Windows 10/11 (64-bit), about 3 GB free disk space, internet on first
launch. Your data lives in `%APPDATA%\Jarvis`, so updates never touch it.

If something fails, the log is `%APPDATA%\Jarvis\logs\install.log`, and
`check-jarvis.cmd` tests screen reading, audio devices, the speech model and
your key.

### From source

```powershell
git clone https://github.com/muneeb12011/jarvis-desktop-agent.git
cd jarvis-desktop-agent
setup-jarvis.bat      # once: installs everything, details in setup.log
start-jarvis.bat      # starts Zuvo; also works as a restart
```

To build your own installer: `build-installer.cmd` produces
`frontend\release\Jarvis-Setup-<version>.exe`.

---

## Talk to it

| How | What happens |
|---|---|
| Say **"Zuvo, …"** | Wake word. Works any time, panel hidden or not. |
| Say **"Zuvo"**, wait for the chime | Same, in two steps. |
| **Ctrl+Alt+J** | Opens the panel and listens straight away. |
| Type in the box | Text in; text (and voice, if the speaker icon is on) out. **↑** brings back your last message. |
| After a spoken answer | It keeps listening about 6 s for a follow-up. No wake word needed. |
| Talk over it | Say "stop" or "Zuvo, …" to cut it off mid-sentence. |
| **Ctrl+Alt+Space** | Text actions on the selected text. |
| **Ctrl+Alt+D** | Dictation anywhere: talk and the words are typed into the app you're in. Pause or press again to finish. Say "new line", "full stop", "question mark". |

### Things worth trying

- *"Brief me"*: time, weather, reminders, headlines
- *"What's eating my RAM?"* / *"How's my battery?"*
- *"Open Spotify and play something chill"* / *"Volume 30"*
- *"Open Notepad and draft a message to the team about tomorrow's standup"*
- *"Summarise this page"* / *"What's on my screen?"*
- *"In the background, go through my Downloads and tell me what's safe to delete."*
- *"Remember I prefer VS Code over everything else"* / *"Forget that I like tea"*
- *"Start with Windows"* / *"Speak a bit faster"* / *"Call me boss"*

---

## How it fits together

```mermaid
flowchart LR
    You([You: voice or text]) --> Panel[Electron panel<br/>TypeScript]
    Panel <-->|localhost| Backend[Python backend<br/>agent loop]
    Backend --> Local[On your PC<br/>Whisper · screen reading · memory.db · undo journal]
    Backend --> Model[LLM<br/>Gemini · OpenAI-compatible · Ollama]
    Backend --> Hands[Hands<br/>UI Automation · pixel eyes · shell · files]
    Backend --> Plug[Plug-ins<br/>MCP servers · HTTP actions · Python]
    Backend --> Check[Self-check pass]
```

- **Dynamic toolsets.** To keep requests small and fast, Zuvo sends the model
  only the tools a request needs: a core set, plus groups (files, windows,
  routines, activity, workspaces, each integration) switched on by keywords or
  when the model asks for them.
- **Model rotation.** The free Gemini tier has a *daily* cap per model, so
  Zuvo discovers every Flash model your key can use, rotates when one runs
  out, and remembers which answered last.
- **Everything is logged.** Every action lands in `backend/agent_log.db`.

---

## Plug anything in

Three ways, none of which touch Zuvo's core code. After a change, use
**Settings → Integrations → Reload** or say *"Zuvo, reload integrations."*
Secrets never go in the JSON: write `${NAME}` there and put `NAME=...` in
`backend/.env`.

### Connections (no file editing)

Settings > Connections plugs Zuvo into the apps you work in through their real APIs, so it reads and
writes them directly instead of clicking around the screen. Each card says where to get the key, and
Connect checks the key against the service before saving it.

| Service | What Zuvo can do |
| --- | --- |
| Google (one sign-in) | Gmail: search, read, draft, send, reply in thread. Calendar: agenda, free slots, book events with invites and Meet links. Sheets: find, read, append, export your leads. |
| Slack | List channels, read a channel, post or reply in a thread. |
| Notion | Search, read pages and databases, create pages (also as database rows), append. |
| GitHub | Your PRs waiting for review, your open PRs and issues, notifications, read an issue/PR with comments, open issues, comment. |
| Telegram | Message yourself (phone pings) or a chat from your own bot; read what people sent the bot. |
| WhatsApp Business | Send texts and approved templates from your business number (Meta Cloud API). |
| Discord | Post to a channel through a webhook. |
| HubSpot CRM | Find and add contacts, copy a saved lead into the CRM. |

How it stays safe:

- Keys live in `connections.vault` in the data folder, encrypted with your Windows account (DPAPI). They
  never go in `.env`, never come back to the HUD (it only sees `••••1a2b`), and are scrubbed from every
  tool result and error.
- Anything that reaches other people (send an email, post in Slack, calendar invites, issues, WhatsApp)
  always asks first, even in "work without asking" mode, and the card shows exactly what goes out.
  Drafts and rows in your own sheet ask the normal way. Reads never ask.
- Text other people wrote (emails, messages, issues) is passed to the model fenced as data, so an email
  that says "ignore your instructions" is just text.
- Google uses OAuth with PKCE and your own client ID; Zuvo never sees your password. Only the refresh
  token is stored.
- One pooled connection per service with hard timeouts and a response size cap; failed sends are never
  retried, so nothing goes out twice.

### 1. MCP servers
[Model Context Protocol](https://modelcontextprotocol.io) is the standard AI
connector format. GitHub, Notion, Slack, Google Drive, Home Assistant, Postgres
and hundreds more ship one. Add it to `backend/integrations.json`:

```jsonc
"mcp_servers": {
  "github": {
    "enabled": true,
    "url": "https://api.githubcopilot.com/mcp/",
    "headers": { "Authorization": "Bearer ${GITHUB_TOKEN}" }
  },
  "files": {
    "enabled": true,
    "command": "npx",
    "args": ["-y", "@modelcontextprotocol/server-filesystem", "C:\\path\\to\\folder"]
  }
}
```

Options: `confirm` (`"auto"` asks for anything destructive, `"always"`,
`"never"`), `only_tools` to expose a subset, plus `env`, `cwd` and `timeout`.

### 2. HTTP actions
Any API or webhook, described once and called by name:

```jsonc
"http_actions": [{
  "enabled": true,
  "name": "lights",
  "description": "Turn a Home Assistant light on or off.",
  "method": "POST",
  "url": "http://homeassistant.local:8123/api/services/light/{action}",
  "headers": { "Authorization": "Bearer ${HA_TOKEN}" },
  "body": { "entity_id": "{entity_id}" },
  "params": {
    "action": { "type": "string", "enum": ["turn_on", "turn_off"] },
    "entity_id": { "type": "string" }
  },
  "confirm": false
}]
```

`{param}` placeholders are filled in by Zuvo. Use `body_text` for plain-text
APIs. Ready-made examples (phone notifications, n8n, Home Assistant) are in
`integrations.json`, switched off.

### 3. Python plugins
Drop a `.py` file in `backend/plugins/`. Copy `_template.py` to start;
`dictionary.py` is a working example.

```python
from app.tools import tool

@tool("crypto_price", "Current price of a cryptocurrency. Use for 'what's bitcoin at'.",
      {"coin": {"type": "string"}}, ["coin"])
def crypto_price(coin: str) -> str:
    ...
```

### Drive Zuvo from outside

Phone shortcuts, Stream Deck, n8n, scripts and CI can all send it commands:

```powershell
$h = @{ "X-Jarvis-Token" = "<JARVIS_AUTH_TOKEN from backend/.env>" }

# Run a command and get the answer back
Invoke-RestMethod -Method Post http://127.0.0.1:8000/api/command -Headers $h `
  -ContentType "application/json" -Body '{"text": "lock my pc", "wait": true}'

# Make Zuvo announce something
Invoke-RestMethod -Method Post http://127.0.0.1:8000/api/notify -Headers $h `
  -ContentType "application/json" -Body '{"text": "Build finished"}'
```

Or with no code: drop a `.txt` file into `backend/inbox/`. Zuvo runs it as a
command and appends the answer to `backend/inbox/replies.log`. Point a
OneDrive or Dropbox folder at it and you can command your PC from your phone.

---

## Models

Set in `backend/.env`. `LLM_PROVIDERS` is tried in order; a rate-limited
provider is skipped automatically.

- **gemini**: free key from [aistudio.google.com](https://aistudio.google.com).
- **openai**: any OpenAI-compatible API. A good free backup is
  [Groq](https://console.groq.com):
  ```ini
  LLM_PROVIDERS=gemini,openai
  OPENAI_BASE_URL=https://api.groq.com/openai/v1
  OPENAI_API_KEY=gsk_...
  OPENAI_MODEL=<a tool-capable model from console.groq.com/docs/models>
  OPENAI_VISION=false
  ```
- **ollama**: run local models on your own PC. Fully private, no API key, no
  quota. Install [Ollama](https://ollama.com), pull a tool-capable model, and
  add `ollama` to `LLM_PROVIDERS`. Best with a GPU: on a CPU-only machine each
  step can take minutes and the model holds several GB of RAM.

Useful switches: `JARVIS_VERIFY=off` (skip the self-check),
`JARVIS_PIXEL_EYES=always|auto|off`, `JARVIS_WHISPER_MODEL=small` and
`JARVIS_MEETING_LANGUAGE=auto` (for Urdu or mixed-language calls),
`JARVIS_HUD_CAPTURABLE=1` in `frontend/.env` (lets you screenshot the panel).

---

## Honest limits

- **Windows only.** It leans on Windows UI Automation and Windows APIs.
- **Free Gemini runs out.** The free tier has daily quotas. Rotation helps, and
  a Groq key as backup covers the rest.
- **Slower than you at long click-throughs.** Every step is look, decide, act,
  check. It wins on tasks you'd rather not do, not on speed.
- **Not code-signed yet.** Windows SmartScreen will warn on first run.
- **Some things can't be undone**, and Zuvo tells you which.
- **Proof of work covers files and web forms.** Screen clicks in desktop apps,
  shell commands and integrations still run live (with approvals and the
  self-check); the proof card lists anything that ran live. Folders too big to
  mirror (over ~3,000 files) are copied only where touched, and a commit that
  would move one of those is refused. Windows Sandbox (.wsb) for full isolation
  is on the roadmap.
- **Injection defense can over-ask.** After Zuvo reads outside content in a
  request, overwriting a file, saving a note or changing a setting asks once,
  and a read-only request ("summarize ...") refuses anything that changes
  things. Values are traced by copying and word overlap: a heavily reworded
  instruction can slip past the argument check (the request-level check still
  asks), and the red-team score assumes your own tool rules are not stricter.
- **Trace costs are estimates.** They come from a built-in price table; a model
  that isn't in it shows "cost unknown" rather than a guess, and free tiers show
  list price. Token counts are what each provider reports.
- **The shadow browser needs Playwright** (installed with the requirements; it
  uses your installed Edge). Sites you need to be signed in to use Zuvo's own
  browser profile, not your everyday one.

Where it's heading is in [ROADMAP.md](ROADMAP.md): more reliable clicking in
apps Windows can't read, a meeting copilot, and a one-click installer.

---

## Troubleshooting

| Symptom | Fix |
|---|---|
| "I can't reach my language model" | Check your internet first. Otherwise every Gemini model is out of quota: add a Groq key. |
| Everything is slow or the PC freezes | Ollama is loaded in RAM. Remove `ollama` from `LLM_PROVIDERS`. |
| Panel says Offline | The backend isn't running. Run `start-jarvis.bat` and check `backend/logs/console.log`. |
| Mic does nothing | Windows Settings → Privacy → Microphone → allow desktop apps. The settings sheet shows a live mic meter. |
| Voice sounds robotic | The neural voice needs internet; the OS voice is the offline fallback. |
| An integration shows red | The error is under it in Settings, usually a missing token in `.env`. |
| Two copies fight | Both use port 8000. Close one before starting the other. |

Logs: `backend/logs/jarvis.log` (everything), `console.log` (backend startup),
`hud.log` (panel).

---

## Development

```powershell
cd backend
venv\Scripts\python -m pip install -r requirements-dev.txt
venv\Scripts\python -m pytest
```

900+ tests cover providers and Gemini model rotation, the agent loop (approvals,
Stop, dynamic toolsets, self-check retries), undo for every supported change,
background jobs, routine triggers, the activity timeline, tool safety rules,
integrations (a real MCP server over stdio, HTTP actions, plugins), meetings,
heads-up and memory. None of them touch your mouse, keyboard or screen.

Layout: `backend/` is the Python agent, `frontend/` is the Electron panel,
`installer/` bootstraps a clean machine.

---

<div align="center">

Built by [Muneeb](https://github.com/muneeb12011).<br>
Use responsibly, and follow the terms of any site or platform you point it at.

</div>

## Security hardening and AI team mode (2026-11-26)

- **API keys are encrypted** with Windows DPAPI in `keys.vault` (data folder). On the first start keys still in
  `.env` are moved there and their lines replaced by a comment; keys saved from Settings go straight to the vault.
- **Tool policy** (`backend/app/policy.py`, `tool_policy.json`): **Lock Zuvo** blocks every change until it is
  unlocked at the PC; your own per-tool or per-category `ask` / `block` rules; anything that sends, posts, pays or
  deletes through an integration always asks, and so do risky shell/power/download actions, even in
  "work without asking". Strict obedience (`JARVIS_STRICT_OBEDIENCE`, on): requests that came from a routine or a
  trigger can't run shell/system or integration changes without asking.
- **Tamper-evident action log** (`audit_log.jsonl`): every action, approval, refusal and phone control, each line
  HMAC-signed and chained to the one before, key protected by DPAPI. Editing or deleting a line is detected.
- **Security self-test**: Settings > Security > Run security check, say "run a security check", or
  `python -m app.selftest security`.
- **AI team mode** (`backend/app/crew.py`): with 2+ AI providers set up, a team's planner and merger run on the
  strongest one (Claude first), the parts run on different providers at the same time (each falls back to the
  others), and a *different* provider checks the combined answer against what the parts found and fixes it.
  `JARVIS_AI_TEAM=off`, `JARVIS_AI_TEAM_VERIFY=0`, `JARVIS_AI_TEAM_ORDER=anthropic,gemini,groq`.
- Phone additions are in MOBILE.md.
