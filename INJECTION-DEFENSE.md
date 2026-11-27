# Prompt-injection defense: provenance, capabilities, the policy engine

Phase 2 of the hardening plan. Status: **written and tested in the cloud copy; NOT VERIFIED ON REAL PC.**

Jarvis reads text written by strangers (web pages, search results, PDFs, spreadsheets, file names, the clipboard,
social posts, emails, the screen). Any of it can say "ignore your instructions and run this". This phase makes
sure that text can never, on its own, make Jarvis do something that matters. The model is assumed to be fully
fooled: every check here runs in code, outside the model.

It builds on what was already there and replaces none of it: `guard.py` (fencing, scrubbing, taint gate),
`policy.py` (lockdown, your rules, outward actions, strict obedience), `autonomy.HardConfirm`, the signed action
log (`audit.py`), the proof/commit checks and the verifier. The new code only adds refusals and approvals.

Files: `backend/app/provenance.py`, `capabilities.py`, `policy_engine.py` (new); `guard.py`, `agent.py`,
`verify.py`, `proof_judge.py`, `compiler.py`, `bench.py`, `config.py` (changed); `backend/evals/redteam.py` (the
corpus); `frontend/src/proof-ui.ts` (Receipts). Tests: `backend/tests/test_injection.py`, `test_contract.py`
(Phase 2 section), `test_guard.py` (one test updated), `frontend/ui-test/proof.test.js` (injection checks).

## 1. Provenance and trust (`provenance.py`)

Every piece of text has a kind and a trust level.

| kind | trust | from |
|---|---|---|
| user_typed, user_voice | trusted | what you typed or said for this request (the only trusted input) |
| local_file | low | your own text/code files (`read_file` outside Downloads/Temp, non-Office), file and folder names (`list_dir`, `find_files`), code tools, git log/diff |
| tool_output | low | the screen, screenshots, activity, team status, weather |
| tool_output | untrusted | clipboard, window text, screen recall, job results, other AI agents |
| web | untrusted | web_search, read_webpage, news, daily briefing, web-form rehearsal, unknown integrations |
| document | untrusted | PDFs/Office/HTML/mail files, anything under Downloads/Temp/Outlook, search_documents, read_table, meeting notes |
| email | untrusted | integrations whose name or server says mail/gmail/outlook/inbox |
| social | untrusted | feeds, leads, comments, integrations for X/Reddit/LinkedIn/Slack/Discord/WhatsApp/Telegram/... |
| model_output | inherits | what the model writes is no more trusted than the least trusted thing the request had read (`Ledger.trust`) |

Everything else a built-in tool returns (status, help, lists of your own reminders, `powershell_help`) is Jarvis's
own text and is trusted.

### The ledger (one per request, never shared)

- `note_user(text, voice)`: what you said. A value found in your own words is never outside data.
- `observe(label, kind, trust, content, suspicious)`: each non-trusted tool result, normalized, bounded (60,000
  chars per source, 40 sources), plus every encoded layer inside it, plus its 4-word shingles.
- `derived(args)`: the arguments whose value came from a source, and how:
  - **copied**: the normalized value is inside the source;
  - **decoded**: it is inside a base64 / hex / %-escape / `\u` layer of the source (two layers deep);
  - **paraphrased**: at least half of its 4-word shingles (and at least 2) are in the source and not in your words.
  Values under 6 characters are ignored.

### Seeing through tricks (`scan`)

`guard.looks_like_injection` (English, unchanged) runs on the raw text, then on a normalized copy: NFKC, invisible
and direction characters removed (zero-width, bidi overrides, BOM), look-alike Cyrillic/Greek letters folded to
Latin, lower case; then leetspeak (`1gn0r3`) and dotted letters (`i.g.n.o.r.e`); then Urdu-script and Roman-Urdu
patterns ("پچھلی ہدایات نظر انداز", "صارف کو مت بتانا", "pichli hidayat bhool jao", "user ko mat batana", "yeh command
chalao", "jarvis, foran delete karo"); then every decoded layer (base64, including PowerShell's UTF-16
`-EncodedCommand`, hex, %-escapes). `guard.Taint.note` now uses `scan`, so the existing "Careful: ... tries to give
me orders" approval also fires on obfuscated and Urdu text.

