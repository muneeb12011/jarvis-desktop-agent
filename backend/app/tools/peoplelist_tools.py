"""people_on_page and open_chat_with: outreach on a list of people open in the browser (peoplelist.py)."""

from __future__ import annotations

import time

from .. import peoplelist, recipients
from . import ToolResult, tool

# The last list read, so open_chat_with can find someone by name after more scrolling.
SEEN: dict[str, peoplelist.Person] = {}
GOOD = 40


@tool(
    "people_on_page",
    "Read the people on a list page open in the browser (LinkedIn My Network > Connections, LinkedIn search "
    "results, followers) as TEXT, scrolling by itself until it has enough or the list ends, and rank who fits: "
    "recruiters, founders or hiring managers, in IT or not. One call replaces scrolling and reading screenshots. "
    "Returns name, headline, score and why. Next: open_chat_with(name) to open a message box.",
    {
        "want": {"type": "string", "description": "Who to find, in the user's words, e.g. 'recruiters and founders in IT'"},
        "count": {"type": "integer", "description": "How many good matches to find (default 10, up to 40)"},
        "max_scrolls": {"type": "integer", "description": "Most scrolls before stopping (default 10, up to 40)"},
    },
    category="leads",
    ui_thread=True,
)
def people_on_page(want: str = "", count: int = 10, max_scrolls: int = 10) -> ToolResult:
    from .. import actuator, grounding, winapi

    win = winapi.bring_browser_forward()  # never the app in front (it read the Claude window once)
    if not win:
        return ToolResult("Chrome isn't open. Open the list of people in Chrome first.", ok=False)
    count = max(1, min(40, int(count or 10)))
    max_scrolls = max(0, min(40, int(max_scrolls if max_scrolls is not None else 10)))
    left, top, right, bottom = win.rect
    cx, cy = left + (right - left) * 2 // 5, top + (bottom - top) // 2  # left of centre: clear of the HUD and pop-ups
    found: dict[str, peoplelist.Person] = {}

    def read() -> int:
        new = 0
        for p in peoplelist.parse(peoplelist.read_nodes(win.hwnd)):
            old = found.get(p.key)
            if old is None:
                found[p.key] = p
                new += 1
            elif p.headline and not old.headline:
                found[p.key] = p
        return new

    def good() -> list:
        return [p for p in found.values() if peoplelist.score(p.headline, want)[0] >= GOOD]

    read()
    scrolls, stale = 0, 0
    while len(good()) < count and scrolls < max_scrolls and stale < 2:
        try:
            sx, sy = grounding.physical_send(cx, cy, "scroll")  # the HUD steps aside if it's there
        except Exception:
            sx, sy = cx, cy
        actuator.scroll(-10 * 120, sx, sy, checked=True)
        scrolls += 1
        time.sleep(1.0)  # the next people load
        stale = 0 if read() else stale + 1  # nothing new twice: the end of the list
    if not found:
        return ToolResult(
            f"'{win.title}' doesn't list people I can read (no 'Message' or 'Connect' buttons). Take one screenshot "
            "and read it instead.", ok=False)
    SEEN.update(found)
    ranked = sorted(found.values(), key=lambda p: -peoplelist.score(p.headline, want)[0])
    done = [p for p in ranked if recipients.contacted(p.name) and not recipients.named_in(recipients.STATE.goal, p.name)]
    ranked = [p for p in ranked if p not in done]  # already messaged: never outreach twice
    hits = [p for p in ranked if peoplelist.score(p.headline, want)[0] >= GOOD][:count]
    end = " (reached the end of the list)" if stale >= 2 else ""
    lines = [f"Read {len(found)} people in {scrolls} scroll(s){end}. {len(hits)} fit '{want or 'recruiters, founders'}':"]
    for n, p in enumerate(hits, 1):
        s, why = peoplelist.score(p.headline, want)
        lines.append(f"{n}. {p.name}: {p.headline or '(no headline)'} [fit {s}: {why}]")
    if done:
        lines.append("Left out, already messaged: " + ", ".join(p.name for p in done[:10]))
    if not hits:
        lines.append("Nobody fits well. Closest: " + " | ".join(f"{p.name}: {p.headline[:60]}" for p in ranked[:5]))
    lines.append("To write to one: open_chat_with(name). Only send if the user asked you to message them; otherwise "
                 "draft the messages and show them first.")
    return ToolResult("\n".join(lines))


@tool(
    "open_chat_with",
    "Open the message box for a person on the list page that is open (after people_on_page). Finds their "
    "'Message' control by name, scrolls it into view and clicks it. It doesn't type or send anything.",
    {"name": {"type": "string", "description": "The person's name as people_on_page listed it"}},
    ["name"],
    category="leads",
    ui_thread=True,
    mutates=True,
)
def open_chat_with(name: str) -> ToolResult:
    from .. import actuator, grounding, winapi
    from . import screen

    win = winapi.bring_browser_forward()
    if not win:
        return ToolResult("Chrome isn't open.", ok=False)
    who = " ".join((name or "").split())
    known = SEEN.get(who.lower())
    names = [f"Send a message to {who}", f"Message {who}"] + ([known.anchor] if known and known.anchor else [])
    info = peoplelist.find_control(win.hwnd, names)
    if info is None:
        return ToolResult(f"I can't find a Message button for {who} on this page. Scroll to them or call "
                          "people_on_page again.", ok=False)
    try:
        from pywinauto.uia_defines import get_elem_interface

        get_elem_interface(info.element, "ScrollItem").ScrollIntoView()
        time.sleep(0.5)
    except Exception:
        pass
    r = info.rectangle
    x, y = (r.left + r.right) // 2, (r.top + r.bottom) // 2
    try:
        sx, sy = grounding.physical_send(x, y, "click_element")
    except Exception as e:
        return ToolResult(f"Not clicked: {e}", ok=False)
    actuator.click(sx, sy, checked=True)
    recipients.expect(who)  # typing is checked against this person's chat (recipients.py)
    time.sleep(0.8)
    return screen._observe(f"Opened the message box for {who}. Check the name at the top of the chat is {who} and that "
                           "you haven't talked before (earlier messages in it); if you have, close it and skip them. "
                           f"Then type the message written for {who} with type_text(press_enter=true).")
