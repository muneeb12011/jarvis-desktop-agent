# Action contracts and evidence-based "done" (Phase 3)

Status: built and tested in the cloud copy. **NOT VERIFIED ON REAL PC.**

## The problem it fixes
On 2026-11-27 the checker said "done" for a message that was never sent, and the same message was typed three
times. After this phase, **every changing action is checked afterwards with evidence collected in code, a failed
or unproven action is never reported as done, and the same message is never sent twice to the same app.**

## Where it sits
`backend/app/contracts.py`, called from the one place every tool runs (`agent._run_tool`). It does not replace
the self-check (`verify.py`) or the proof cards. It adds code-checked evidence underneath them. Rehearsed (proof
mode) steps are checked by the proof judge, as before.

## Spec
| Contract | Tools | Before (precondition) | After (evidence) | Timeout |
|---|---|---|---|---|
| send message | `type_text`+Enter, Enter, Send/Post/Reply button, in a messaging app | this (app, text) not sent in the last 30 min, unless your words say "again/resend/dobara" | the box emptied (UIA); text still there = failed | 1.2 s |
| type | `type_text` | same no-duplicate rule for text already sent there | the focused field holds the text (UIA Value) | 1.0 s |
| click | `click`, `click_element` | grounding (Phase 1) | window or focused control changed (UIA); no change = not proven | 0.3 s |
| save | `press_keys` Ctrl+S | – | title lost its unsaved mark (`*`, `●`); Save As open = not proven | 1.5 s |
| write file | `write_file` | – | the file on disk holds exactly the text (or ends with it for append) | – |
| move / rename / copy | `move_path`, `rename_path`, `copy_path` | source exists, no silent overwrite (checked by filemgmt itself, in its path jail) | new path exists, old path gone (move/rename) | – |
| submit form | `fill_form` with `submit_id` | fields read back OK (fill_form) | the page/window changed after Submit | 2.0 s |
| open URL | `open_url` | – | the browser's address bar shows that site | 4.0 s |

Evidence statuses: **met**, **failed**, **not proven** (`unknown`, e.g. an app that hides its text). Each action
shows its result as a tag in the tool result, like `[contract send_message: FAILED (uia: the text is still in
the box)]`.

## State machine of one action
```
pre -> refused: the action does not run; "Not done (precondition of ...)" goes back to the model
    -> ok: snapshot -> ACTION (once; a contract never repeats it) -> collect evidence (polls until met or timeout)
           met        -> result unchanged + tag
           not proven -> result unchanged + tag ("look at the screen before assuming it worked")
           failed     -> result becomes a failure + tag; the model replans
same action failed MAX_REPLANS (2) times -> the task stops: "I stopped: X didn't work after 2 tries (...)"
end of task -> any action whose LAST check failed, or a changing step that failed or that you declined, while the
               reply doesn't say so -> reply gets "(Not done, checked in code: ...)" and the task counts as not done
```

## Invariants
1. A failed postcondition is never reported as done: code appends "Not done" whatever the model wrote.
2. A changing step that failed or was declined is never reported as done.
3. The same (app, text) is sent at most once per 30 minutes unless you ask again in words. A send that couldn't be
   confirmed also counts as sent (never blindly resend).
4. A contract never repeats an action; only the model can try again, at most twice per action.
5. A crashing evidence collector gives "not proven", never "met".
6. Every check is logged (`jarvis.contracts`, JSON with `trace_id`) and set on the tool's trace span
   (`contract`, `contract_status`, `evidence`).
7. `contracts.py` and `sent_keys.json` are protected (`self.protected`): Zuvo's tools can't change them.

## Failure modes
| What fails | What happens |
|---|---|
| UI Automation unavailable / app hides text | "not proven", no waiting |
| Evidence code raises | "not proven", logged |
| `sent_keys.json` damaged | treated as empty (a duplicate within 30 min could then get through; the outbox card still warns within a request) |
| Disk can't save keys | logged warning; in-request outbox protection still applies |

## Flag and rollback
`JARVIS_CONTRACTS=on` (default) | `off` (no checks, results unchanged). Rollback: restore from
`backend\logs\claude-z3-bundle.tgz` and delete `backend\app\contracts.py`, `backend\tests\test_contracts.py`.

New dependencies: none.
