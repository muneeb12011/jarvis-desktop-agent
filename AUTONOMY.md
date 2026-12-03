# Autonomy: execution, reliability, memory, independence

This round (2026-12-02) found the three biggest weak spots in how Zuvo runs a task, fixed them in code, and
measured the result. It also brought back the Nova face in Talk, made Talk replies start sooner, and added
Settings > Check everything.

## The three bottlenecks (found in the code)

1. **The plan was only for show, and a hard step limit cut long jobs off.** `update_plan` drew a picture for you,
   but no code tracked which step Zuvo was on. Every request stopped at a fixed 30 steps, so a 40-row data entry
   job ended at about row 28, however well it was going.
2. **Recovery was only a hint.** When something failed, the model got a line of advice and nothing more. Nothing
   noticed that the run was stuck. A hopeless task used all 30 steps before saying so, and the same wrong click
   could be repeated many times.
3. **Memory said what happened, not how.** Episodes are one-line summaries ("made the weekly report"). The next
   similar task started from zero, made the same wrong first moves, and failed the same way.

## What changed

### Task state and a step budget that follows progress (`backend/app/taskstate.py`)

- Every tool result is counted. A successful action that wasn't done before counts as progress. A repeat or a
  failure doesn't count.
- The plan becomes real steps with a status. `update_plan` with `current` marks the earlier steps done.
- Each step, the prompt gets a short `[Task state]` block: the plan with ticks, how many actions worked or failed,
  and the latest that worked. When older steps are trimmed from the conversation, Zuvo still knows where it is.
- **Budget:** the usual limit stays. While the run keeps making progress, it earns 25 more steps at a time, up to
  200 (`JARVIS_MAX_STEPS_HARD`). A run that isn't moving earns nothing.
- The plan and its progress go into the task journal. "Continue what you were doing" after a shutdown now says
  which plan step it stopped on.

### Stuck detection and replanning (same module, wired into `agent.py`)

- Zuvo counts as stuck after 6 steps with no progress, or when the same tool fails the same way 3 times.
- **First time stuck:** a replan note is written in code. It says what failed and why, what not to try again,
  what is done, and what is left. The next step runs on the strong model (`Replan` was added to the router's
  strong-model words).
- **Stuck again:** it replans again, up to 3 times, so it tries 4 approaches in all (`JARVIS_MAX_REPLANS`, 1 to 6).
  From the third attempt on, the note tells it to change the WAY, not the details: keyboard or the address bar
  instead of clicking, a direct URL, a file, Excel or API tool instead of the screen, another app, or smaller
  steps.
- **Stuck after every replan:** the run ends honestly. You're told what's done, what isn't, and what kept failing,
  so the remaining steps aren't wasted.

### Procedural memory: reusing how a task was actually done (`backend/app/procedures.py`)

- At the end of every real task, the route is kept in `DATA_DIR/procedures.json` (the newest 400):
  - the actions that worked, in order (tool names and the shape of their arguments, never typed text or secrets)
  - the moves that failed
  - the step count and the outcome
- When a new request is like an earlier one (close enough in wording), the earlier route goes into the first few
  prompts: "what worked, in order" and "what failed then (avoid)". The model still decides.
- Every reuse is measured. A better run replaces the remembered route. A route that made things worse twice in a
  row is retired.
- A route done the same way three times is offered as a skill, so it can replay in seconds.

### Switches

- `JARVIS_TASKSTATE=off` switches off the task state, budget and stuck detection.
- `JARVIS_PROCEDURES=off` switches off procedural memory.
- `JARVIS_TALK_PREFETCH=0` switches off early Talk answers.

## Benchmark (`backend/app/autonomy_bench.py`)

There are six scenarios, played by a scripted model so every run is the same:

- a 40-row entry job
- a 70-row entry job
- a task where the first approach keeps failing and a different one works
- a task where clicking, the keyboard and the menu all fail and only the fourth way works
- a task that can't be done
- the same task done twice

"Before" is both switches off. "After" is both on.

| | Before | After |
|---|---|---|
| Tasks completed | 0.17 | 1.0 |
| Long tasks finished (40 and 70 rows) | 0 | 1 |
| Recovered by changing approach | 0 | 1 |
| Stopped honestly when hopeless | 0 | 1 |
| Steps wasted on the hopeless task | 27 | 18 |
| Second run of the same task (steps, relative) | 1.0 | 0.5 |
| Model calls in total | 162 | 164 |

The hopeless task uses 18 steps instead of 12, because it now tries four approaches before stopping. That is the
price of finishing the task that needs a fourth way. The old limits allowed three approaches and failed it; the
new ones finish it in 17 steps. The model calls stay about the same, because the long tasks now run to the end. The task-state block adds about 770
characters to each step's prompt (about 4%).

The existing intelligence benchmark still scores 1.00. On the full test suite, 1,896 tests pass. The only failures
are the 7 that also fail on the cloud machine without this change (no Office, no injection benchmark data, no
patch key).

## Talk: the Nova face and faster replies

- **Nova is the default face again.** People preferred it to the drawn person. The person is still there: set
  `localStorage` `jarvis.talk.face` to `person`.
- **Answering early.** The HUD already transcribes your words early, during the first short pause. Now, when
  that early text sounds finished, the HUD sends `talk_prefetch` and the model starts answering right then, while
  the HUD waits to be sure you've stopped.
  - When the turn arrives with the same words on the same conversation, the reply already in flight is used, so
    the first sentence is ready sooner.
  - Different words, a newer turn, more than 8 seconds, or carrying on talking: the early answer is dropped.
  - It doesn't run for Urdu (that speech service has a low free limit) or for "undo".
- The early transcription starts after a 200 ms pause (it was 240). The pause that ends a turn that sounds
  finished is now 320 ms (it was 420). The "hmm" filler comes after 600 ms (it was 750). A pause that sounds
  mid-sentence still waits 1.25 seconds, so you aren't cut off.
- Talk also knows your home city now.

## Settings > Check everything (`backend/app/checkup.py`, `frontend/src/checkup-ui.ts`)

One button at the top of Settings runs real checks in parallel. Each check has its own time limit, and one broken
check never hides the others. The checks:

- **Brain:** each provider with a key is called once.
- **Connections:** each connected service is called once.
- **Voice:** the online voice speaks one short sentence (not played), timed.
- **Hearing:** which speech-to-text engine is used, and whether its key is there.
- **About you:** your details are saved, and they are inside the prompts the agent and Talk actually send. This
  is checked, not assumed.
- **Business details:** checked for invoices and letters.
- **Chrome:** found or not.
- **Phone:** paired phones, and whether the PC can be reached from anywhere.
- **Memory store:** writing and reading back works.

Results are listed problems first, each with a one-line fix. Keys never appear in the results.

## Limitations (honest)

- The benchmark uses a scripted model. It shows that the machinery works; it can't show how much a real model on a
  real desktop gains. Expect smaller gains on simple tasks and bigger gains on long, repetitive ones.
- "Progress" means a new successful action. A tool that succeeds but does the wrong thing still counts as
  progress. The separate verify and proof layers are what catch that.
- Procedure matching is by wording (word overlap). Two very different tasks with similar words can get an
  unhelpful hint. The model is told to check the current state first, and a hint that makes things worse twice is
  retired.
- Early Talk answers cost one extra model call when you pause, sound finished, and then carry on talking. Replies
  are short, so the cost is small. `JARVIS_TALK_PREFETCH=0` turns it off.
- Check everything reports what it finds. It doesn't fix anything by itself (the phone "Fix" button and the
  Connections page still do that).
- None of this has been run on the real PC yet.
