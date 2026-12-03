"""Wire the diary in (DIARY.md). Safe to run twice. Run from the screen-agent folder: python apply_diary.py"""
import sys
from pathlib import Path

APP = Path(__file__).resolve().parent / "backend" / "app"

EDITS = [
    ("tools/__init__.py", "        autopilot_tools,\n", "        diary_tools,\n", "diary_tools,"),
    ("toolsets.py", 'CORE |= {"unfinished_tasks", "task_note"}  # carry on after a shutdown (CONTINUITY.md)\n',
     'CORE |= {"diary"}  # what happened on any day, kept for good (DIARY.md)\n', 'CORE |= {"diary"}'),
    ("prompts.py", "- CONTINUING:", None, "- DIARY:"),
    ("main.py", '        logger.exception("autopilot/continuity failed to start")\n',
     "    try:  # the diary: one entry per day, kept for good (DIARY.md)\n"
     "        from . import diary\n\n"
     "        diary.start()\n"
     "    except Exception:\n"
     '        logger.exception("diary failed to start")\n', "diary.start()"),
]
RULE = ('- DIARY: "what did I / you do yesterday, on 2 Nov, last week, a month ago", "what happened in November", '
        '"when did I last pay / send / make ..." = diary (when, or search for words). It is kept for good; activity '
        'tools only keep 30 days of app time. Answer from it in a few plain lines, newest first.\n')


def main() -> int:
    for rel, anchor, add, mark in EDITS:
        p = APP / rel
        raw = p.read_bytes().decode("utf-8")
        crlf = "\r\n" in raw
        s = raw.replace("\r\n", "\n")
        if mark in s:
            print(f"already {rel}")
            continue
        i = s.find(anchor)
        if i < 0:
            print(f"ANCHOR MISSING in {rel}: {anchor[:60]!r}")
            return 1
        if add is None:  # a prompt rule goes before the anchor line
            s = s[:i] + RULE + s[i:]
        else:
            j = i + len(anchor)
            s = s[:j] + add + s[j:]
        if crlf:
            s = s.replace("\n", "\r\n")
        p.write_bytes(s.encode("utf-8"))
        print(f"updated {rel}")
    print("done")
    return 0


if __name__ == "__main__":
    sys.exit(main())
