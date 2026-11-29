"""Who a message is really going to, and who has been messaged before (user report, 2026-11-29).

On the PC Zuvo typed an outreach message into the wrong person's chat, with another person's name in the
greeting, to someone the user had already messaged. Checked here, in code, before any personal message is typed
or sent in a messaging app:

1. The chat on screen: the person whose chat holds the keyboard focus (the header above the focused message box),
   read from UI Automation, and whether that chat already has messages in it.
2. The greeting must match that person ("Hi Sara" goes only into Sara's chat).
3. open_chat_with(name) said who the chat is for: the chat on screen must be that person.
4. Someone already messaged (by Zuvo, kept in contacted.json; or by the user: the chat already has messages) is
   not sent new outreach unless the user's own words name them.
5. The same message is never sent to a second person: each one is written for one person.

Pure checks plus one UI Automation read; nothing here clicks or types.
"""

from __future__ import annotations

import json
import logging
import re
import threading
import time
from dataclasses import dataclass, field

from . import config
from .platform_utils import IS_WINDOWS

logger = logging.getLogger(__name__)

FILE = config.DATA_DIR / "contacted.json"
_LOCK = threading.Lock()

_GREETING = re.compile(r"^\s*(?:hi|hey|hello|dear|salam|assalam[\w-]*|aoa)\s+(?:there\s+)?([A-Za-z][\w'’.-]*)", re.I)
_BOX = re.compile(r"write a message|type a message|message\b|reply|compose|aa?p ka paigham", re.I)
_PERSON = re.compile(r"^[A-Z][\w'’.-]+(?:\s+[A-Z][\w'’.-]*){0,4}$")
_NOT_A_NAME = re.compile(
    r"^(messaging|messages|message|new message|close|minimi[sz]e|maximi[sz]e|options|send|search|linkedin|"
    r"active now|available|mobile|online|home|my network|jobs|notifications|me|attach|emoji|gif|more)\b", re.I)


@dataclass
class Chat:
    name: str = ""  # the person the focused chat is with ('' when it can't be read)
    prior: int = 0  # messages already in that chat
    box: tuple = ()  # the focused message box


@dataclass
class _State:
    goal: str = ""
    expected: str = ""  # from open_chat_with
    expected_at: float = 0.0
    last: dict = field(default_factory=dict)  # norm text -> chat name, from the check before a send


STATE = _State()


def set_goal(goal: str) -> None:
    STATE.goal = goal or ""
    STATE.expected, STATE.expected_at, STATE.last = "", 0.0, {}


def expect(name: str) -> None:
    """open_chat_with opened this person's chat."""
    STATE.expected, STATE.expected_at = " ".join((name or "").split()), time.time()


def _norm(text: str) -> str:
    return " ".join(str(text or "").lower().split())


def _key(name: str) -> str:
    return " ".join(re.findall(r"[a-z]+", (name or "").lower()))


def greeting_name(text: str) -> str:
    m = _GREETING.match(text or "")
    return m.group(1).strip(".,") if m else ""


def body(text: str) -> str:
    """The message without its greeting line ("Hi Sara," ...), to compare messages across people."""
    t = _norm(text)
    t = re.sub(r"^(hi|hey|hello|dear|salam|assalam[\w-]*|aoa)\s+(there\s+)?[\w'’.-]+[,!.]?\s*", "", t)
    return re.sub(r"[^a-z0-9 ]+", "", t).strip()


def same_person(a: str, b: str) -> bool:
    """'Sara' / 'Sara Khan' / 'sara khan (she/her)': the first name matches and no other word contradicts it."""
    ka, kb = _key(a).split(), _key(b).split()
    if not ka or not kb:
        return False
    if ka[0] != kb[0]:
        return False
    shorter, longer = (ka, kb) if len(ka) <= len(kb) else (kb, ka)
    return all(w in longer for w in shorter)


def named_in(goal: str, name: str) -> bool:
    """Do the user's own words name this person (first name at least)?"""
    k = _key(name).split()
    return bool(k) and re.search(rf"\b{re.escape(k[0])}\b", _key(goal)) is not None


# --- the chat on screen


def partner(nodes: list[tuple[str, str, tuple]], box: tuple) -> Chat:
    """The chat around the message box: the nearest person-name header above it in the same column, and how
    many message rows sit between that header and the box."""
    if not box:
        return Chat()
    bl, bt, br, _bb = box
    best, best_gap = None, 10**9
    for ctype, name, r in nodes:
        if ctype not in ("Heading", "Hyperlink", "Text", "Button"):
            continue
        n = " ".join((name or "").split())
        if not n or len(n) > 60 or not _PERSON.match(n) or _NOT_A_NAME.match(n) or re.search(r"\d", n):
            continue
        l, t, rr, b = r
        if b > bt or bt - b > 900:  # above the box, in the same chat
            continue
        if rr < bl or l > br:  # same column
            continue
        gap = bt - b
        # The header sits at the top of the chat: prefer the highest name within the chat (the farthest up),
        # but message senders also show names; Headings win over plain text.
        weight = gap + (150 if ctype == "Heading" else 0)
        if best is None or weight > best_gap:
            best, best_gap = (n, r), weight
    if best is None:
        return Chat(box=box)
    name, hr = best
    prior = sum(1 for ctype, n, r in nodes if ctype == "ListItem" and r[1] >= hr[3] - 2 and r[3] <= bt + 2
                and not (r[2] < bl or r[0] > br))
    return Chat(name=name, prior=prior, box=box)


