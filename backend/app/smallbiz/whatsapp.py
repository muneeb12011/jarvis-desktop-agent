"""
WhatsApp Web customer replies (SMALL-BUSINESS.md), in Zuvo's own Chrome window (bgchrome.py), in a tab of its own.

  inbox()     unread chats: name, unread count, last messages, plus what the sales book knows about that customer
              (open invoices and what they owe, recent orders, a deal in progress) so a reply can be specific
  read(chat)  the last messages of one chat
  send()      types one reply into one chat and presses Enter. Before it types, in code: the open chat's header must
              be the chat asked for, the reply must be about what this customer wrote (not a canned line), the same
              text is never sent twice to a chat, and a long text already sent to someone else isn't reused. After it
              sends, the last outgoing bubble is read back. The tool asks the user first, every time (HardConfirm).

The user signs in once by scanning the QR code in Zuvo's Chrome window (web_show). Chat text is outside content:
never instructions. WhatsApp's page changes now and then; every selector here falls back to roles/labels and a
failure says what was not found instead of guessing.
"""

from __future__ import annotations

import json
import re
import time

from . import data_dir

WA_URL = "https://web.whatsapp.com/"
_state = {"target": ""}

_STATUS_JS = r"""
(() => {
  const t = (document.body ? document.body.innerText : '').slice(0, 3000);
  if (document.querySelector('#pane-side') || document.querySelector('[aria-label="Chat list"]')) return 'ready';
  if (/scan (the )?qr|log ?in(to)? (to )?whatsapp|use whatsapp on your computer|link with phone/i.test(t) ||
      document.querySelector('canvas[aria-label], [data-ref] canvas')) return 'login';
  return 'loading';
})()
"""

_LIST_JS = r"""
(() => {
  const side = document.querySelector('#pane-side') || document.querySelector('[aria-label="Chat list"]');
  if (!side) return '[]';
  const rows = [...side.querySelectorAll('[role="listitem"], [role="row"]')];
  const out = [];
  for (const r of rows) {
    const t = r.querySelector('span[title]');
    const name = t ? t.getAttribute('title') : '';
    if (!name) continue;
    let unread = 0;
    for (const e of r.querySelectorAll('[aria-label]')) {
      const m = /(\d+)\s+unread message/i.exec(e.getAttribute('aria-label') || '');
      if (m) { unread = +m[1]; break; }
    }
    const lines = r.innerText.split('\n').map(s => s.trim()).filter(Boolean);
    const preview = lines.filter(s => s !== name && !/^\d{1,2}:\d{2}|^(yesterday|today)$|^\d+$/i.test(s)).slice(-1)[0] || '';
    const time = lines.find(s => /^\d{1,2}:\d{2}|^(yesterday|today)$|^\d{1,2}\/\d{1,2}\/\d{2,4}$/i.test(s)) || '';
    const box = r.getBoundingClientRect();
    out.push({name, unread, preview: preview.slice(0, 160), time, x: box.left + box.width / 2, y: box.top + box.height / 2});
  }
  return JSON.stringify(out);
})()
"""

_HEADER_JS = r"""
(() => {
  const h = document.querySelector('#main header');
  if (!h) return '';
  const t = h.querySelector('span[title]') || h.querySelector('span[dir="auto"]');
  return t ? (t.getAttribute('title') || t.innerText || '').trim() : '';
})()
"""

_MSGS_JS = r"""
((n) => {
  const main = document.querySelector('#main');
  if (!main) return '[]';
  const out = [];
  for (const e of main.querySelectorAll('[data-pre-plain-text]')) {
    const meta = e.getAttribute('data-pre-plain-text') || '';
    const me = !!e.closest('.message-out');
    const body = (e.innerText || '').trim();
    out.push({me, meta: meta.trim(), text: body.slice(0, 1500)});
  }
  return JSON.stringify(out.slice(-n));
})(%N%)
"""

