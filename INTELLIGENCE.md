# Zuvo Intelligence layer

Zuvo can watch the services you connected and keep a history of what happened there. Phase 2 (2026-11-28) added the foundation, Phase 3 GitHub, Phase 4 feeds and web pages, and Phase 5 alerts and the Intelligence section in Settings.

## Pieces

| File | What it does |
|---|---|
| `backend/app/connectors/base.py` | `EventSource` + `PollResult`: what a connection can watch. `scopes`, `revoke()`, `sources()` on `Connector`. |
| `backend/app/connectors/__init__.py` | On/off per connection (`connections_state.json`, key stays in the vault), on/off per watched source, `health()` (timed check), `status_of()` (connected / disabled / needs_sign_in / error / not_connected), `permissions()` derived from the actions, `disconnect()` asks the service to revoke where it can (Google), installable connections from `<data>/connectors/*.py`. |
| `backend/app/connectors/http.py` | `ApiError.retry_after` from Retry-After / rate-limit reset headers (`rate_wait`). |
| `backend/app/events.py` | `events.db`: normalized events, dedupe, UTC timestamps, source validation, retry with backoff + jitter, expiry (7 days), retention (30 days), recovery after restart, monitor cursors, single-monitor lease, webhook signature checks (GitHub HMAC, Slack v0). |
| `backend/app/monitor.py` | One supervised loop. It checks the sources that are due on its own thread pool (3 at once, 45 s limit each, and a source that hangs isn't started again until it returns). It honours what the service asks, backs off on failures, pauses a source whose key was rejected until the connection works again, and hands new events to handlers. |

## Rules

- Event text is untrusted data (provenance kind `integration`). It is never an instruction. Stored secrets are scrubbed before it is stored.
- Watching only reads. Anything that changes something still goes through the agent, the policy engine and approval cards.
- There is no model call per event. Handlers are plain code, and later phases call the model only where it helps.

## HUD / API (for later UI)

- WS actions: `connection_enable {id,on}`, `connection_health {id}`, `connection_watch {id,source,on}`.
- `GET /api/intel/status`, `GET /api/intel/events?limit&source&min_priority` (both need the Zuvo token).

## Adding a connection without touching core

Drop `<data folder>/connectors/myservice.py` with a `Connector` subclass (unique lowercase id, can't replace a built-in). Then restart or reload integrations. To remove it: Disconnect, delete the file, reload. Only use files you trust, because they run as Zuvo, just like `plugins/`.

## GitHub (Phase 3)

Settings > Connections > GitHub has a new box, **Repos to watch** (`owner/name, owner/name`, up to 20). It is shown and stored like the other GitHub settings, but it isn't a secret.

| Source | What becomes an event |
|---|---|
| `github:notifications` | Each unread notification thread that has new activity. Review requests, mentions, assignments and security alerts are high priority. This needs a **classic** token: fine-grained tokens can't read notifications, so Zuvo says so and checks only every 6 hours. |
| `github:repo/<owner>/<name>` | Issues opened/closed/reopened, PRs opened/merged/closed, reviews, comments, releases, finished Actions runs (failures are high priority), deployment statuses (failure/error is high priority). |

- The first check only takes a baseline, so old items aren't reported. Things you did yourself are skipped.
- Every request is conditional (ETag / If-Modified-Since). An unchanged answer is a 304, which GitHub doesn't count against the rate limit. `X-Poll-Interval` and rate-limit resets are respected.
- A rejected token pauses every GitHub source until Test or Connect works again.
- New read-only tools: `github_runs` (recent CI runs) and `github_run_failure` (the failed jobs and steps, plus the error lines from their logs). Log text is fenced as untrusted. Zuvo can explain a failure and suggest a fix. Changing code or re-running a deploy still asks first, through the normal approval cards.
- Token permissions for watching: Issues, Pull requests and Metadata read, plus **Actions read** and **Deployments read**.
- Webhooks: `github_watch.store_webhook(secret, headers, body)` checks `X-Hub-Signature-256` and stores deliveries under the same source and ids as polling, so a webhook and a poll of the same change are one event. **There is no public route yet.** Zuvo only listens on 127.0.0.1, and its Host guard rejects outside hosts. Exposing a webhook endpoint (for example through Tailscale Funnel) changes that security boundary, so it waits for your decision.
- Limit: logs bigger than 2 MB are cut at 2 MB (the HTTP client's cap), so an error at the very end of a huge log can be missed.

## Feeds and web pages (Phase 4)

`backend/app/watches.py` and the tools in `backend/app/tools/intel_tools.py`. Just ask, for example "watch the Python blog's RSS for 'security'" or "tell me when this page says In stock".

| Tool | What it does | Approval |
|---|---|---|
| `watch_feed(url, name, keywords, minutes, important)` | RSS 2.0, RSS 1.0 or Atom. New items become `feed.item` events. Items matching keywords get normal or high priority; other items are low. | asks |
| `watch_page(url, name, contains, minutes, important)` | Docs, changelogs, prices, job pages. A change becomes `page.changed` with the added and removed lines. With `contains`, only `page.match` / `page.unmatch` events. | asks |
| `list_watches`, `unwatch(watch_id)` | See or stop watches. Past events stay in the history. | unwatch asks |
| `recent_intel_events(source, min_priority, limit)` | Recent events from GitHub, feeds and pages, fenced as untrusted. | none |

- Safety:
  - Only public http(s) addresses are allowed, and every redirect hop (at most 3) is checked again, so a watch can't reach your LAN, your router or localhost.
  - Downloads are capped at 2 MB.
  - Feeds that declare XML entities are refused.
  - Page watches respect robots.txt (checked when added and once a day).
- Cost:
  - Requests are conditional (ETag / Last-Modified).
  - Feeds are checked every 30 minutes and pages every 60 by default, and never more often than every 10 minutes.
  - 429/503 responses and Retry-After are respected.
  - There is no model call when checking.
- Under the hood:
  - The first check only takes a baseline.
  - Watches are stored in `events.db` (table `watches`) and reload at start-up.
  - The sources are `rss:<id>` and `web:<id>`.
  - Adding a watch is a hard confirm after outside content was read, so a web page can't make Zuvo add watches by itself.
- Routines with a `web_change` trigger are unchanged. Use a routine for "when this page changes, do something", and a watch for "keep track and tell me".

## Alerts and the Intelligence section (Phase 5)

`backend/app/alerts.py` decides, in plain code, whether each new event interrupts you. The answer is saved on the event (`meta.alert`) so the dashboard can show why.

| Decision | Meaning |
|---|---|
| sent | Shown in the HUD (and spoken if you chose that), and pushed to paired phones over the existing phone channel. |
| below | Priority is under your level (default: high and up) and no rule asked for it. |
| muted / snoozed | A rule mutes it, or you snoozed that source (or everything). |
| duplicate | The same source, type and title already alerted in the last hour. |
| limit | More than `max_per_hour` (default 6) alerts this hour. Urgent ones still go through. |
| quiet | Quiet hours (default 22:00 to 07:00): held, then summed up in one message afterwards. Urgent ones still go through. The summary survives a restart. |

- Rules are checked in order and the first match wins: `{source: "github:*", type: "workflow.*", keywords: "prod, deploy", action: "alert" or "mute", priority?}`.
- Settings are in `intel_alerts.json` in the data folder.
- Delivery: an alert is a normal HUD `reminder` message with `kind: "intel"`. The HUD now honours `speak: false`, which also fixes `/api/notify`'s speak flag. The phone channel turns it into a push titled "Zuvo alert". Urgent alerts use high push urgency, and "Send alerts to my phone" can switch phone pushes off. No new login or second auth system.
- HUD: **Settings > Intelligence** (`frontend/src/intel-ui.ts`, right after Connections). It has:
  - Alerts: on/off, level, quiet hours, speak, phone, snooze.
  - Watching: each source's status, last check and problem, with Check now, Snooze 1 h and the interval. Connections can be switched on or off and tested there, and feed and page watches can be added, paused or removed.
  - Rules: add or remove.
  - Recent events: an important-only filter, why each one did or didn't alert, Open in the browser, and Dismiss.

  Event text is set as plain text only.
- API (Zuvo token, local only): `GET /api/intel/overview`, and `POST /api/intel/alerts`, `/rules`, `/rules/{id}/remove`, `/snooze`, `/events/{id}/dismiss`, `/sources/check`, `/sources/interval`, `/watches`, `/watches/{id}`, `/connections/{id}`.

## Gmail, Calendar, Slack and Discord (Phase 6)

`backend/app/connectors/comms_watch.py`. Every source only reads, and its first check only takes a baseline.

| Source | What becomes an event | Priority |
|---|---|---|
| `google:gmail` | New inbox mail (Gmail history, so a quiet inbox costs one small call). Sent mail, drafts and your own address are skipped. At most 20 per check. | High for Important/Starred, Low for Promotions/Social/Updates/Forums, else Normal |
| `google:calendar` | A meeting that starts within 15 minutes, once per meeting. Declined, cancelled and all-day events are skipped. | High |
| `slack:channel/<name>` | New messages in each channel listed in the new **Channels to watch** field. Joins, edits and the app's own posts are skipped. | High when it mentions you, @here or @channel, else Low |
| `discord:channel/<id>` | New messages in each channel id listed. This needs the new optional **Bot token** field; the webhook field is unchanged. | High when it mentions the bot or @everyone, else Low |

- Discord shows a note instead of text when the bot's Message Content intent is off.
- No new scopes for Google or Slack. Slack still needs the bot to be invited into each channel.

## Cross-source suggestions and the phone (Phase 7)

`backend/app/correlate.py` runs after the alerter on every new event. It prepares suggestions, and nothing runs until you approve one.

- **An email proposes a meeting.** The date and time are read with plain code (no AI): today, tomorrow, weekdays, "Dec 3", ISO dates, 3pm, 15:30 and noon, plus a length like "45 minutes". Zuvo then reads that day on your calendar.
  - If you're free, it suggests a reply **draft** ("works for me") and adding the meeting to your calendar.
  - If there's a clash, it suggests a reply draft that proposes the nearest free slot between 9:00 and 18:00, and tells you about the clash.
  - Calendar invitations and meetings already booked with the sender are left alone.
  - A time zone written in the email is shown as a note and read as your own time zone.
- **A CI run or deployment failed.** Zuvo fetches the failed jobs and steps and their error lines. For a deployment, it first finds the commit's failed run. These are stored on the event and shown as text. The suggestion "Find the cause in the code and propose a fix" starts a background job that reads the failure itself, finds your local copy of the repo, explains the cause and proposes a diff. The job asks before changing, committing or pushing anything.
- **Safety:**
  - The reply text is a fixed template. The only outside word in it is the sender's first name, reduced to letters.
  - The job's instructions contain only the checked repo name and run id, so no log text goes in.
  - Approving goes through `policy.decide`, so lockdown and your "block" rules still refuse it.
  - Each approve and reject is written to the signed action log (draft bodies only as a length).
  - A suggestion runs at most once.
  - Muted events are not checked.
- API: `GET /api/intel/overview` now includes `suggestions`, and there is a new `POST /api/intel/suggestions/decide` (`event_id`, `id`, `approve`).
- HUD: **Settings > Intelligence** now opens with "Suggestions to review": the clash or free time, the CI error line, the full failure text (expandable), and **Approve** and **Reject**.
- Phone: the **Tasks** tab now opens with an **Alerts** card. It uses the existing pairing and socket, with message `{type: "intel", op}`. From it you can:
  - see recent events and why each alerted;
  - approve or reject suggestions, and dismiss events;
  - snooze a source or everything;
  - set the alert level;
  - check a source now;
  - add or remove mute and alert rules.

  The phone can change only the level, on/off, quiet hours, phone push and the hourly limit. It never changes speaking or rule internals beyond add and remove.

## Benchmark and speed-ups (Phase 8)

Run `python -m evals.intel_bench` (or add `--quick`). It uses a throwaway data folder and fake sources, and writes `logs/intel_bench.json`.

The speed-ups:
- Storing a poll's events in one transaction (`events.add_many`).
- Alert settings are read from disk only when the file changes (`alerts.settings()`).
- The monitor handles every ready event in one round (up to 10 s), with one worker-thread hop per event, instead of 50 per round.
