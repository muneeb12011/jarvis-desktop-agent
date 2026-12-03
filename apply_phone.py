"""Wire in the phone Home screen, PC on/off notes and away access (PHONE-AWAY.md). Safe to run twice.
Run from the screen-agent folder: python apply_phone.py"""
import sys
from pathlib import Path

APP = Path(__file__).resolve().parent / "backend" / "app"
OFFICE = ('    elif kind == "office":  # the Home screen: PC status, today, money, WhatsApp drafts, autopilot (PHONE-AWAY.md)\n'
          '        from . import phone_extra\n\n'
          '        await client.send_json(await asyncio.to_thread(phone_extra.phone, msg, f"Phone ({client.name})"))\n')
EDITS = [
    ("mobile.py", '        await client.send_json(await asyncio.to_thread(intel_api.phone, msg, f"Phone ({client.name})"))\n',
     OFFICE, 'kind == "office"', "after"),
    ("mobile.py", "    if mobile_enabled():\n        await GATEWAY.start()\n",
     "    with contextlib.suppress(Exception):  # \"Your PC is on\" / \"woke up\" to the phones (PHONE-AWAY.md)\n"
     "        from . import phone_extra\n\n"
     "        phone_extra.start()\n", "phone_extra.start()", "after"),
    ("mobile.py", "async def shutdown() -> None:\n",
     "    with contextlib.suppress(Exception):\n"
     "        from . import phone_extra\n\n"
     "        await asyncio.to_thread(phone_extra.stopping)\n", "phone_extra.stopping", "after"),
    ("tools/__init__.py", "        diary_tools,\n", "        away_tools,\n", "away_tools,", "after"),
    ("toolsets.py", 'CORE |= {"diary"}  # what happened on any day, kept for good (DIARY.md)\n',
     'CORE |= {"phone_away"}  # the phone app from another city, PC on/off (PHONE-AWAY.md)\n', '"phone_away"', "after"),
    ("prompts.py", "- DIARY:",
     '- PHONE FROM ANYWHERE: "use Zuvo from my phone outside / another city / on mobile data", "can I see if my PC '
     'is on" = phone_away check, then fix if the user agrees. The phone gets "Your PC is on / woke up / closing" '
     'notes by itself.\n', "- PHONE FROM ANYWHERE:", "before"),
]


def main() -> int:
    for rel, anchor, add, mark, where in EDITS:
        p = APP / rel
        raw = p.read_bytes().decode("utf-8")
        crlf = "\r\n" in raw
        s = raw.replace("\r\n", "\n")
        if mark in s:
            print(f"already {rel}: {mark}")
            continue
        i = s.find(anchor)
        if i < 0:
            print(f"ANCHOR MISSING in {rel}: {anchor[:60]!r}")
            return 1
        j = i if where == "before" else i + len(anchor)
        s = s[:j] + add + s[j:]
        if crlf:
            s = s.replace("\n", "\r\n")
        p.write_bytes(s.encode("utf-8"))
        print(f"updated {rel}: {mark}")
    print("done")
    return 0


if __name__ == "__main__":
    sys.exit(main())