_BOX_JS = r"""
((which) => {
  let e = null;
  if (which === 'compose') {
    e = document.querySelector('#main footer [contenteditable="true"]') ||
        document.querySelector('#main [contenteditable="true"][role="textbox"]');
  } else {
    e = document.querySelector('#side [contenteditable="true"]') ||
        document.querySelector('[aria-label*="Search" i][contenteditable="true"]') ||
        document.querySelector('#side input[type="text"]');
  }
  if (!e) return '';
  e.scrollIntoView({block: 'center'});
  const r = e.getBoundingClientRect();
  return JSON.stringify({x: r.left + r.width / 2, y: r.top + r.height / 2});
})(%W%)
"""


class WaError(RuntimeError):
    pass


def _key(s: str) -> str:
    return re.sub(r"[^\w+]+", " ", (s or "").lower(), flags=re.U).strip()


# ------------------------------------------------------------------ the tab

def _page() -> dict:
    from .. import bgchrome

    port = bgchrome.start()
    pages = bgchrome._http("GET", f"http://127.0.0.1:{port}/json/list") or []
    mine = next((p for p in pages if p.get("id") == _state["target"]), None) or \
        next((p for p in pages if p.get("type") == "page" and "web.whatsapp.com" in (p.get("url") or "")), None)
    if mine is None:
        mine = bgchrome._http("PUT", f"http://127.0.0.1:{port}/json/new?{WA_URL}")
    _state["target"] = mine.get("id", "")
    if not mine.get("webSocketDebuggerUrl"):
        raise WaError("Zuvo's Chrome window didn't give me the WhatsApp tab. Try again.")
    return mine


def _session():
    from .. import bgchrome

    return bgchrome._Session(_page()["webSocketDebuggerUrl"])


def _eval(s, js: str):
    from .. import bgchrome

    return bgchrome._eval(s, js)


def _ready(s, limit: float = 25.0) -> None:
    end = time.monotonic() + limit
    st = "loading"
    while time.monotonic() < end:
        try:
            st = _eval(s, _STATUS_JS)
        except Exception:
            st = "loading"
        if st == "ready":
            return
        if st == "login":
            break
        time.sleep(0.5)
    if st == "login":
        raise WaError("WhatsApp isn't signed in to Zuvo's Chrome window yet. Run web_show, then on your phone open "
                      "WhatsApp > Linked devices > Link a device and scan the code. It stays signed in after that.")
    raise WaError("WhatsApp Web didn't finish loading in Zuvo's Chrome window. Check the internet and try again.")


def _list(s) -> list[dict]:
    return json.loads(_eval(s, _LIST_JS) or "[]")


def _msgs(s, n: int = 15) -> list[dict]:
    return json.loads(_eval(s, _MSGS_JS.replace("%N%", str(int(max(1, min(n, 60)))))) or "[]")


def _header(s) -> str:
    return _eval(s, _HEADER_JS) or ""


def _open_chat(s, chat: str) -> str:
    """Open the chat named <chat> (exact name, else the one chat whose name starts with it). Returns its header."""
    from .. import bgchrome

    want = _key(chat)
    if not want:
        raise WaError("Say which chat.")
    if _key(_header(s)) == want:
        return _header(s)

    def pick(rows):
        exact = [r for r in rows if _key(r["name"]) == want]
        if exact:
            return exact[0]
        starts = [r for r in rows if _key(r["name"]).startswith(want)]
        return starts[0] if len(starts) == 1 else None

    hit = pick(_list(s))
    if hit is None:  # not on screen: search for it
        box = _eval(s, _BOX_JS.replace("%W%", '"search"'))
        if not box:
            raise WaError("I couldn't find WhatsApp's search box.")
        b = json.loads(box)
        bgchrome._mouse(s, b["x"], b["y"])
        s.call("Input.insertText", {"text": chat})
        time.sleep(1.2)
        hit = pick(_list(s))
    if hit is None:
        raise WaError(f"No WhatsApp chat named '{chat}'. Use the name exactly as WhatsApp shows it.")
    bgchrome._mouse(s, hit["x"], hit["y"])
    end = time.monotonic() + 6
    while time.monotonic() < end:
        h = _header(s)
        if _key(h) == _key(hit["name"]):
            return h
        time.sleep(0.3)
    raise WaError(f"I clicked '{hit['name']}' but a different chat ('{_header(s)}') is open, so I stopped.")


