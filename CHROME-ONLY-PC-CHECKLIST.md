# Chrome only: PC checklist (NOT VERIFIED ON REAL PC)

Restart Zuvo first (close it, run start-jarvis.bat).

1. Open Chrome yourself, with a blank New Tab in front. Say or type "open office.com". It should load in THAT tab.
   No new browser window, no Edge.
2. With Chrome on some other page, say "open sheets.new". A new tab opens in your Chrome, already signed in.
3. Say "open a new word file". It should open word.new in Chrome (or Word itself if it's installed).
4. Say "open the pythonguide pdf from downloads in chrome". It opens in Chrome, and the reply doesn't say
   "Done" next to "(Not done...)".
5. Ask "search M365 on microsoft". No "browser browser navigate" lines in the log: only open_url or screen steps.
6. Type "open edge". Zuvo should refuse and say it's using Chrome only.
7. Restart Zuvo and repeat step 2: the Chrome-only rule must still hold.
8. Say "talk in English with me", then write something in Roman Urdu. The reply should be in English.
9. Start a long task, then talk normally near the mic (or play a video). The task should keep going; you see
   "I'll do that when the current task is done". Saying "stop" still stops it.
10. Watch a few replies: no "thought" text, no Chinese/Hindi words, no stray symbols.

If something is wrong, send the lines from the log (or `backend/logs/jarvis.log`) around it.
