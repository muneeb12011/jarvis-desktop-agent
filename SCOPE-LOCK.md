# Scope lock and capability tokens (Phase 2)

Status: built and tested in the cloud copy. **NOT VERIFIED ON REAL PC.**

## The problem it fixes
On 2026-11-27 a task you limited to one Chrome page opened Edge, WhatsApp and other windows. After this phase,
**a task you tell to stay in one app or page can't open apps, switch windows, click the taskbar or Start menu,
click into another app's window, or leave the page's website, unless you press Allow on a card.** Every other
mismatch refuses the action and stops the task, with the reason in its reply.

## Extends, doesn't replace
Phase 2 of the earlier brief already gives every request a signed token (`capabilities.py`: tools, read-only,
folders, web domains, expiry, action budget, apps, page-only). This phase adds to that same token and the same
policy engine. Nothing new runs in parallel.

## The token (`capabilities.Capability`)
| Field | Meaning | "only this Chrome page" |
|---|---|---|
| `apps` | apps it may act in (process names via `APP_NAMES`) | `("chrome",)` |
| `page_only` | must stay on its tab | `True` |
| `urls` | website(s) the page may be on (read from the address bar when you ask) | `("linkedin.com",)` |
| `launch` | may open apps, files, links, run commands | `False` |
| `switch` | may switch windows (taskbar, Start, Alt+Tab, `focus_window`) | `False` |
| `paths`, `tools`, `domains`, `read_only`, `network` | as before | unchanged |
| `max_actions` | action budget | 300 (`SCOPE_MAX_ACTIONS`) |
| `expires` | short-lived | as before (30 min narrow, 12 h broad) |
| `grants` | what your cards added, in order | `[]` |

The token comes from your own words, in code, before the model sees anything. It is HMAC-signed with a secret
that lives only in the backend's memory. It never goes into the model's context. A request with no scope words
gets the old broad token (launch and switch allowed), so normal use ("open Edge and check my mail") is unchanged.

## The gate (deterministic, outside the model)
`policy_engine.decide()` runs before **every** tool call and calls `capabilities.check()`. With a scope token,
`_scope_check()` refuses:
1. Launchers (`open_url`, `open_path`, `run_skill`, `start_team`...) and changing PowerShell commands, unless `launch`.
2. `open_app` / `focus_window` / `window_action` / `close_app` on an app outside `apps`; `open_app` under page-only.
3. Leaving keys (Alt+Tab, Win, Win+D, Alt+F4...), unless `switch`; tab keys (Ctrl+T, Ctrl+Tab, Ctrl+L...) under page-only.
4. A click / scroll / drag / `click_element` whose point (latest screenshot mapped by grounding) is on the
   taskbar, Start, tray overflow or task view (window classes in `SHELL_CLASSES`), unless `switch`; or on another
   app's window.
5. Any screen action while the window in front is not in `apps` (something already switched): stop, no card.
6. Any screen action (not `screenshot`) while the address bar shows a site outside `urls`.
7. Tools, folders and websites outside the token (as before); the budget used up.

## State machine of one call
```
call -> self.protected? -> DENY (as before)
     -> token valid? used up -> CARD "take 100 more actions"; forged/expired -> DENY + STOP
     -> lockdown / your rules (as before) -> DENY
     -> inside the token? yes -> the rest of the policy (taint, send review...) as before
                          no, and it's a widening you could allow (rules 1-4, 6, 7-budget)
                              and you asked (not a routine) and no outside content is behind it -> CARD (kind "scope")
                          otherwise -> DENY + STOP
CARD -> Allow: token re-minted with the grant (signed offer, single use, bound to this task, expires with the
               card), then the same call goes through the whole policy again (a send still gets its own card)
     -> No / no answer: DENY + STOP
STOP -> the rest of that turn's calls are skipped ("Not done: this task was stopped"), the loop ends, and your
        reply is the refusal reason. It never says "done".
```

## Invariants
1. The model can't widen a token: neither `capabilities.offer()` nor `extend()` is a tool, and `agent.py` calls
   `extend()` in exactly one place, after your Allow on a scope card (a test counts it).
2. An offer is HMAC-signed, names the task's token id, is single-use (nonce) and expires with the card. A
   forged, edited, reused, foreign or expired offer is refused and stops the task.
3. The scope card is a `HardConfirm`: "work without asking" (autonomy) can't skip it.
4. If outside content in this request tried to give orders (provenance scan), or the call's arguments came from
   outside content, there is no card: refused and stopped. Routines and triggers never get a card either.
5. A mismatch never silently continues: it is a card or a stop.
6. `capabilities.py` and `policy_engine.py` are in `SAFETY_FILES`: Zuvo's own tools can't edit them (`self.protected`).
7. Every decision is logged (`policy` logger, trace span attrs `policy`, `policy_rule`, `task_stopped`,
   `scope_extended`) and audited (`approved`/`declined`/`blocked` with the rule).

## Inputs and outputs
- In: the user's words (and the window behind the HUD for "this page"), each tool call and its arguments, the
  latest screenshot frame, `winapi.window_at` + `class_name`, the browser's address bar (UI Automation, 0.8 s cap).
- Out: `Decision(action, rule, reason, refusal, extend, stop)`. HUD/phone: `confirm_request` with
  `kind: "scope"` (HUD buttons "Allow for this task" / "No, stop the task", header "Outside what you allowed").

## Failure modes
| What fails | What happens |
|---|---|
| Window under a point can't be read (not Windows, error) | That point check is skipped; foreground and grounding checks still apply |
| Address bar can't be read in time | Page-site check skipped for that call; `urls` stays empty if it failed at the start |
| Window in front unknown | Foreground check skipped (as before) |
| Policy engine crashes | Call denied (`engine.error`, as before) |
| Offer forged/expired/reused | Refused, task stopped (`scope.extend_invalid`) |
| Still outside after one widening | Refused and stopped, no second card for the same call |
| `JARVIS_POLICY_ENGINE=off` | No capability checks at all (the older rollback, unchanged) |

## Flag and rollback
- `JARVIS_SCOPE_LOCK=on` (default). `off` = exactly the older screen-scope checks: launchers and leaving keys
  under a scope still refused, but no taskbar/click-target/site checks, no cards and no stopping. It is set in
  `backend\.env` only; no HUD or phone message can change it (contract test).
- Full rollback: restore the changed files from `backend\logs\claude-z2-bundle.tgz` (taken before this phase)
  and delete `backend\tests\test_scope_lock.py`, `SCOPE-LOCK.md`, `SCOPE-LOCK-PC-CHECKLIST.md`; rebuild the HUD.

New dependencies: none.
