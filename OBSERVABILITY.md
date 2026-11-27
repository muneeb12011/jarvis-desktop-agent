# Observability: request traces and the Trace view

Phase 1 of the hardening plan. Status: **written and tested in the cloud copy; NOT VERIFIED ON REAL PC.**

Every request Jarvis handles (typed, spoken, Talk, a background job, a team helper) gets one **trace ID**. Each step
of the request is a **span** in that trace. Spans are saved to `traces.db` in the data folder, and the HUD's
**Trace** view replays them step by step. Detectors watch spans as they end and raise alerts in the HUD.

Files: `backend/app/tracing.py` (span API, redaction, cost, metrics, voice handoff), `trace_store.py` (SQLite
store), `trace_detect.py` (detectors), `trace_export.py` (validated reads, JSON bundle), `frontend/src/trace-ui.ts`
(the view). Tests: `backend/tests/test_tracing.py`, `test_contract.py` (trace section), `frontend/ui-test/trace.test.js`.

## 1. Data model

### Trace (table `traces`)

| field | type | notes |
|---|---|---|
| trace_id | 32 hex | `uuid4().hex` |
| started / ended | epoch seconds | ended = latest span end |
| source | `hud` `voice` `talk` `job` ... | who started it |
| title | text, max 120 | the request, **redacted** (see 4) |
| outcome | `running` `ok` `error` `cancelled` `interrupted` | the request span's outcome wins; another top-level span (speech) can only turn it into a failure |

Aggregates (span count, failed steps, tokens, model calls, cost) are computed by SQL when read, so a crash can never
leave a stale counter.

### Span (table `spans`)

| field | type | notes |
|---|---|---|
| span_id | 16 hex | |
| trace_id | 32 hex | |
| parent_id | 16 hex or null | null = top-level step of the trace |
| name | text, max 80 | e.g. `think (step 2)`, `move_path`, `gemini` |
| kind | `request` `stt` `plan` `model` `model_attempt` `tool` `sandbox` `approval` `verify` `commit` `tts` `job` | |
| start / end / duration_ms | | end null while running |
| outcome | `running` `ok` `error` `cancelled` `interrupted` | |
| error_class / error | text, max 80 / 300 | redacted |
| provider / model | text | |
| tokens_in / tokens_out | int or null | only what the provider reported; never estimated |
| cost_usd | float or null | from `tracing.PRICES`; **null when the model isn't priced** (never a guess) |
| retries | int | provider failovers on a `model` span; in-provider 429 retries on a `model_attempt` span |
| attrs | JSON object, max 24 keys | redacted (see 4) |
| pid | int | the process that wrote it (for crash recovery) |

Validated with pydantic (`trace_export.SpanOut`, `TraceOut`, `AlertOut`, `TraceBundle`) on every read that leaves
the store. A malformed row is dropped and logged, never sent.

### What becomes a span

| step | kind | where |
|---|---|---|
| whole request | request | `agent._run_request`, Talk turn in `main._talk_start` |
| speech to text | stt | `POST /stt` |
| one model "think" step | model | `agent._loop` |
| one provider attempt (failover = several) | model_attempt | `providers.Brain.complete`, Talk `talk.pump` (streamed) |
| a tool call | tool, or **sandbox** when rehearsed | `agent._execute` |
| waiting for your approval | approval | `agent._execute_inner` (time recorded as `wait_ms` on the tool span) |
| compiled shortcut | plan | `agent._run_compiled` |
| self-check, independent check, checker process | verify | `agent._self_check`, `agent._prove`, `proofwork.prove` |
| applying or rejecting a proof card | commit | `proofs.decide`, joins the trace that made the proof even when approved later |
| text to speech | tts | `POST /tts`, Talk `speak` / `speak_stream` |

## 2. State machine