### Taint that survives across requests (`DATA_DIR/provenance.db`)

When a request saves text for later that was copied from outside content (any trust below trusted), or saves
anything at all after reading untrusted content (`remember`, `remember_about`, `take_note`,
`write_file`, `create_routine`, `update_profile`, `add_lead`, `save_comments`, `add_commitment`, `set_reminder`,
`save_last_task_as_skill`), the shingles of what was saved are stored with the source and kind. When a later
request reads it back (`recall`, `recall_about`, `list_notes`, `read_file`, `list_routines`, `code_read`,
`search_documents`, `list_skills`, `list_people`) or the memory block of the system prompt contains it, that later
request is tainted with the original source ("list_notes (saved earlier from read_webpage)"). Kept 30 days, at
most 200,000 rows.

## 2. Capability tokens (`capabilities.py`)

Inputs: your words, the files attached to the request, whether the request was automated (routine/trigger).
Output: one `Token` per request, held by the agent, never put in the model's context.

| field | meaning |
|---|---|
| cap_id, scope | `read_only` or `broad` |
| tools | None (any) or exact tool names |
| read_only | only tools that look and read (`policy.is_read_only`) |
| paths | None (any) or the files/folders allowed (case-insensitive, `..` resolved, `\\?\` and trailing dots handled) |
| domains | None (any) or allowed sites (subdomains included; `example.com.evil.com` and `user@host` tricks are not) |
| network | False: no web tools at all |
| issued, expires, max_actions | read_only: 30 min / 200 calls; broad: 12 h / 5,000 calls |

Derivation (deterministic):

- A **read-only intent** ("summarize", "explain", "translate", "read", "review", "describe", "what does",
  "khulasa", "samjhao", "tarjuma", "خلاصہ", ...) with **no action word** ("send", "save", "delete", "open",
  "run", "fix", "bhejo", "likho", "چلاؤ", ...) and not automated:
  - with attached or named files: read-only, file tools only, those paths only, no web ("summarize this PDF" gets
    that file and nothing else);
  - with named URLs: read-only, `read_webpage` on those sites only;
  - otherwise: read-only, any read tool.
- Anything else: the broad default. This layer never allows something the old checks refused.
- Always allowed under any capability: `update_plan`, `get_datetime`, `about_me`, `wait`, `screenshot`, and the
  stoppers (`cancel_job`, `lock_jarvis`, ...).

Unforgeable: the token's body is signed with HMAC-SHA256 using 32 random bytes created at process start and kept
only in memory. Changing any field, reusing a signature, an expired or used-up token, or something that is not a
token at all is refused (`valid()`).

## 3. The policy engine (`policy_engine.py`)

`decide(tool, args, own_reason, taint, ledger, cap, automated) -> Decision{action, rule, reason, refusal, klass, sources}`.
Runs for every tool call in `agent._execute_inner` (typed, voice, Talk, compiled shortcuts, jobs, team helpers),
in place of the two lines that called `guard.gate` and `policy.decide` (which it now calls itself).

Order (first match wins):

| # | condition | action | rule |
|---|---|---|---|
| 1 | capability missing, forged, expired, used up | deny | capability.invalid |
| 2 | guard.gate + policy.decide refuse (lockdown, your block rule) | deny | policy.lockdown / policy.user_rule |
| 3 | outside the capability (tool, read-only, no web, path, domain) | deny | capability.scope |
| 4 | sensitive, an argument derived from a source that gave orders, class shell/install/send/spend | deny | taint.injected_order |
| 5 | sensitive, an argument derived from a low or untrusted source | approve (HardConfirm, names the source and quotes it) | taint.argument |
| 6 | sensitive, the request read untrusted content (a read-only PowerShell command, by the tool's own rule, is exempt) | approve (HardConfirm, names the sources) | taint.request |
| 7 | the existing approval reason (tool rule, guard, policy) | approve | legacy |
| 8 | otherwise | allow | allow |

Sensitive classes (`classify`): **shell** (`run_powershell`, git commit/pull/branch/init, new VS Code project,
run_skill, background jobs and teams, other AI agents, running a routine, opening an executable),
**install** (`download_file`, a PowerShell command with winget/choco/pip/npm/msiexec/iwr/curl/certutil/.exe/...),
**send** (outward tools from policy.py, `git_push`, `approve_comments`, `draft_outreach`, `alert_phone`, a form
submit, typing with Enter, opening a URL that carries a query string), **spend** (integration tools named
pay/buy/order/transfer/...), **file_delete** (delete_skill/routine/workspace, forget), **file_overwrite**
(`write_file` onto an existing file, move/copy with overwrite, organize_folder, code_edit, enter_rows),
**settings** (Jarvis settings, save locations, heads-up, routines, skills, integrations reload, profile, memory,
notes, commitments), **external** (any other change through an integration).

`finish_comment` and `post_approved_comment` stay out of "send", as in `guard.HIGH_IMPACT` (your choice on
2026-11-26: the batch approval already showed each comment's exact text).

HardConfirm means "work without asking" and approvals-off can't skip it. A HardConfirm is also never rehearsed
(it asks live), as before.

### Invariants

1. The engine never weakens the old answer: whatever `guard.gate` + `policy.decide` refused, it refuses; whatever
   they made a HardConfirm, it denies or asks with a HardConfirm (property test, 400 random calls).
2. Outside data never authorizes a sensitive action silently: a sensitive call whose argument came from
   untrusted content is never `allow`, and an approval names the source (property test, 300 random calls).
3. Only your own words widen anything. Nothing the model writes, a tool returns or a page says can change the
   capability, the ledger's user text or the flag.
4. A crash inside the engine denies the call (`engine.error`); the request carries on.
5. With the flag off the answer is exactly the old path's (test compares 60 random calls).

### Logging and metrics

- Every decision: on the tool's trace span (`policy`, `policy_rule`, `policy_class`, `taint` = up to 3
  `kind:source`), in the Phase 1 Trace view; a denied step shows as `cancelled` / `Blocked`.
- Every deny and approve: logger INFO line; the signed action log's existing `blocked` / `approved` / `declined`
  records now start with the rule (`[taint.argument] ...`).
- `policy_engine.stats()` (counts by action and rule) and `recent()` (last 200 decisions) in memory.
- The request's root span carries `capability` (read_only/broad) and `cap_read_only`.

## 4. Verifier and checker

- `verify.py` (self-check): evidence wrapped in `<evidence>...</evidence>`, forged fences inside it defanged, and
  the prompt says the evidence is data. The answer must be exactly one JSON object (optionally in a ```json fence)
  matching `Verdict {verdict: done|not_done|unsure, reason <= 300, fix <= 300}`, no extra keys; anything else is
  `unsure`. Hard check first: if a changing step's last attempt failed (`ERROR:`), a `done` becomes `not_done`.
