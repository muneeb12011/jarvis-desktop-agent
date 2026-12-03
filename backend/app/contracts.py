"""
Action contracts (Phase 3 of the Zuvo brief, CONTRACTS.md): every changing action states what must be true before
it runs and what must be true after, and "after" is checked with evidence collected in code, never by the model.

    pre(ctx)            -> refusal text or None. A failed precondition means the action does not run.
    before(ctx)         -> a snapshot (window title, the focused box's text, file facts).
    post(ctx, snap, r)  -> Evidence: status met | failed | unknown, where it came from (uia / fs / browser / tool),
                           and what was seen. Collected with a timeout and a few polls (`_poll`); the ACTION itself
                           is never repeated by a contract (repeating a send or a move is how duplicates happen).

Statuses:  met      the evidence shows the effect happened
           failed   the evidence shows it did not (or did something else)
           unknown  nothing could be read (an app that hides its text, not Windows): never counted as done

Contracts: click, type, send message, save (Ctrl+S), write file, move / rename / copy, submit form, open URL.
UI Automation is the first evidence source; files are checked on disk; the browser's address bar for URLs.

Send message: an idempotency key per (app, normalized text). A key already sent in the last SEND_KEY_TTL_S
refuses typing or sending that text again into that app, unless your own words ask to send it again.

The agent (agent.py) turns a failed postcondition into a failed tool result (so the model replans, at most
MAX_REPLANS times for the same action, then the task stops), and `unresolved()` keeps a failed or unproven
action from ever being reported as done.

Flag: JARVIS_CONTRACTS=on (default) | off (no checks; results pass through unchanged).
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import threading
import time
import urllib.parse
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from . import config

logger = logging.getLogger("jarvis.contracts")

MAX_REPLANS = 2  # failed postconditions allowed for the same action before the task stops
SEND_KEY_TTL_S = 30 * 60
MET, FAILED, UNKNOWN = "met", "failed", "unknown"
_AGAIN = re.compile(r"\b(again|resend|re-send|once more|one more time|dobara|phir se|phir)\b|دوبارہ|پھر سے", re.I)


def on() -> bool:
    return (config._get("JARVIS_CONTRACTS", "on") or "on").strip().lower() not in ("off", "0", "false", "no")


# ------------------------------------------------------------------ evidence sources (tests replace these)


def _uia_value() -> str | None:
    from . import uia

    return uia.focused_value()


def _title() -> str:
    try:
        from . import capabilities

        return capabilities.FOREGROUND() or ""
    except Exception:
        return ""


def _page_host() -> str:
    from . import capabilities

    return capabilities.PAGE_HOST()


FOCUSED_VALUE: Callable[[], str | None] = _uia_value
WINDOW: Callable[[], str] = _title
PAGE_HOST: Callable[[], str] = _page_host
SLEEP: Callable[[float], None] = time.sleep


@dataclass
class Evidence:
    status: str
    source: str  # uia | fs | browser | tool | none
    detail: str

    def tag(self, name: str) -> str:
        word = {MET: "met", FAILED: "FAILED", UNKNOWN: "not proven"}[self.status]
        return f" [contract {name}: {word} ({self.source}: {self.detail[:160]})]"


@dataclass
class Context:
    """What a contract may look at. Filled by the agent before the action runs."""

    tool: str
    args: dict
    goal: str = ""
    window: str = ""
    element_name: str = ""
    pending_text: str = ""  # text typed into this window and not sent yet (outbox)


@dataclass
class Record:
    """One checked action, kept per request (agent._contracts)."""

    contract: str
    key: str
    status: str
    source: str
    detail: str
    at: float = field(default_factory=time.time)


def _poll(fn: Callable[[], Evidence], timeout: float, every: float = 0.3) -> Evidence:
    """Collect evidence until it is met or failed, or the timeout runs out (then the last answer)."""
    tries = max(0, int(timeout / every)) if every > 0 else 0
    ev = fn()
    while ev.status != MET and ev.source != "none" and tries > 0:  # nothing readable: don't wait for it
        tries -= 1
        SLEEP(every)
        ev = fn()
    return ev


def _norm(text: str) -> str:
    return " ".join(str(text or "").split()).lower()


# ------------------------------------------------------------------ the idempotency key for sends

_send_lock = threading.Lock()


def _keys_path() -> Path:
    return config.DATA_DIR / "sent_keys.json"


def send_key(window: str, text: str) -> str:
    from .outbox import _key

    return hashlib.sha256(f"{_key(window)}\n{_norm(text)}".encode()).hexdigest()[:32]


def _load_keys(now: float) -> dict:
    try:
        data = json.loads(_keys_path().read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            return {}
    except (OSError, ValueError):
        return {}
    return {k: v for k, v in data.items() if isinstance(v, dict) and now - float(v.get("at", 0)) < SEND_KEY_TTL_S}


def sent_before(window: str, text: str, now: float | None = None) -> dict | None:
    if not _norm(text):
        return None
    now = time.time() if now is None else now
    with _send_lock:
        return _load_keys(now).get(send_key(window, text))


def remember_send(window: str, text: str, status: str, now: float | None = None) -> None:
    if not _norm(text):
        return
    now = time.time() if now is None else now
    with _send_lock:
        keys = _load_keys(now)
        keys[send_key(window, text)] = {"at": now, "status": status, "chars": len(text)}
        keys = dict(sorted(keys.items(), key=lambda kv: kv[1]["at"])[-500:])
        tmp = _keys_path().with_suffix(".tmp")
        try:
            tmp.write_text(json.dumps(keys), encoding="utf-8")
            os.replace(tmp, _keys_path())
        except OSError:
            logger.warning("could not save the sent-message keys", exc_info=True)


# ------------------------------------------------------------------ the contracts


@dataclass
class Contract:
    name: str
    timeout_s: float
    pre: Callable[[Context], str | None]
    before: Callable[[Context], dict]
    post: Callable[[Context, dict, Any], Evidence]
    key: Callable[[Context], str]


def _none(ctx: Context) -> None:
    return None


def _snap_screen(ctx: Context) -> dict:
    return {"window": WINDOW(), "value": FOCUSED_VALUE()}


_ADDRESS_ONLY = re.compile(r"^\s*([\w.+'-]+@[\w-]+(\.[\w-]+)+\s*[,;]?\s*)+$")


def _is_send(ctx: Context) -> str | None:
    """The text this action would send to a person, or None (outbox decides what a send is)."""
    from . import outbox

    if not outbox.is_messaging(ctx.window):
        return None
    if ctx.tool == "type_text" and ctx.args.get("press_enter"):
        text = str(ctx.args.get("text", ""))
        if _ADDRESS_ONLY.match(text):
            return None  # an address typed into To/Cc (Enter picks the recipient): nothing is sent yet
        return text
    if ctx.tool == "press_keys":
        from .actuator import normalize_keys

        if tuple(normalize_keys(ctx.args.get("keys") or [])) in (("enter",), ("ctrl", "enter")):
            return ctx.pending_text or None
    if ctx.tool == "click_element" and ctx.element_name and outbox._SEND_BUTTON.search(ctx.element_name):
        return ctx.pending_text or ""
    return None


# --- send message


def _send_pre(ctx: Context) -> str | None:
    text = _is_send(ctx) if ctx.tool != "type_text" or ctx.args.get("press_enter") else str(ctx.args.get("text", ""))
    if not text or _ADDRESS_ONLY.match(text):
        return None
    prev = sent_before(ctx.window, text)
    if prev and not _AGAIN.search(ctx.goal or ""):
        when = time.strftime("%H:%M", time.localtime(prev["at"]))
        return (f"this exact message was already sent to this app at {when}, so sending or typing it again would "
                "duplicate it. Don't retry; if the user wants it sent again they will say so")
    return None


def _send_post(ctx: Context, snap: dict, result) -> Evidence:
    text = _is_send(ctx) or ""
    out = str(getattr(result, "text", "") or "")
    if "[send-check: cleared]" in out:
        ev = Evidence(MET, "uia", "the message box emptied after sending")
    elif "[send-check: still-in-box]" in out:
        ev = Evidence(FAILED, "uia", "the text is still in the box, so it was not sent")
    else:
        def look() -> Evidence:
            now = FOCUSED_VALUE()
            if now is None:
                return Evidence(UNKNOWN, "none", "this app doesn't expose the message box, so delivery can't be confirmed")
            if text and _norm(text) in _norm(now):
                return Evidence(FAILED, "uia", "the text is still in the box")
            before = snap.get("value")
            if before is not None and _norm(before) and not _norm(now):
                return Evidence(MET, "uia", "the message box emptied after sending")
            return Evidence(UNKNOWN, "uia", "the box didn't show whether it was sent")

        ev = _poll(look, 1.2)
    if ev.status != FAILED and getattr(result, "ok", False):
        remember_send(ctx.window, text or ctx.pending_text, ev.status)  # unknown counts too: never blindly resend
    return ev


# --- type


def _type_post(ctx: Context, snap: dict, result) -> Evidence:
    want = _norm(ctx.args.get("text", ""))

    def look() -> Evidence:
        now = FOCUSED_VALUE()
        if now is None:
            return Evidence(UNKNOWN, "none", "the field doesn't expose its text (or it's a password box)")
        if want and want in _norm(now):
            return Evidence(MET, "uia", f"the focused field holds the text ({len(now)} chars)")
        return Evidence(FAILED, "uia", f"the focused field holds {_norm(now)[:60]!r}, not the typed text")

    return _poll(look, 1.0)


# --- click


def _click_post(ctx: Context, snap: dict, result) -> Evidence:
    if not getattr(result, "ok", False):
        text = str(getattr(result, "text", ""))
        # "Not clicked: ..." is a refusal before anything happened (window gone, guard): nothing changed and the
        # model was told, so it counts like a precondition, not like a click that missed. Seen on the PC: a
        # finished drafting task ended with "(Not done, checked in code: click: Not clicked: ...)".
        return Evidence(FAILED, "pre" if text.startswith("Not clicked") else "tool", text[:160])

    def look() -> Evidence:
        now = {"window": WINDOW(), "value": FOCUSED_VALUE()}
        if now != snap:
            return Evidence(MET, "uia", "the window or the focused control changed after the click")
        return Evidence(UNKNOWN, "uia", "nothing visible changed yet; look at the screen before assuming it worked")

    return _poll(look, 0.3, 0.15)


# --- save (Ctrl+S)


def _dirty(title: str) -> bool:
    t = (title or "").split(" | ")[0].strip()
    return t.startswith("*") or t.endswith("*") or "●" in t or "(unsaved)" in t.lower()


def _save_post(ctx: Context, snap: dict, result) -> Evidence:
    def look() -> Evidence:
        now = WINDOW()
        if _dirty(snap.get("window", "")) and not _dirty(now):
            return Evidence(MET, "uia", "the window title no longer shows unsaved changes")
        if re.search(r"save as|speichern unter|enregistrer sous", now, re.I):
            return Evidence(UNKNOWN, "uia", "a Save As dialog is open; it isn't saved until a name is given")
        if _dirty(now):
            return Evidence(FAILED, "uia", "the title still shows unsaved changes")
        return Evidence(UNKNOWN, "uia", "the title doesn't show whether it saved")

    return _poll(look, 1.5)


# --- files (the source must exist and nothing may be overwritten unasked: filemgmt checks those itself, inside
# its path jail, before it touches anything; the contract checks the outcome on disk)


_WROTE = re.compile(r"^(?:Wrote|Appended to) (.+) \(\d+ chars\)\.")


def _write_post(ctx: Context, snap: dict, result) -> Evidence:
    m = _WROTE.match(str(getattr(result, "text", "")))
    if not m:
        return Evidence(FAILED if not getattr(result, "ok", False) else UNKNOWN, "tool", "no file path in the result")
    p = Path(m.group(1))
    try:
        data = p.read_text(encoding="utf-8")
    except OSError as e:
        return Evidence(FAILED, "fs", f"{p} can't be read back: {e.__class__.__name__}")
    content = str(ctx.args.get("content", ""))
    if ctx.args.get("append") and data.endswith(content):
        return Evidence(MET, "fs", f"{p} ends with the appended text")
    if not ctx.args.get("append") and data == content:
        return Evidence(MET, "fs", f"{p} holds exactly the written text ({len(data)} chars)")
    return Evidence(FAILED, "fs", f"{p} doesn't hold the text that was written")


def _moves_post(ctx: Context, snap: dict, result) -> Evidence:
    if not getattr(result, "ok", False):
        return Evidence(FAILED, "tool", str(getattr(result, "text", ""))[:160])
    undo = getattr(result, "undo", None) or {}
    moves = undo.get("moves") or []
    made = undo.get("copies") or undo.get("created") or []
    if ctx.tool == "copy_path":
        m = re.search(r'to "([^"]+)"', str(getattr(result, "text", "")))
        target = m.group(1) if m else (made[0] if made and isinstance(made[0], str) else "")
        if not target:
            return Evidence(UNKNOWN, "tool", "the copy's path isn't in the result")
        return Evidence(MET, "fs", f"{target} exists") if Path(target).exists() else Evidence(FAILED, "fs", f"{target} is missing")
    if not moves:
        return Evidence(UNKNOWN, "tool", "the result doesn't say where it went")
    for mv in moves:
        a, b = Path(str(mv.get("from", ""))), Path(str(mv.get("to", "")))
        if not b.exists():
            return Evidence(FAILED, "fs", f"{b} is missing")
        if a.exists() and str(a).lower() != str(b).lower():
            return Evidence(FAILED, "fs", f"{a} is still there")
    return Evidence(MET, "fs", f"{moves[-1].get('to')} exists and the old path is gone")


# --- submit form


def _form_post(ctx: Context, snap: dict, result) -> Evidence:
    text = str(getattr(result, "text", ""))
    if ctx.args.get("submit_id") is None:
        return Evidence(MET if getattr(result, "ok", False) else FAILED, "uia", "fields filled and read back (not submitted)")
    if "did NOT submit" in text or not getattr(result, "ok", False):
        return Evidence(FAILED, "tool", "the form was not submitted (a field didn't check out)")

    def look() -> Evidence:
        now = {"window": WINDOW(), "value": FOCUSED_VALUE()}
        if now["window"] != snap.get("window"):
            return Evidence(MET, "uia", "the page or window changed after Submit")
        return Evidence(UNKNOWN, "uia", "the page didn't change after Submit; look for a confirmation before saying it went")

    return _poll(look, 2.0)


# --- open URL


def _url_post(ctx: Context, snap: dict, result) -> Evidence:
    from .capabilities import domain_of

    if not getattr(result, "ok", False):
        return Evidence(FAILED, "tool", str(getattr(result, "text", ""))[:160])
    url = str(ctx.args.get("url", ""))
    want = domain_of(url)
    if not want or re.match(r"^(file:|[a-z]:[\\/])", url, re.I):
        # A local file (file:///C:/...) has no host: the address bar shows "C:/..." and comparing hosts gave
        # "the address bar shows c, not " on the PC. Look for the file's name in the window title instead.
        name = re.split(r"[\\/]", urllib.parse.unquote(url).rstrip("/\\"))[-1].lower()

        def look_file() -> Evidence:
            title = (WINDOW() or "").lower()
            if name and name in title:
                return Evidence(MET, "window", f"the window shows {name}")
            return Evidence(UNKNOWN, "window", "the file's name isn't in the window title yet")

        return _poll(look_file, 3.0, 0.5)

    def look() -> Evidence:
        host = PAGE_HOST()
        if not host:
            return Evidence(UNKNOWN, "browser", "the browser's address bar couldn't be read")
        if host == want or host.endswith("." + want) or want.endswith("." + host):
            return Evidence(MET, "browser", f"the address bar shows {host}")
        return Evidence(FAILED, "browser", f"the address bar shows {host}, not {want}")

    return _poll(look, 4.0, 0.5)


def _k_args(*names: str) -> Callable[[Context], str]:
    return lambda ctx: f"{ctx.tool}:" + "|".join(str(ctx.args.get(n, "")) for n in names)


CONTRACTS: dict[str, Contract] = {
    "send_message": Contract("send_message", 1.2, _send_pre, _snap_screen, _send_post,
                             lambda c: "send:" + send_key(c.window, _is_send(c) or c.pending_text)),
    "type": Contract("type", 1.0, _send_pre, _snap_screen, _type_post, lambda c: "type:" + _norm(c.args.get("text"))[:80]),
    "click": Contract("click", 0.3, _none, _snap_screen, _click_post, _k_args("id", "x", "y")),
    "save": Contract("save", 1.5, _none, _snap_screen, _save_post, lambda c: "save:" + c.window.split(" | ")[-1]),
    "write_file": Contract("write_file", 0, _none, lambda c: {}, _write_post, _k_args("path")),
    "move_file": Contract("move_file", 0, _none, lambda c: {}, _moves_post, _k_args("source", "path", "destination", "new_name")),
    "submit_form": Contract("submit_form", 2.0, _none, _snap_screen, _form_post, _k_args("submit_id")),
    "open_url": Contract("open_url", 4.0, _none, lambda c: {}, _url_post, _k_args("url")),
}


def for_call(ctx: Context) -> Contract | None:
    """The contract for this action, or None (reading, looking and other tools have none)."""
    if not on():
        return None
    t = ctx.tool
    if _is_send(ctx) is not None:
        return CONTRACTS["send_message"]
    if t == "type_text":
        return CONTRACTS["type"]
    if t in ("click", "click_element"):
        return CONTRACTS["click"]
    if t == "press_keys":
        from .actuator import normalize_keys

        return CONTRACTS["save"] if tuple(normalize_keys(ctx.args.get("keys") or [])) == ("ctrl", "s") else None
    if t == "write_file":
        return CONTRACTS["write_file"]
    if t in ("move_path", "rename_path", "copy_path"):
        return CONTRACTS["move_file"]
    if t == "fill_form":
        return CONTRACTS["submit_form"]
    if t == "open_url":
        return CONTRACTS["open_url"]
    return None


def run(ctx: Context, action: Callable[[], Any], make_failed: Callable[[str], Any]) -> tuple[Any, Record | None]:
    """Precondition, action, postcondition. Never raises because of a contract: a collector that crashes gives
    'unknown' (logged), never 'met'."""
    c = for_call(ctx)
    if c is None:
        return action(), None
    key = ""
    try:
        key = c.key(ctx)
        why = c.pre(ctx)
    except Exception:
        logger.exception("contract %s precondition crashed", c.name)
        why = None
    if why:
        rec = Record(c.name, key, FAILED, "pre", why)
        _log(ctx, rec)
        return make_failed(f"Not done (precondition of {c.name.replace('_', ' ')}): {why}."), rec
    try:
        snap = c.before(ctx)
    except Exception:
        snap = {}
    result = action()
    try:
        ev = c.post(ctx, snap, result)
    except Exception as e:
        logger.exception("contract %s evidence crashed", c.name)
        ev = Evidence(UNKNOWN, "none", f"evidence check failed ({e.__class__.__name__})")
    rec = Record(c.name, key, ev.status, ev.source, ev.detail)
    _log(ctx, rec)
    try:
        result.text = (result.text or "") + ev.tag(c.name)
        if ev.status == FAILED and result.ok:
            result.ok = False
            result.text += " The action ran but its effect isn't there: look at the screen and fix it (don't repeat it blindly)."
    except AttributeError:
        pass
    return result, rec


def _log(ctx: Context, rec: Record) -> None:
    try:
        from . import tracing

        cur = tracing.current()
        if cur is not None:
            cur.set(contract=rec.contract, contract_status=rec.status, evidence=rec.source)
        logger.info("contract %s", json.dumps({**asdict(rec), "tool": ctx.tool, "trace_id": tracing.current_trace_id()}, default=str))
    except Exception:
        pass


def unresolved(records: list[Record]) -> list[Record]:
    """Actions whose LAST check failed (a later 'met' for the same key clears it), plus sends never proven."""
    last: dict[str, Record] = {}
    for r in records:
        last[r.key] = r
    return [r for r in last.values() if r.status == FAILED and r.source != "pre"]


def unproven_sends(records: list[Record]) -> list[Record]:
    last: dict[str, Record] = {}
    for r in records:
        if r.contract == "send_message":
            last[r.key] = r
    return [r for r in last.values() if r.status == UNKNOWN]


def failures_for(records: list[Record], key: str) -> int:
    return sum(1 for r in records if r.key == key and r.status == FAILED)


_ADMITS = re.compile(
    r"not done|couldn'?t|could not|didn'?t|did not|stopped|failed|not sure|can'?t|cannot|unable|wasn'?t|isn'?t|"
    r"declined|no proof|not confirm|problem|sorry|nahi|نہیں", re.I)


_CLAIMS = re.compile(r"^\W*(done|all set|opened)\b|\b(ho gaya|ho gayi|kar diya|kar di|khol diya|khol di|"
                     r"i'?ve (opened|done|made|created|sent)|it'?s (open|done))\b", re.I)


def claims_done(text: str) -> bool:
    """The draft's first sentence says it worked ("Done, Sam. I've opened...", "Chrome mein khol di hai")."""
    head = (text or "")[:120]
    if os.environ.get("JARVIS_INTEL", "on") == "off":
        return False
    return bool(_CLAIMS.search(head)) and not admits_failure(head)


def admits_failure(text: str) -> bool:
    return bool(_ADMITS.search(text or ""))


def failed_steps(goal: str, history: list[dict]) -> list[str]:
    """Changing steps whose last attempt failed (verify.hard_facts), leaving out refused duplicates and other
    precondition refusals: those changed nothing and the model was told why."""
    from . import verify

    def refused(m: dict) -> bool:
        c = str(m.get("content", ""))
        return "Not done (precondition of" in c or "Not clicked:" in c[:400]

    keep = [m for m in history if not (m.get("role") == "tool" and refused(m))]
    return verify.hard_facts(goal, keep)


def summary(records: list[Record]) -> str:
    bad = unresolved(records)
    if not bad:
        return ""
    return "; ".join(f"{r.contract.replace('_', ' ')}: {r.detail}" for r in bad[:3])
