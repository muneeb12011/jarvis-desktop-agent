# Lead and job fit

Status: built and tested in the cloud copy. **NOT VERIFIED ON REAL PC.**

## What it does
Jarvis judges each post it finds (on a social feed with `read_feed`, or on job boards with `find_leads`) against
what you actually want, keeps scrolling or searching when there isn't enough, and learns from what you keep and skip.
Nothing here sends anything: every message still goes through the review card (`outreach.review`, `approve_comments`).

## Inputs
- Lead profile (`set_lead_profile`): offer, good words, avoid words, audience, countries, and new:
  `goal` (clients / jobs / both), `work_mode` (remote / onsite / hybrid / any), `location` (city).
  Stored as extra keys in the existing `profile` table of `leads.db` (`leads.save_prefs` / `load_prefs`).
  Missing good words fall back to your personal profile's stack; missing location to `JARVIS_CITY`.
- Your history: lead statuses. interesting / drafted / approved / contacted / won = kept; skip = not for you.
- Long-term memory: up to 3 preference/fact memories about clients/jobs/work are shown to the model in the
  `read_feed` result ("check these still apply"). They are shown, not scored.

## Score (`app/fit.py`, pure code, deterministic, 0-100)
Start 30. Good words +8..+15 each (max +35); none of them -15; each avoid word -25.
Kind of post: someone asking for help / hiring +25 (+15 when you want jobs); a job post +25 for jobs (+8 for
clients); someone selling their own services or looking for work themselves -35; nothing asked -10.
Roman Urdu asks ("chahiye", "zaroorat", "koi ... bana sakta") count as asking.
Place: you want remote and it is on-site elsewhere -45; remote +8; you want on-site/hybrid and it is far -20,
near +12. Fresh (3 days) +8, older than 30 days -10. History: word log-odds from your kept vs skipped leads,
only after 4+ labelled leads with both kinds, capped at +-20.
Labels: good >= 50 (saved by default), maybe 30-49 (listed as "close but not saved"), poor < 30.
Job boards (`find_leads`) keep their old score and add only the place and history parts.

## State machine (`read_feed`)
read -> score new posts -> enough good ones? stop : scrolled max (default 15, up to 30)? stop :
3 reads in a row with no new posts (end of feed / not loading)? stop : scroll, wait 0.8 s, read.
Then save the best `count` good ones (score and reason stored), report what was left out and why, the close ones,
how many more good ones exist, and other searches to try when thin. `min_fit=0` gives the old behaviour.
`find_leads`: under 3 new leads from your first 3 words -> also searches your next 3 words once, and suggests searches.

## Invariants
- Never sends or posts; review cards are unchanged.
- Same post + same profile + same history = same score.
- History can move a score at most 20 points.
- A post is never padded in: fewer good ones than asked is reported as such.

## Failure modes
- No profile: scores by kind of post and freshness only, and tells the model to ask you and call set_lead_profile.
- Lead history unreadable: no history part (logged warning), no crash.
- Memory search fails: no memory line.
- Page doesn't mark posts: same fallback as before (page text, save_screen_leads).

## Flag and rollback
No new flag: `read_feed(min_fit=0)` is the old keep-everything behaviour. Rollback: restore from
`backend\logs\claude-fit-bundle.tgz` and delete `backend\app\fit.py`, `backend\tests\test_fit.py`.
New dependencies: none.