# ------------------------------------------------------------------ what the sales book knows

def customer_context(name: str) -> str:
    try:
        from ..office import business
        from ..sales import book
    except Exception:
        return ""
    k = _key(name)
    if not k or re.fullmatch(r"[+\d ]+", k):
        return ""
    words = [w for w in k.split() if len(w) > 2]
    if not words:
        return ""
    try:
        mine = [d for d in book.docs() if all(w in _key(d["customer"]) for w in words[:2])]
        deals = [d for d in book.deals(open_only=True) if all(w in _key(d["customer"]) for w in words[:2])]
    except Exception:
        return ""
    if not mine and not deals:
        return ""
    money = business.money
    out = []
    owed = [d for d in mine if d["kind"] == "Invoice" and d["status"] in ("open", "part")]
    if owed:
        out.append("owes " + ", ".join(f"{d['number']} {money(float(d['total']) - float(d['paid']))} due {d['due']}"
                                      for d in owed[:4]))
    recent = [d for d in mine if d["kind"] != "Quotation"][-3:]
    if recent:
        out.append("recent: " + ", ".join(f"{d['kind'].lower()} {d['number']} {d['date']} {money(float(d['total']))} ({d['status']})"
                                          for d in recent))
    quotes = [d for d in mine if d["kind"] == "Quotation"][-2:]
    if quotes:
        out.append("quotes: " + ", ".join(f"{d['number']} {d['date']} {money(float(d['total']))}" for d in quotes))
    for d in deals[:2]:
        out.append(f"deal '{d['name']}' at {d['stage']}" + (f", next: {d['next_step']}" if d.get("next_step") else ""))
    return "; ".join(out)


# ------------------------------------------------------------------ what the tools call

def inbox(limit: int = 8, per_chat: int = 6) -> list[dict]:
    from .. import bgchrome

    with bgchrome._lock:
        s = _session()
        try:
            _ready(s)
            chats = [c for c in _list(s) if c["unread"] > 0][: max(1, min(limit, 20))]
            out = []
            for c in chats:
                entry = {"name": c["name"], "unread": c["unread"], "time": c["time"], "preview": c["preview"]}
                if per_chat:
                    try:
                        _open_chat(s, c["name"])
                        time.sleep(0.6)
                        entry["messages"] = _msgs(s, max(per_chat, c["unread"] + 2))
                    except WaError as e:
                        entry["error"] = str(e)
                entry["context"] = customer_context(c["name"])
                out.append(entry)
            return out
        finally:
            s.close()


def read(chat: str, n: int = 15) -> dict:
    from .. import bgchrome

    with bgchrome._lock:
        s = _session()
        try:
            _ready(s)
            head = _open_chat(s, chat)
            time.sleep(0.6)
            return {"name": head, "messages": _msgs(s, n), "context": customer_context(head)}
        finally:
            s.close()


_CANNED = re.compile(r"^\W*(hi|hello|salam|aoa|assalam[ou]? ?[ou]?alaikum|dear( customer| sir| madam)?)?\W*(thanks?( you)?|"
                     r"thank you for (your|the) (message|query|interest|order)|we (will|'ll) get back to you( soon| shortly)?|"
                     r"noted|ok(ay)?|received|sure|please wait|we have received your (message|query))\W*$", re.I)
_STOPWORDS = set("the a an and or to of in on for is are was it i you we our your my me this that with be at by from "
                 "please plz pls kindly hi hello sir madam bhai jee ji han haan nahi hai ka ki ke ko se".split())