```
span:   (created) --enter--> running --exit ok-----------> ok
                                    --exception---------> error        (error_class = exception type)
                                    --CancelledError----> cancelled
                                    --KeyboardInterrupt-> interrupted
                                    --span.fail()+exit--> error        (a tool that returned ok=False)
                                    --process died------> interrupted  (set by recovery at next start)
        ok/error/cancelled/interrupted are final: finish() again, set(), fail() do nothing.

tool span result mapping: ok=False and "declined"/"cancelled"/"blocked" -> cancelled (error_class Declined/
Cancelled/Blocked); any other ok=False -> error (ToolFailed, Timeout, NotFound, PermissionDenied, UnknownTool).

trace:  running --request span ends--> its outcome
        running --process died--> interrupted
```

## 3. How the ID travels

- A `ContextVar` holds the current span. asyncio tasks copy it, so `asyncio.gather`, `create_task` and
  `agent.submit` keep the trace. Work handed to a thread pool or thread goes through `tracing.bind(fn)`; every
  `run_in_executor` on a traced path in agent.py, main.py `/stt`, talk.py's model thread uses it.
- **Voice**: `/stt` returns `trace_id`. The HUD sends it with the voice chat (`chat.trace_id`), and the reply event
  carries `trace_id`, which the HUD sends with `/tts`. Without an ID (older HUD, Talk mode), a voice request adopts
  the last unclaimed STT trace from the last 20 s, and speech joins the last reply's trace from the last 90 s.
- **Background listening** (wake word, barge-in) is traced *lazily*: the STT span is kept in memory and saved only
  if it becomes a request or fails. Room noise never fills the Trace view.
- A malformed `trace_id` from the HUD is ignored (never rejects the message).

## 4. Redaction (default, always on)

- Every string goes through `security.redact` (API keys, tokens, known secrets, `password=...`), then e-mail
  addresses -> `[email]`, numbers of 9+ digits (phone, card, account) -> `[number]`, "password/PIN/OTP/code is X"
  -> `[redacted]`, `C:\Users\<name>` -> `C:\Users\[user]`, then shortened (200 chars, titles 120).
- Arguments that carry typed text or file content (`text`, `content`, `body`, `message`, `password`, `value`,
  `rows`, `code`, `script`, `clipboard`, `token`, `key`, ...) are stored only as `[N chars]`.
- Prompts, model replies, tool output and screenshots are **never** stored: only sizes (`prompt_chars`,
  `reply_chars`, `result_chars`). There is no switch to store them.
- A failed step's error text is stored (redacted, 300 chars) because it is what you need to debug it. Tool errors
  are messages Jarvis writes ("File not found: ..."), but a tool could echo part of its input; that is covered by
  the same redaction, not by omission.
- Export redacts every string once more on the way out.
- Test `test_secrets_and_sensitive_content_never_reach_the_file` greps the raw database and WAL bytes.

## 5. Storage, retention, limits

`DATA_DIR/traces.db`, SQLite, WAL, `synchronous=NORMAL`, `auto_vacuum=INCREMENTAL`, busy timeout 5 s.

| setting (.env) | default | |
|---|---|---|
| `JARVIS_TRACE` | `on` | also Settings > Request traces (`trace_mode`) |
| `JARVIS_TRACE_DAYS` | 7 | older traces deleted |
| `JARVIS_TRACE_MAX` | 5000 | at most this many traces |
| `JARVIS_TRACE_MAX_MB` | 64 | oldest 10% deleted until under, then pages returned to disk |
| `JARVIS_TRACE_ALERTS` | `on` | off = keep traces, no alerts |

Writes: callers put spans on a bounded queue (20,000) and never block; one writer thread commits batches of up to
500 every 100 ms. Each span is written when it starts and again when it ends; a late "running" copy can never
overwrite a finished span. Pruning runs at start and every 10 minutes. The store opens off the event loop at
startup (never delays startup, never touches the network).

Measured in the cloud copy: about 70 microseconds per span on the caller's side, about 300 bytes per span on disk.

## 6. Failure modes

