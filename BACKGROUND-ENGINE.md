# Background engine: what changed and what is true (2026-12-03)

## Audit of what was there before
- Jobs ran inside the backend as asyncio tasks: at most 3 at once, a 45-minute limit, and pause, resume and cancel.
- A restart marked every job "interrupted": the work was lost and queued jobs vanished.
- There was no priority, no scheduling inside jobs, no stall detection and no memory backpressure.
- There was no emergency stop for jobs only.
- Nothing stopped a retried job from sending the same message twice.

## What it does now
- **Persistent queue** (`jobstore.py`, `DATA_DIR/jobqueue.db`, SQLite WAL, every write in a transaction). It keeps
  every job: its task, priority, start time, status, attempts and latest checkpoint.
- **Checkpoints after every step:** the steps, the plan with its ticks, what last worked, and what the job said.
- **Resume after a restart.** A job you started (not one Zuvo started for itself), under 3 attempts, comes back
  queued with a note:
  - what is already done
  - where the plan stopped
  - what must not be repeated

  The rest are marked interrupted. `JARVIS_JOBS_RESUME=off` keeps the old behaviour. The phone is told when jobs
  are resumed.
- **Exactly once.** Every irreversible action a job completes is written to a ledger, keyed by the tool and its
  exact arguments: sends, payments, installs, deletes, overwrites, and shell commands that change something. The
  same action again in that job is refused with "Already done before the restart". Read-only shell commands are
  not recorded, so a resumed job can always look around again. If the ledger fails, the tool call is never
  broken.
- **Priority:** 0 (urgent) to 3 (low). When a slot frees up, the most urgent waiting job gets it.
- **Scheduling:** "start in N minutes", up to 7 days. Scheduled jobs survive restarts.
- **Stall watchdog:** 10 minutes with no activity at all stops the job. Time paused or waiting for your OK
  doesn't count. Your phone is told.
- **Backpressure:**
  - at most 25 waiting jobs
  - new jobs wait while memory use is at 92% or more
- **Emergency stop:** the `stop_all_jobs` tool. The phone's "Stop everything" now also cancels queued and
  scheduled jobs.
- **Phone:**
  - a Reply button on question, alert and urgent notifications opens the chat ready to type
  - alerts for hung or timed-out tasks and for tasks resumed after a restart
- **Permissions are unchanged.** A resumed job goes through the same approvals, policy engine and guard. It gets
  no new rights.

## Tested (in the cloud, Linux)
- `tests/test_jobstore.py`: 15 tests pass. They cover:
  - recovery and the attempt limit
  - resume switched off
  - a corrupted checkpoint
  - the resume note
  - ledger keys
  - scheduling
  - end to end: a job sends, Zuvo "crashes" and restarts, the resumed job tries the same send, the send is
    refused, and it really ran once
  - priority order, backpressure, a hung job, and the emergency stop
- Full suite: 1,928 pass. 7 fail, the same 7 that need Windows or Office and always fail in the cloud.

## Not done or not verified (honestly)
- **No process isolation.** Jobs still run inside the backend process. A crash of the backend stops them all;
  they then resume from their checkpoints on the next start. Separate worker processes would be the next step.
- **Closing the HUD:** whether the backend keeps running after you close the HUD window has not been checked on
  your PC. If it stops, jobs resume on the next start.
- **A step cut off mid-way:** if Zuvo dies in the middle of an irreversible step (after the send left, before
  the ledger write), that one step can't be known for sure. The resume note tells the job to check the current
  state first.
- **Event triggers and recurring schedules** stay with Routines (unchanged). The job engine adds delayed starts
  only.
- Nothing here has run on your PC yet.

## Install (PC online)
1. Back up these files.
2. Check that the PC's `jobs.py` and `tools/automation.py` match the `.orig` copies here.
3. Copy everything under `backend/` and `mobile/` over the PC folder, after autonomy, platform and privacy. These
   copies are the newest:
   - `agent.py`, `main.py` and `conftest.py` include the autonomy and platform changes
   - `mobile_web` includes phone-premium