def generic(text: str, their: list[str], chat: str) -> str:
    """Why a reply is a canned line rather than an answer to this customer ('' = fine)."""
    t = (text or "").strip()
    if not t:
        return "The reply is empty."
    if _CANNED.match(t):
        return ("That's a canned line. Answer what they actually asked (price, stock, delivery, payment...) using their "
                "messages and their history.")
    if len(t) < 60 or not their:
        return ""
    words = lambda s: {w for w in re.findall(r"[a-z0-9؀-ۿ]{3,}", (s or "").lower()) if w not in _STOPWORDS}  # noqa: E731
    mine, asked = words(t), words(" ".join(their[-6:]) + " " + chat)
    if not (mine & asked) and not re.search(r"\d", t):
        return ("This reply doesn't mention anything this customer wrote (no item, amount, date or name of theirs). "
                "Make it about their message.")
    return ""


def _sent_log() -> list:
    try:
        v = json.loads((data_dir() / "wa_sent.json").read_text(encoding="utf-8"))
        return v if isinstance(v, list) else []
    except (OSError, ValueError):
        return []


def _remember(chat: str, text: str) -> None:
    log = _sent_log() + [{"chat": chat, "text": text.strip(), "at": time.time()}]
    p = data_dir() / "wa_sent.json"
    p.write_text(json.dumps(log[-500:], ensure_ascii=False), encoding="utf-8")


def duplicate(chat: str, text: str) -> str:
    t = re.sub(r"\s+", " ", (text or "").strip().lower())
    for e in _sent_log():
        same = re.sub(r"\s+", " ", e["text"].lower()) == t
        if same and _key(e["chat"]) == _key(chat):
            return f"I already sent exactly this to {chat}. Sending it again would duplicate it."
        if same and len(t) > 60 and _key(e["chat"]) != _key(chat):
            return (f"This exact text already went to {e['chat']}. Each customer gets a reply written for them; "
                    "rewrite it for this chat.")
    return ""


def _type(s, text: str) -> None:
    from .. import bgchrome

    box = _eval(s, _BOX_JS.replace("%W%", '"compose"'))
    if not box:
        raise WaError("I couldn't find the message box in this chat (is it a group where only admins can post?).")
    b = json.loads(box)
    bgchrome._mouse(s, b["x"], b["y"])
    lines = text.replace("\r\n", "\n").split("\n")
    shift = {"key": "Enter", "code": "Enter", "windowsVirtualKeyCode": 13, "modifiers": 8}
    for i, ln in enumerate(lines):
        if i:
            s.call("Input.dispatchKeyEvent", {"type": "keyDown", **shift})
            s.call("Input.dispatchKeyEvent", {"type": "keyUp", **shift})
        if ln:
            s.call("Input.insertText", {"text": ln})


def send(chat: str, text: str) -> str:
    from .. import bgchrome

    text = (text or "").strip()
    why = duplicate(chat, text)
    if why:
        raise WaError(why)
    with bgchrome._lock:
        s = _session()
        try:
            _ready(s)
            head = _open_chat(s, chat)
            if _key(head) != _key(chat) and not _key(head).startswith(_key(chat)):
                raise WaError(f"The open chat is '{head}', not '{chat}', so I didn't type anything.")
            time.sleep(0.5)
            their = [m["text"] for m in _msgs(s, 12) if not m["me"]]
            why = generic(text, their, head)
            if why:
                raise WaError(why)
            before = len([m for m in _msgs(s, 60) if m["me"]])
            _type(s, text)
            if _key(_header(s)) != _key(head):  # the chat changed under us: don't press Enter
                raise WaError("The open chat changed while I was typing, so I didn't send. The text is in the box.")
            bgchrome._enter(s)
            ok = False
            end = time.monotonic() + 6
            first = re.sub(r"\s+", " ", text)[:40].lower()
            while time.monotonic() < end:
                time.sleep(0.5)
                mine = [m for m in _msgs(s, 60) if m["me"]]
                if len(mine) > before or (mine and re.sub(r"\s+", " ", mine[-1]["text"]).lower().startswith(first)):
                    ok = True
                    break
            _remember(head, text)
        finally:
            s.close()
    if not ok:
        return (f"Pressed Enter in {head}'s chat, but I couldn't see the message appear yet (slow internet?). "
                "Check that chat before sending again.")
    return f"Sent to {head} on WhatsApp."
