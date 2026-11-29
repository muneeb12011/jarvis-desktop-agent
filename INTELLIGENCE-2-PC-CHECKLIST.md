# Intelligence overhaul: PC checklist (NOT VERIFIED ON REAL PC)

Restart Zuvo first (close it, run start-jarvis.bat).

1. Say "never open Edge". Settings > Rules and learning shows the rule. Then type "open edge": it refuses.
2. Say "use Edge for this task and open edge": Edge opens. Next request "open edge": refused again.
3. Open Chrome yourself. Say "use the existing window", then "open a new tab", then "search Microsoft 365".
   All of it happens in that same Chrome window. No new window, no other browser.
4. Say "close this tab". The tab you were in closes.
5. Time these, each should be about a second with no "thinking": "open notepad", "set volume to 30",
   "open my downloads folder", "create a new folder called Projects".
6. Say "open word" twice (if Word isn't installed). The second time it should go straight to word.new in Chrome,
   not try winword again. Settings > Rules and learning shows the pitfall.
7. Decline an approval card, and check that Zuvo doesn't try the same thing another way.
8. During a long task, type "stop". It stops at once. Try "pause", then "continue".
9. Say "don't modify notes.txt", then ask it to edit notes.txt. It refuses.
10. Say "stop talking". Replies stop being spoken. "You can talk again" brings voice back.
11. In Settings > Rules and learning, switch a rule Off, delete a pitfall, and switch "Learn from my use" off.
12. Optional: run the benchmark from a terminal: `curl -X POST -H "X-Jarvis-Token: <token>"
    http://127.0.0.1:8000/api/intel-bench/run`. The "after" score should beat "before".

Send the lines from the log around anything that goes wrong.
