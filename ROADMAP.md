# Jarvis roadmap

The goal: the desktop assistant people keep running all day, because it does
real work on *their* machine, privately, without them babysitting it.
Most assistants today are a chat box that can call a few APIs, or a
computer-use demo that clicks slowly through one task while you watch.
Jarvis's bet is the layer in between: always on, voice first, owns the
desktop, runs work in parallel, and is extensible by anyone.

## Shipped

| Area | What works today |
|---|---|
| Voice | Wake word, push-to-talk hotkey, local Whisper speech-to-text, neural voice, follow-up listening, interrupting |
| Brain | Native tool calling on Gemini, Claude, OpenAI, DeepSeek, Groq, OpenRouter and Ollama; pick, test and order them in Settings with no restart; automatic failover, Gemini model rotation, dynamic toolsets |
| Desktop control | 60+ tools (apps, windows, files, shell, media, power, clipboard, web), UI Automation numbered controls, vision fallback |
| Safety | Approval gate for risky actions, failsafe corner, full action log, rate limits, token auth; optional work-without-asking mode that only your own words can switch on and that never skips shutdown, bulk deletes, system changes or downloaded programs |
| Proactive | Reminders, timers, battery warning, spoken greeting with weather |
| Background jobs | Parallel delegated tasks with a plain-language activity log, pause and resume, a time limit, history that survives restarts, completion announcements, results fed back into chat |
| Routines | Plain-English automations on time, interval, app open, file arrival, web page change, startup, or by name |
| Activity timeline | Private window history: time per app, "what was I doing at 3", search past pages/files/videos |
| Workspaces | Save and restore full window layouts by voice |
| Text actions | Ctrl+Alt+Space on selected text in any app: fix, rewrite, translate, reply, paste back |
| Integrations | MCP servers (local + remote), HTTP actions, Python plugins, inbound API, file inbox |
| Undo | Journal with snapshots for every reversible change; "undo that", "undo all of that", Undo buttons in the panel |
| Self-check | Independent verification pass after changing tasks, one guided retry, honest failure reports |
| People & projects | Profiles, dated notes, promises both ways with automatic reminders, "catch me up on X" linked to the activity timeline |
| Heads-up | Opt-in: spots errors in terminals and editors, finished downloads and frozen apps, offers one line of help and a fix button |
| Pixel eyes | Numbered click targets from OCR text and icon shapes for apps without accessibility data |
| Meeting copilot | Local transcript of mic + call audio, summary, decisions, action items into reminders and promises |
| Light footprint | Below-normal priority, a frame-limited panel (about 10 fps idle, none when hidden), speech model released when idle and warmed when you speak, a script to measure CPU and RAM on your own PC |
| Files | Make folders, copy, move, rename, sort a folder by type or date, and download from a link, all undoable, never overwriting, never running what they download |
| Other AI tools | Finds Claude Code, Codex, Cursor and others on the PC, says which is working, stuck on a question for you or erroring, and can approve or interrupt one after you confirm |
| Dictation anywhere | Ctrl+Alt+D in any app: speak, and the words are typed at your cursor (Urdu too with a Groq key), with spoken "new line" / "full stop" |
| Documents | Reads PDF, Word, Excel, PowerPoint and OpenDocument files, and searches inside them ("which PDF mentions Ali?") |
| Show me once | "Watch me": do a task yourself once and Jarvis learns it as a skill: which controls you clicked (by name and AutomationId, not pixels), what you typed and pressed. Values that change (a name, an amount) become questions. Password boxes are never recorded |
| Instant replay | "Save that as a skill" after any task Jarvis did: its successful actions (not its mistakes) replay next time in seconds with no AI call per click, find each control again after windows move, and stop at the exact step that fails so Jarvis finishes the rest |
| Screen recall | Opt-in, text-only memory of what was on screen (never pictures), searchable: "what was that price I saw this morning?". Skips password managers, private windows, banking and sign-in pages, and apps you exclude; 14 days; one-click forget |
| Your code | Index any project folder locally (layout, scripts, tests, every function and class), answer questions about it with file and line, find where things are defined and used, and edit by exact replacement with a diff, your approval and undo; never commits, pushes or deletes unless asked |
| Send files | Drag files or folders onto the panel, or use the paperclip and folder buttons; small files are read with the request and code folders indexed. From the phone, + uploads any file to the PC and a .zip arrives as a folder |
| Clipboard history | Remembers the last 40 things you copied (never passwords or keys, memory only) and puts any of them back |
| Self-healing | Backend and HUD restart themselves after a crash; background loops restart; plain-language reasons when the AI can't answer |
| Learning | Keeps your standing instructions and distilled corrections as visible, removable rules, ranked per request; offers a routine for tasks you repeat across days |
| Installer | One-click Windows installer with private Python bootstrap, setup wizard, data kept across updates, self-test |

## Next

- Code signing for the installer (Windows SmartScreen warns on unsigned apps).
- Speaker names in meetings (diarization) instead of just You / Them.
- A community gallery for routines and plugins.

## Known gaps to fix first
- UI Automation numbered controls need verification on more apps (it
  currently falls back to vision on some windows).
- The text-action hotkey depends on the app supporting Ctrl+C/Ctrl+V.
- Background jobs can't use the GUI by design; GUI-heavy routines run
  through the same single mouse/keyboard thread as you, one step at a time.
