# Lead and job fit: PC checklist (NOT VERIFIED ON REAL PC yet)

Restart Jarvis (start-jarvis.bat) first.

1. Say: "I'm looking for clients who need React or Shopify websites, remote only, not WordPress."
   Expected: Jarvis calls set_lead_profile and answers with "Goal: clients; work: remote".
2. Open a Facebook group or search for "need website" in Chrome. Say: "find me 5 people who need a website here".
   Expected: it scrolls by itself, the reply lists up to 5 posts each with "fit NN: ..." reasons, and says how many
   it left out because they were selling their own services.
3. On a thin page (a small group). Expected: it stops at the end of the feed ("reached the end of the feed"),
   says "Only N of 5", and suggests other searches. It does not pad the list.
4. Say: "lead 12 is not for me" (use a real id). Expected: "Similar posts will rank lower from now on."
   After 4+ kept/skipped leads, similar posts show "like ones you skipped/kept" in the reason.
5. Say: "find me remote React jobs" (goal jobs). Expected: job posts kept, on-site jobs in other cities dropped.
6. Say: "I want on-site jobs in Lahore", then search a LinkedIn jobs feed. Expected: "near Lahore" in reasons.
7. Ask it to comment on or message one of the found posts. Expected: the review card still appears before any
   send (no change from the screen-safety fixes).
8. Say: "find leads" with a profile of 6+ words when the boards are quiet. Expected: "I also searched: ..." and
   "Thin results. Try find_leads with one of: ...".
9. Tell me any post it judged wrong (copy the post text and what you expected): those are the training examples.