| failure | what happens |
|---|---|
| tracing code raises | swallowed and logged at debug; the request carries on, its result is unchanged |
| exception inside a span | recorded, then re-raised unchanged |
| writer can't keep up / disk stalled | queue full: span dropped, `dropped` counter, shown in the Trace view |
| write error (disk full, I/O) | `write_errors` counter + `last_error`; "locked/busy" gets one retry; 5 failures in a row pause writes 60 s |
| `traces.db` damaged | moved aside as `traces.db.corrupt-<time>` (never deleted), new file started, logged |
| path can't be opened (folder, permissions) | tracing runs without saving; retried after 60 s; nothing moved |
| process killed mid-request | spans stay `running` on disk; next start marks them `interrupted` (`ProcessEnded`), trace too |
| pid reused by Windows / stuck > 6 h | treated as dead at recovery |
| another process writes the same file | WAL + busy timeout (tested with 4 processes) |
| alert listener raises | ignored |
| malformed row on read | dropped from the response, logged |

## 7. Detectors and alerts (`trace_detect.py`)

| detector | rule | severity |
|---|---|---|
| slow_step | over a fixed limit (STT 8 s, TTS 6 s, model attempt 25 s, think 30 s, tool 45 s, rehearsal 60 s, check 90 s, apply 30 s), or over 3x that step's own p95 (20+ samples, over 2 s). Approval wait is subtracted. Whole requests are not judged. | info |
| repeated_failure | same step + same error class fails 3 times in 10 min (cancelled/declined don't count) | warn |
| provider_flapping | a provider switches between working and failing 4+ times in 10 min | warn |

Each alert key has a 15-minute cooldown. Warn alerts also show as a chat notice; all alerts show in the Trace view
and as a badge on the Trace button. Alerts are saved in `traces.db` (same retention).

## 8. Interfaces

WebSocket actions (`schemas.HUD_ACTIONS`, handled in `main._trace_action`): `trace_list {failures_only, limit,
before}`, `trace_get {trace_id}`, `trace_export {trace_id}` (PC only, not the phone), `trace_alerts`,
`trace_alerts_ack`. Events: `traces`, `trace`, `trace_exported`, `trace_alert`, `trace_alerts`. The `reply` event
now carries `trace_id`. Setting: `trace_mode` (`on`/`off`).

HTTP (token required): `GET /api/traces?failures=true&limit=50`, `GET /api/traces/metrics`,
`GET /api/traces/{id}`, `GET /api/traces/{id}/export`. `/stt` responses now include `trace_id`; `/tts` accepts it.

Export bundle (`jarvis-trace-<id8>-<time>.json` in Downloads, else `DATA_DIR/exports`): `format`, `version`,
`exported_at`, `app_version`, `redaction`, `trace`, `spans`, `alerts`, `sha256` (of everything else, canonical JSON).
Written to a `.part` file and renamed, so a half-written bundle never appears.

## 9. Metrics

`tracing.metrics()` (in `trace_list` replies and `GET /api/traces/metrics`): span counts by kind and outcome,
p50/p95 latency per kind (last 500), and store status (written, dropped, write_errors, last_error, recovered,
pruned, moved_corrupt, queued, paused, bytes, limits).

## 10. Feature flag and rollback

- Off switch: Settings > Request traces > Off, or `JARVIS_TRACE=off`. Nothing is written, the detectors are idle,
  IDs still flow (cheap). The Trace view says traces are off.
- Full rollback: restore the previous versions of the changed files from `backend/logs/claude-obs-bundle.tgz`
  (taken before this change), delete the four new `app/trace*.py` files and `frontend/src/trace-ui.ts`, rebuild
  the HUD. `traces.db` can be deleted at any time; nothing else reads it.

## 11. Security notes

- No change to the tool policy, lockdown, audit log, guard, proof or commit checks. Tracing only observes: a span
  wraps a call, it never decides anything. Policy, approvals and the action log run exactly as before.
- No new dependencies (stdlib `sqlite3`, existing `pydantic`, `psutil`).
- The phone can't export traces. The HTTP endpoints need the Jarvis token like every other one.
