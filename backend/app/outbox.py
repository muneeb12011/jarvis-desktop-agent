"""
Messages typed into apps for other people: review before sending, and never twice.

The agent records what it typed and what it sent in the current request (`Outbox`, one per request). The policy
engine asks :func:`review` before every screen action that would send a message:

- typing with Enter, pressing Enter on a box that holds text, or clicking a Send / Post / Reply button,
- while the window in front is a messaging, social or e-mail app (WhatsApp, LinkedIn, Messenger, Gmail, ...).

Each one needs a HardConfirm card that shows the recipient (the window and chat on screen) and the exact text,
even in "work without asking". A message the request already sent, or the same text typed again into the same
window, gets a card that says so first (the duplicate typing/sending you saw).

Pure bookkeeping plus one window lookup; nothing here touches the screen.
"""

from __future__ import annotations

import re
import time
from dataclasses import dataclass, field

_MESSAGING = re.compile(
    r"whatsapp|telegram|signal|linkedin|messenger|facebook|instagram|\bx\.com\b|twitter|slack|teams|discord|skype|"
    r"outlook|olk\.exe|gmail|\bmail\b|thunderbird|reddit|tiktok|snapchat|viber|wechat|imo\b|fiverr|upwork|"
    r"\binbox\b|\bchat\b|\bdms?\b|direct messages?",
    re.I,
)
_SEND_BUTTON = re.compile(r"^\s*(send|send now|post|reply|reply all|submit|share|tweet|publish|comment|bhejo|بھیجیں|ارسال)\b", re.I)


def is_messaging(window: str) -> bool:
    return bool(window and _MESSAGING.search(window))


def _key(window: str) -> str:
    """Which app a window belongs to ('chrome.exe'): titles change as chats get new messages, the app doesn't."""
    w = (window or "").lower()
    return w.split(" | ")[-1].strip() if " | " in w else w.strip()


def _norm(text: str) -> str:
    return " ".join(str(text or "").split()).lower()


@dataclass
class Entry:
    text: str
    window: str
    at: float


@dataclass
class Outbox:
    typed: list[Entry] = field(default_factory=list)
    sent: list[Entry] = field(default_factory=list)

    def pending_text(self, window: str) -> str:
        """The last text typed into this window and not yet sent."""
        for e in reversed(self.typed):
            if _key(e.window) == _key(window) and not any(_norm(s.text) == _norm(e.text) and s.at >= e.at for s in self.sent):
                return e.text
        return ""

    def record(self, tool: str, args: dict, ok: bool, window: str, sent_text: str = "") -> None:
        """After a step ran: what it typed, and what it sent."""
        if not ok:
            return
        now = time.time()
        if tool == "type_text" and args.get("text"):
            self.typed.append(Entry(str(args["text"]), window, now))
            del self.typed[:-50]
        if sent_text:
            self.sent.append(Entry(sent_text, window, now))
            del self.sent[:-50]

    def already_sent(self, text: str, window: str) -> Entry | None:
        t = _norm(text)
        return next((e for e in reversed(self.sent) if t and _norm(e.text) == t and _key(e.window) == _key(window)), None)

    def already_typed(self, text: str, window: str) -> Entry | None:
        t = _norm(text)
        return next((e for e in reversed(self.typed) if t and _norm(e.text) == t and _key(e.window) == _key(window)), None)


def send_text(name: str, args: dict, outbox: Outbox | None, window: str, element_name: str = "") -> str | None:
    """The text this screen action would send, or None when it doesn't send anything."""
    if name == "type_text" and args.get("press_enter"):
        return str(args.get("text", ""))
    if outbox is None:
        return None
    if name == "press_keys":
        from .actuator import normalize_keys

        if tuple(normalize_keys(args.get("keys") or [])) in (("enter",), ("ctrl", "enter")):
            pending = outbox.pending_text(window)
            return pending or None
        return None
    if name == "click_element" and element_name and _SEND_BUTTON.search(element_name):
        return outbox.pending_text(window) or ""
    return None


def _when(at: float) -> str:
    return time.strftime("%H:%M:%S", time.localtime(at))


def review(name: str, args: dict, outbox: Outbox | None, window: str, element_name: str = "") -> str:
    """The review card's text for a send in a messaging app, or '' when this step needs none."""
    w = window or ""
    title = (w.rsplit(" | ", 1)[0] if w.lower().endswith(".exe") and " | " in w else w).strip()
    text = send_text(name, args, outbox, window, element_name)
    if name == "type_text" and text is None and outbox is not None and is_messaging(window):
        again = outbox.already_sent(str(args.get("text", "")), window) or outbox.already_typed(str(args.get("text", "")), window)
        if again:
            done = "sent" if outbox.already_sent(str(args.get("text", "")), window) else "typed"
            return (
                f"I already {done} this exact text into {title or 'this window'} at {_when(again.at)} in this request. "
                f'Typing it again would duplicate it:\n\n"{str(args.get("text", ""))[:1500]}"\n\nType it again?'
            )
        return ""
    if text is None or not is_messaging(window):
        return ""
    head = "Send this message?"
    if outbox is not None and text:
        again = outbox.already_sent(text, window)
        if again:
            head = f"ALREADY SENT at {_when(again.at)} in this request. Send it AGAIN?"
    shown = f'"{text[:1500]}"' if text else "(the text in the box; I can't read it back, check the screen)"
    return (
        f"{head}\nTo: {title or 'the chat on screen'} (check the chat name on screen)\nMessage: {shown}\n"
        "It goes to a real person and can't be taken back."
    )
