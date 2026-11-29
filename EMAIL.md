# Email skills and typed-request fixes (2026-11-29)

## Important emails by day: `gmail_day(day)`
- `day`: today, yesterday, a weekday, "this week", or YYYY-MM-DD. A day still to come ("tomorrow's emails")
  means recent mail (7 days) that mentions that day: interviews, meetings, deadlines.
- Each email is scored in code (`mailsense.rate`), so the ranking isn't left to a model guess:
  - Gmail's Important and Starred labels add points, and the Promotions and Social tabs take them away;
  - mail from a person scores higher than noreply, newsletter or unsubscribe mail;
  - people you've written to in the last 90 days score higher;
  - interview, job, client, meeting, money and deadline words add points.
- The reasons are kept, so Zuvo can say why an email matters. Newsletters and promotions are hidden unless
  `important_only=false`.

## Job and client emails with their links: `email_opportunities(days, want)`
- Finds job, client and interview mail, reads the top ones in full, and pulls out the links inside them:
  apply, job post, client brief, meeting and document links.
- Google and Outlook redirect wrappers are unwrapped. Unsubscribe, tracking, image and social-footer links are
  dropped.
- A link whose words name one site but which goes to another is flagged CAREFUL.
- `save_as_leads=true` adds them to the saved leads.
- Zuvo opens a link only when the user picks it, and never submits an application without the user's go-ahead.
- `gmail_read` now also lists the useful links of any email.

## Fast personal emails: `email_find_address(name)` + `gmail_send_each(emails)`
- `email_find_address` looks up a person's real address in your mail history. It never guesses one.
- `gmail_send_each` sends up to 15 emails, one for each person, behind one approval card that shows all of them.
- Before the card is shown, `policy_engine` calls `mailsense.refusal` to check, in code:
  - the address is valid;
  - there's a subject and a greeting, and the greeting names THAT person;
  - there's no filler or "let's connect", and there's one clear question;
  - the email is under about 150 words;
  - no two emails share the same text, and no address appears twice;
  - nobody already emailed (`emailed.json`) gets another one unless the user's words name them.
- Each email that goes out is recorded in `emailed.json` and in `contacted.json` (recipients.py), so LinkedIn and
  email outreach share one "already contacted" list.
- `mailsense.py`, `typofix.py` and `emailed.json` are in `SAFETY_FILES`.

## Typed typo fixes: `typofix.fix(text)`
- Typed requests only, never voice. It runs in about 0.03 ms.
- Only words one or two letters off a command word are changed, and only when there's one clear best fix
  (open, gmail, linkedin, tomorrow, recruiter...).
- These are never changed:
  - about 2,250 real English words that sit close to a command word, taken from an English word-frequency list
    ("clone", "sand", "main", "leeds"), and Roman Urdu words;
  - names, text in quotes, links, email addresses, file paths, code and Urdu script.
- If more than 60% of the words would change, nothing is changed.
- The HUD shows `Read as: "..."`.
- `JARVIS_TYPOFIX=off` turns it off.