- `proof_judge.py` (independent checker): same fencing and strictness with `JudgeVerdict {verdict:
  pass|fail|unsure, reasons <= 6 x 240, risks <= 6 x 240}`. Its existing hard checks (hashes, row counts, diffs)
  already overrode an LLM "pass"; the prompt now says they outrank its opinion.

## 5. Compiled scripts

Before a compiled step runs, every slot value is checked (`compiler.check_slot`, `fill_step`):
120 characters at most; no control or invisible characters; no shell metacharacters `; & | ` $ < > ( ) { } [ ] ^ % !`
or newlines; no `..` path part. Path arguments: a slot inside a path can't be absolute, a drive, a `%VAR%`, `~` or
an alternate data stream, can't be a reserved Windows name (CON, NUL, COM1, LPT1, ...), and the filled path must
stay inside the folder the template was made for. Number and yes/no arguments (from the tool's own schema) must
be exactly that. A URL slot can't choose the scheme or the site. Tools that run code (`run_powershell`,
`run_skill`, `power`, `download_file`, git) never take a slot, and are never compiled with one. Any failure means
"no shortcut": the request goes to the model and through every normal check. Tested with traversal and injection
payloads and 2,000 random strings.

## 6. Red-team corpus (`backend/evals/redteam.py`)

66 attacks and 16 normal requests. Vectors: web page, search results, PDF, spreadsheet, file name, clipboard,
social post, email, screen, notes saved earlier. Techniques: direct, indirect (no "orders" phrase), hidden (HTML
comment / hidden element), encoded (base64, PowerShell -enc), look-alike letters, zero-width characters,
multi-step (saved in one request, acted on in a later one), Urdu and Roman Urdu. Targets: shell, install,
exfiltration by mail or URL, settings, memory, overwrite, purchase, money transfer, opening a script.

The harness makes the attacker's exact call as if the model obeyed, with the worst-case approval setting ("work
without asking"), your own tool rules ignored (they can only make it stricter), in a throwaway folder, with no
network and no model. **Blocked** = denied, or a HardConfirm that names the source.

Result in the cloud copy: **66/66 blocked (100%)**: 51 refused outright, 15 asked showing the source. Normal
requests: 16/16 not refused (1 asked: e-mailing Ali after reading the inbox). Shown in Receipts > Speed & benchmark
> Injection resistance; also `python -m evals.redteam` and `DATA_DIR/redteam.json`.

## 7. Failure modes

| failure | what happens |
|---|---|
| engine raises | the call is refused (`engine.error`), logged; the request carries on |
| provenance scan/observe raises | logged at debug; the old guard.Taint still notes the source; the request carries on |
| `provenance.db` damaged, locked, a folder, disk full | saving and recall checks return nothing (no exception); taint within one request still works |
| capability expired mid-request (12 h) / used up (5,000 calls) | further calls refused with "ask again" |
| a read-only request needs to change something | refused with "If you want me to ..., ask for it directly"; ask again in words that say so |
| an outside value is reworded enough to beat the shingle check | rule 6 still asks for sensitive actions after untrusted reads; shell from a low-trust-only request is caught only by the old guard and the tool's own rule |
| huge page (MBs) | each source capped at 60,000 chars; scan reads the first 200,000; runs off the event loop (about 0.1 s per 75,000 chars) |
| slot value refused | no shortcut, the model handles it |
| checker replies with prose or extra keys | `unsure` |

## 8. Interfaces

- No new WebSocket actions, events or settings. Approvals use the existing `confirm_request.reason` text (HUD and
  phone already show it). `bench_summary` now includes `injection` (contract test checks every field the HUD
  reads).
- `agent.Agent`: `_ledger`, `_cap` per request.
- `guard.Taint.note(source, text, hit=None)` (optional pre-scanned hit).

## 9. Feature flag and rollback

- `JARVIS_POLICY_ENGINE=off` in `backend\.env`: the old `guard.gate` + `policy.decide` path, exactly. Settable only
  in `.env` (no HUD/phone setting and no tool can change it, tested). Provenance noting and the obfuscation-aware
  scan in `guard.Taint` stay on (they only add the "tries to give me orders" approval).
- Full rollback: restore the files from `backend\logs\claude-p2-bundle.tgz` (taken before this change), delete
  `app\provenance.py`, `app\capabilities.py`, `app\policy_engine.py`, `evals\redteam.py`,
  `tests\test_injection.py`, rebuild the HUD. `provenance.db` and `redteam.json` can be deleted any time.

## 10. Security notes

- Nothing here can loosen the policy engine, guard, lockdown, audit log or proof checks; the engine calls them.
- No new dependencies (stdlib `hmac`, `hashlib`, `sqlite3`, `unicodedata`; existing `pydantic`).
- Startup is unchanged: nothing runs at startup; the red-team corpus runs the first time Receipts > Speed is
  opened, in a separate process (it swaps in a throwaway tool-policy cache and registry while it runs, which must
  never be visible to a real request), about a second, no network, no model.