def read_chat() -> Chat:
    """The chat holding the keyboard focus in the window in front (Windows, UI Automation)."""
    if not IS_WINDOWS:
        return Chat()
    try:
        from pywinauto.uia_defines import IUIA
        from pywinauto.uia_element_info import UIAElementInfo

        from . import peoplelist, winapi

        focused = UIAElementInfo(IUIA().get_focused_element())
        r = focused.rectangle
        box = (int(r.left), int(r.top), int(r.right), int(r.bottom))
        fg = winapi.foreground()
        if not fg:
            return Chat(box=box)
        return partner(peoplelist.read_nodes(fg.hwnd, budget=2.5), box)
    except Exception:
        logger.debug("reading the chat failed", exc_info=True)
        return Chat()


READ = read_chat  # tests swap this


# --- people already messaged


def _load() -> dict:
    try:
        return json.loads(FILE.read_text(encoding="utf-8"))
    except Exception:
        return {}


def contacted(name: str) -> dict | None:
    k = _key(name)
    if not k:
        return None
    data = _load()
    if k in data:
        return data[k]
    return next((v for kk, v in data.items() if same_person(kk, k)), None)


def sent_to_other(text: str, name: str) -> str:
    """The name of someone else who already got this same message ('' none)."""
    b = body(text)
    if len(b) < 25:
        return ""
    for k, v in _load().items():
        if same_person(k, name):
            continue
        if any(body(m.get("text", "")) == b for m in v.get("messages", [])):
            return v.get("name") or k
    return ""


def remember(name: str, text: str, site: str = "") -> None:
    if not _key(name):
        return
    with _LOCK:
        data = _load()
        k = _key(name)
        entry = data.setdefault(k, {"name": name, "site": site, "messages": []})
        entry["messages"] = (entry.get("messages", []) + [{"text": str(text)[:2000], "at": time.time()}])[-20:]
        try:
            FILE.write_text(json.dumps(data, indent=1), encoding="utf-8")
        except Exception:
            logger.warning("could not save %s", FILE, exc_info=True)


def mark_after_send(text: str) -> None:
    """After a send went through: remember who got it (the chat the check before the send saw)."""
    name = STATE.last.get(_norm(text)) or STATE.expected
    if name:
        remember(name, text)


# --- the check


def check(text: str, window: str) -> tuple[str, str]:
    """(refusal, recipient) for typing or sending `text` in a messaging app. refusal '' = fine to go on to the
    usual review card; recipient = who the chat on screen is with ('' unknown)."""
    t = str(text or "").strip()
    if not t:
        return "", ""
    greet = greeting_name(t)
    chat = READ()
    who = chat.name
    goal = STATE.goal
    expected = STATE.expected if time.time() - STATE.expected_at < 900 else ""
    if who and expected and not same_person(who, expected):
        return (f"Not typed: the chat on screen is with {who}, but you opened the chat for {expected}. Open "
                f"{expected}'s chat (open_chat_with) and check the name at the top before typing."), who
    if greet and who and not same_person(greet, who.split()[0]) and not same_person(greet, who):
        return (f"Not typed: this message says \"Hi {greet}\" but the chat on screen is with {who}. Read the "
                "name at the top of the chat first, and write this person's own message."), who
    if greet and not who and expected and not same_person(greet, expected.split()[0]):
        return f"Not typed: this message says \"Hi {greet}\" but the chat was opened for {expected}.", ""
    person = who or expected or greet
    if person and not named_in(goal, person):
        before = contacted(person)
        if before:
            when = time.strftime("%d %b %H:%M", time.localtime(before["messages"][-1]["at"])) if before.get("messages") else "before"
            return (f"Not typed: {person} was already messaged ({when}). Don't send outreach to the same person "
                    "twice; skip them unless the user names them."), who
        if chat.prior > 0 and _outreach(goal):
            return (f"Not typed: the chat with {person} already has {chat.prior} message(s), so you two have "
                    "already talked. Skip them for new outreach unless the user names them."), who
    other = sent_to_other(t, person)
    if other:
        return (f"Not typed: this exact message already went to {other}. Each person gets a message written for "
                "them: rewrite it from this person's own headline."), who
    if who:
        STATE.last[_norm(t)] = who
    return "", who


_OUTREACH = re.compile(r"recruit|founder|outreach|cold|connections?|people|leads?|prospects?|hiring|\b\d+\b|everyone|each", re.I)


def _outreach(goal: str) -> bool:
    return bool(_OUTREACH.search(goal or ""))


def looks_personal(text: str) -> bool:
    """A message to a person (greeting or a few sentences), not a search query or a URL."""
    t = str(text or "").strip()
    return bool(greeting_name(t)) or (len(t) > 60 and len(re.findall(r"[.?!]", t)) >= 2)
