# Knowledge v1 (2026-11-29)

One knowledge store on top of what Zuvo already had. Nothing old was rebuilt.

## What it does

- **Every fact has a source and a date.** Watched feeds and pages, GitHub, Gmail, Calendar, Slack and Discord
  events become facts automatically (`knowstore.LEARNER` is the third monitor handler, after alerts and the
  correlator). Events from the last 7 days are imported once at start.
- **Freshness.** Each fact is "fresh" for a while (news 3 days, a watched page 14 days, GitHub 2 days,
  research 30 days). After that it is labelled "may be out of date" and ranked lower. It is not deleted.
- **Confirmations.** The same thing from another source adds that source ("also: b.org"), not a copy.
- **Old versions.** When the same source says something new about the same thing (a watched page changed,
  research found a new answer on the same site), the new fact replaces the old one. The old one is kept and
  shows under "Older versions".
- **Conflicts.** When a different source says something different about the same thing, both are kept and
  flagged. Feeds > Disagreements shows both sides, and "Keep this one" settles it.
- **Zuvo uses it in answers.** The system prompt only gets counts and your topic names. For news, updates,
  versions or prices Zuvo calls `knowledge_search`, which returns facts with source, date and fresh/stale. The
  injection defense marks that tool untrusted, the same as web pages.
- **Background research.** "Research X" (or Feeds > Research) does one web search, reads up to 4 pages (one
  per site, public addresses only) and makes one AI call. The answer cites its pages as [1], [2]... and its
  facts are kept with their links. It runs one at a time, at most 12 a day, and runs no tools.
- **Daily briefing.** This uses no AI. At 08:00, or the first time Zuvo is open after that, it summarises
  today's reminders, important alerts, what is new in your sources by topic, disagreements, finished research
  and watches with a problem. It appears as a notice (the phone gets it too) and in Feeds > Briefing. Reading
  it aloud is off by default. "Brief me" now includes it too.
- **Feeds page.** A new header button opens it, next to Trace. It has Briefing, Latest (search and topic
  filter), Disagreements and Research. It refreshes every 10 seconds while open and does nothing while closed.

## Files

New:
- `backend/app/knowstore.py`
- `backend/app/research.py`
- `backend/app/briefing.py`
- `backend/app/knowledge_api.py`
- `backend/app/tools/knowledge_tools.py`
- `backend/tests/test_knowledge.py`
- `frontend/src/feeds-ui.ts`
- `frontend/ui-test/feeds.test.js`

Changed:
- `main.py`: monitor handler, start-up, briefing loop, API router.
- `prompts.py`: knowledge line.
- `tools/__init__.py`
- `tools/extras.py`: daily_briefing.
- `toolsets.py`: knowledge_search in core, new "knowledge" group.
- `provenance.py`, `guard.py`, `policy.py`, `policy_engine.py`: untrusted and persist marks.
- `frontend/src/index.html`: script tag.
- `ui-test/package.json`

Data: `knowledge.db` in the data folder.

## Quick check on the PC

1. Restart Zuvo.
2. A new Feeds button (a signal icon) is in the header. Open it. If you watch any feed or page, or have
   GitHub connected, Latest lists items with source, date and "fresh".
3. On Research, type "latest stable Python version" and press Research. After a minute or two it shows an
   answer with [1] [2] source buttons, and a notice says it is ready.
4. Ask Zuvo "what's new on <one of your watched feeds>". It should answer with the source and date.
5. On Briefing, press "Make it now".

## Round 2 (same day): useful to you, applying with your CV/portfolio, honest drafts

- **Learns what is useful to you.** When you open a fact in Feeds it counts as useful; when you hide one it
  counts as not useful. The words in your profile start out as useful. These become word weights, the same
  way lead scoring learns from leads you keep or skip, so nobody writes rules for it.
  - Feeds marks matching facts "for you: ...".
  - The briefing starts with "Worth your time".
  - Search ranks these facts higher.
- **Applying with your CV or portfolio** (`appkit.py`, `tools/apply_tools.py`):
  - `application_kit`: give it the post text. It says whether to send the CV, the portfolio or both, and why.
    For example, "send your CV" means the CV, and a client who wants to see your work gets the portfolio.
  - When you have several CVs it picks the one that matches the post best. Each time a CV goes to a lead that
    later replies (status "won"), that CV counts for more. The first time, it finds CV/resume files in
    Documents, Downloads and Desktop and asks you which ones to use.
  - `attach_file`: after Zuvo clicks a site's Upload CV button, it fills the Windows file picker with the CV
    and checks that the picker closed.
  - Safety: it only types into a real Windows file picker. Your saved CVs need a normal yes. Any other file
    needs a hard yes, so a web page can't get another file from your PC uploaded. The policy engine counts it
    as sending something out.
- **Honest drafts.** A draft message or comment that says "sent my CV", "resume attached", "I've applied" or
  "shared my portfolio" when nothing was sent is sent back for a rewrite. This happened on your PC: a comment
  said "Sent my CV over to Usama."

Quick check: say "Zuvo, find my CV". He lists the CV files he found; tell him which to keep and give him your
portfolio link. Then open a job post and say "apply to this with the right CV".

## Round 3: internet feeds, For you, Direction

- **Internet feeds** (`discover.py`): every 30 minutes Zuvo fetches fresh posts for your interests from Hacker
  News, dev.to, Google News and Reddit (no NSFW). Your interests come from your Direction path, your profile
  and what you click. A source that fails is paused for 20 minutes. Posts are kept 14 days.
- **For you** (Feeds' first tab): posts ranked by what you like plus how new they are. One click on More like
  this / Less like this is enough to change the ranking. New posts wait behind a "↑ new posts" pill so the
  list doesn't jump. Scroll to the bottom and older posts load, then the next page from the internet.
  Cards use the glass look.
- **Direction** (`direction.py`, `direction_api.py`, `direction-ui.ts`, Feeds > Direction or setup step 5):
  seven short questions, then three paths that fit you with the reason, a roadmap from Foundations to Mastery,
  a 4-week plan with tasks to tick, and today's step. Zuvo searches the internet for free lessons for the step
  (videos, courses, reading; https only) and opens them for you. When a stage is done he plans the next one.
  The AI writes the paths when a brain is set; otherwise a built-in set of 10 paths is used.
  Voice: "what should I do today?", "find me a lesson", "open lesson 1", "I finished task 2".
  Lesson results are outside text, so they are treated like web results (no actions from them).
- **Header fix**: the minimize and other header buttons no longer touch the right edge.
- **Fix (2026-11-29, Feeds empty)**: with no interests saved, nothing was searched. Now 19 always-on sources
  (Hacker News front page, Lobsters, GitHub trending, arXiv, dev.to top, and 14 AI/engineering blogs such as
  OpenAI, DeepMind, Hugging Face, Cloudflare, Netflix, Meta, InfoQ, Martin Fowler, Simon Willison) fill Feeds
  from the first minute, plus default searches until you have interests. All fetched in parallel; an empty
  store is filled right after start; an offline round retries in 5 minutes. Reddit is off: it blocks Zuvo.
