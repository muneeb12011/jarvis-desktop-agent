"""
The phone app's Home screen and reaching the PC from anywhere (PHONE-AWAY.md).

Home: one call ("office", op "overview") gives the phone everything newer than the first phone app: is the PC on
and since when, today in the diary, money this month (sales, owed, overdue, follow-ups), WhatsApp replies the
autopilot drafted, the autopilot itself, tasks left unfinished, the last bank reconciliation and payroll. Sending a
draft or continuing a task goes through chat, so the agent does it with the usual approval on the phone.

From anywhere: the phone talks to the PC over Tailscale (a private network between your own devices; nothing is
opened to the internet). away_check() says what's missing for that to work after a restart too, away_fix() fixes
what can be fixed from the PC in one tap: HTTPS on the tailnet, Tailscale running before sign-in (unattended), and
Zuvo starting with Windows.

PC on/off: when Zuvo starts it tells your phones "Your PC is on" (and how long it was off), when the PC wakes from
sleep "Your PC woke up", and on a normal close "Zuvo is closing". A heartbeat file says when the PC was last seen.
"""

from __future__ import annotations

import contextlib
import datetime as dt
import json
import logging
import os
import socket
import sys
import threading
import time
from pathlib import Path

from . import config

logger = logging.getLogger(__name__)
STARTED = time.time()
BEAT_SECONDS = 60
_started = False


# ------------------------------------------------------------------ the PC itself

def _presence_path() -> Path:
    return Path(config.DATA_DIR) / "pc_presence.json"


def _presence() -> dict:
    try:
        v = json.loads(_presence_path().read_text(encoding="utf-8"))
        return v if isinstance(v, dict) else {}
    except (OSError, ValueError):
        return {}


def _save_presence(**kw) -> None:
    d = _presence()
    d.update(kw)
    with contextlib.suppress(OSError):
        _presence_path().write_text(json.dumps(d), encoding="utf-8")


def _when(ts: float) -> str:
    if not ts:
        return ""
    t = dt.datetime.fromtimestamp(ts)
    day = t.date()
    today = dt.date.today()
    hm = t.strftime("%I:%M %p").lstrip("0")
    if day == today:
        return hm
    if day == today - dt.timedelta(days=1):
        return f"{hm} yesterday"
    return t.strftime("%a %d %b, ") + hm


def _span(sec: float) -> str:
    m = int(sec // 60)
    if m < 60:
        return f"{m} min"
    h, m = divmod(m, 60)
    if h < 48:
        return f"{h} h {m} min" if m else f"{h} h"
    return f"{h // 24} days"


def pc_status() -> dict:
    out = {"name": socket.gethostname(), "zuvo_since": STARTED, "zuvo_since_text": _when(STARTED), "boot": 0,
           "battery": None, "plugged": None, "now": time.time()}
    with contextlib.suppress(Exception):
        import psutil

        out["boot"] = psutil.boot_time()
        b = psutil.sensors_battery()
        if b is not None:
            out["battery"], out["plugged"] = round(b.percent), bool(b.power_plugged)
    p = _presence()
    if p.get("off_from") and p.get("off_to"):
        out["was_off"] = f"{_when(p['off_from'])} to {_when(p['off_to'])}"
    return out


# ------------------------------------------------------------------ reaching the PC from another city

def away_check() -> dict:
    """What has to be true for the phone to reach this PC from anywhere, even after a restart."""
    items = []
    try:
        from . import mobile

        ts = mobile.tailscale_info(refresh=True)
        exe = mobile._tailscale_exe()
    except Exception:
        ts, exe = {}, None
    items.append({"key": "tailscale", "ok": bool(ts.get("installed")), "label": "Tailscale installed on this PC",
                  "fix": "Install it free from tailscale.com/download and sign in (Google is fine). Then put the "
                         "Tailscale app on your phone and sign in with the same account."})
    items.append({"key": "signed_in", "ok": bool(ts.get("running")), "label": "Tailscale signed in and connected",
                  "fix": "Open Tailscale from the tray icon and sign in."})
    public = False
    if exe:
        with contextlib.suppress(Exception):
            code, out = mobile._run([exe, "serve", "status", "--json"])
            if code == 0 and out.strip():
                st = json.loads(out)
                public = any(bool(v) for v in (st.get("AllowFunnel") or {}).values())
    items.append({"key": "private", "ok": not public, "label": "Only your own devices can reach it (Tailscale Funnel off)",
                  "fix": "Funnel puts an address on the public internet. Turn it off on the PC: tailscale funnel reset"})
    items.append({"key": "https", "ok": bool(ts.get("serving")), "label": "Phone app served on your private address",
                  "fix": "Tap Fix (needs MagicDNS and HTTPS Certificates on in the Tailscale admin, DNS page).",
                  "auto": True})
    unattended = None
    if exe and sys.platform == "win32":
        try:
            code, out = mobile._run([exe, "debug", "prefs"])
            if code == 0:
                prefs = json.loads(out)
                unattended = bool(prefs.get("ForceDaemon"))
        except Exception:
            unattended = None
    items.append({"key": "unattended", "ok": unattended is not False,
                  "label": "Tailscale connects before anyone signs in to Windows",
                  "fix": "Tap Fix (runs Tailscale in unattended mode), so a restarted PC is reachable.", "auto": True})
    try:
        from . import settings

        starts = settings.startup_enabled() if sys.platform == "win32" else True
    except Exception:
        starts = None
    items.append({"key": "startup", "ok": starts is not False, "label": "Zuvo starts with Windows",
                  "fix": "Tap Fix, or Zuvo > Settings > Start with Windows.", "auto": True})
    try:
        from . import mobile

        on = mobile.mobile_enabled() and mobile.GATEWAY.running
    except Exception:
        on = False
    items.append({"key": "phone_link", "ok": bool(on), "label": "Phone link switched on",
                  "fix": "Zuvo > Settings > Phone > switch on.", "auto": False})
    address = f"https://{ts['dns']}" if ts.get("dns") and ts.get("serving") else ""
    ready = all(i["ok"] for i in items)
    return {"ready": ready, "address": address, "items": items,
            "note": "Zuvo keeps the PC awake while the phone link is on. A PC that is shut down or has lost power "
                    "can't be reached by anything; set 'Restore on AC power loss' in the BIOS if power cuts are common."}


def away_fix() -> dict:
    done, failed = [], []
    try:
        from . import mobile

        exe = mobile._tailscale_exe()
    except Exception:
        mobile, exe = None, None
    if not exe:
        return {"done": [], "failed": ["Tailscale isn't installed on this PC yet: install it from tailscale.com/download "
                                       "and sign in, then tap Fix again."], "check": away_check()}
    ok, msg = mobile.enable_tailscale_https()
    (done if ok else failed).append(msg)
    if sys.platform == "win32":
        code, out = mobile._run([exe, "set", "--unattended=true"], timeout=20)
        if code == 0:
            done.append("Tailscale now connects at start-up, before anyone signs in.")
        else:
            failed.append("Unattended mode: " + (out.strip().splitlines()[-1] if out.strip() else "no answer")[:160])
        try:
            from . import settings

            if not settings.startup_enabled():
                settings.set_startup(True)
                done.append("Zuvo now starts with Windows.")
        except Exception as e:
            failed.append(f"Start with Windows: {e}"[:160])
    return {"done": done, "failed": failed, "check": away_check()}


# ------------------------------------------------------------------ PC on / woke up / closing, to the phones

def _push(title: str, body: str, kind: str = "pc") -> int:
    try:
        from . import mobile

        if not mobile.STORE.data.get("pc_alerts", True):
            return 0
        return mobile.notify_all({"title": title, "body": body, "kind": kind, "tag": "pc-status"}, ttl=6 * 3600)
    except Exception:
        logger.debug("pc status push failed", exc_info=True)
        return 0


def _loop() -> None:
    time.sleep(20)  # the phone link and push keys load first
    p = _presence()
    last = float(p.get("beat") or 0)
    now = time.time()
    if last and now - last > 180:
        _save_presence(off_from=last, off_to=now)
        _push("Your PC is on", f"Zuvo is running again. The PC was off or asleep for {_span(now - last)} "
                               f"(since {_when(last)}).")
    elif not last:
        _push("Your PC is on", "Zuvo is running. You'll get a note here whenever it comes back on.")
    prev = time.time()
    while True:
        now = time.time()
        if now - prev > 3 * BEAT_SECONDS + 60:  # this thread didn't run: the PC was asleep
            _save_presence(off_from=prev, off_to=now)
            _push("Your PC woke up", f"It was asleep for {_span(now - prev)} (since {_when(prev)}).")
        _save_presence(beat=now)
        prev = now
        time.sleep(BEAT_SECONDS)


def start() -> bool:
    global _started
    if _started or "pytest" in sys.modules or os.environ.get("JARVIS_PC_ALERTS") == "off":
        return False
    _started = True
    threading.Thread(target=_loop, name="pc-presence", daemon=True).start()
    return True


def stopping() -> None:
    """A normal close of Zuvo (also what Windows does at shut down, when it gives programs the time)."""
    if not _started:
        return
    _save_presence(beat=time.time(), clean_stop=time.time())
    _push("Zuvo is closing", "Your PC is shutting down or Zuvo was closed. You'll get a note when it's back.")


# ------------------------------------------------------------------ Home screen data

def _money() -> dict:
    try:
        from .office import business
        from .sales import book
    except Exception:
        return {}
    fmt = getattr(business, "money", None)

    def m(v) -> str:
        try:
            return fmt(v) if fmt else str(v)
        except Exception:
            return str(v)

    s = book.summary("month")
    od = book.overdue()
    fu = book.due_followups()
    return {"sales": s["sales"], "total": m(s["total"]), "paid": m(s["paid"]), "owed": m(s["owed_all"]),
            "overdue": [{"number": d.get("number"), "customer": d.get("customer"),
                         "owed": m(d.get("owed", 0)),
                         "days": d.get("days_late", "")} for d in od[:5]],
            "overdue_count": len(od),
            "followups": [{"customer": d.get("customer"), "name": d.get("name"), "next": d.get("next_step", ""),
                           "late": d.get("days_late", 0)} for d in fu[:5]],
            "top": [[c, m(v)] for c, v in s.get("top", [])[:3]]}


def _drafts() -> list[dict]:
    from .smallbiz import autopilot

    out = []
    for d in sorted(autopilot.drafts().values(), key=lambda x: (not x.get("urgent"), x.get("created", 0))):
        out.append({"id": d["id"], "chat": d.get("chat", ""), "their": str(d.get("their", ""))[:300],
                    "text": d.get("text", ""), "urgent": bool(d.get("urgent")), "problem": d.get("problem", ""),
                    "context": d.get("context", "")})
    return out[:20]


def _autopilot() -> dict:
    from .smallbiz import autopilot

    s = autopilot.settings()
    return {"on": bool(s.get("on")), "whatsapp": bool(s.get("whatsapp")), "auto_apply": bool(s.get("auto_apply")),
            "payroll": bool(s.get("payroll")), "folders": s.get("folders", []), "log": autopilot.recent_log(5)}


def _unfinished() -> list[dict]:
    from . import continuity

    return [{"id": t["id"], "goal": t["goal"][:160], "status": t["status"], "when": _when(t["started"]),
             "done": sum(1 for s in t["steps"] if s["ok"]), "note": t["notes"][-1]["text"][:120] if t["notes"] else ""}
            for t in continuity.unfinished()[:5]]


def _office_runs() -> dict:
    base = Path(config.DATA_DIR) / "smallbiz"
    out = {}
    for sub in ("recon", "payroll"):
        d = base / sub
        files = sorted(d.glob("*.json"), key=lambda p: p.stat().st_mtime, reverse=True)[:1] if d.is_dir() else []
        for p in files:
            with contextlib.suppress(OSError, ValueError):
                r = json.loads(p.read_text(encoding="utf-8"))
                if sub == "recon":
                    out["bank"] = {"id": r.get("id"), "when": _when(r.get("created", 0)),
                                   "file": Path(str(r.get("origin", ""))).name, "in": r.get("money_in"),
                                   "out": r.get("money_out"), "matched": sum(1 for t in r.get("txns", []) if t.get("match")),
                                   "problems": len(r.get("problems") or [])}
                else:
                    out["payroll"] = {"id": r.get("id"), "month": r.get("month"), "when": _when(r.get("created", 0)),
                                      "people": r.get("people"), "net": r.get("total_net"), "closed": r.get("closed")}
    return out


def _today() -> dict:
    from . import diary

    t = diary.render(diary.gather(dt.date.today()))
    lines = t.splitlines()[1:]
    return {"text": "\n".join(lines[:14]), "empty": not lines or "Nothing recorded" in t}


def overview() -> dict:
    out: dict = {"pc": pc_status()}
    for key, fn in (("today", _today), ("money", _money), ("drafts", _drafts), ("autopilot", _autopilot),
                    ("unfinished", _unfinished), ("office", _office_runs)):
        try:
            out[key] = fn()
        except Exception:
            logger.debug("phone home: %s failed", key, exc_info=True)
            out[key] = None
    return out


# ------------------------------------------------------------------ the phone's requests

def phone(msg: dict, who: str = "Phone") -> dict:
    op = str(msg.get("op") or "overview")
    res: dict = {"type": "office", "op": op}
    try:
        if op == "overview":
            res.update(overview())
        elif op == "diary":
            from . import diary

            q = str(msg.get("search") or "").strip()[:120]
            res["text"] = diary.search(q) if q else diary.read(str(msg.get("when") or "yesterday")[:60])
            res["when"] = str(msg.get("when") or "")
        elif op == "autopilot":
            from .smallbiz import autopilot

            ch = msg.get("changes") if isinstance(msg.get("changes"), dict) else {}
            # From the phone: the autopilot itself and WhatsApp drafts. What records payments or payroll by itself
            # stays a PC setting (a lost phone must not be able to switch on money moving without you).
            allowed = {k: bool(v) for k, v in ch.items() if k in ("on", "whatsapp")}
            if allowed:
                autopilot.configure(allowed)
                autopilot.log(f"{who} changed: " + ", ".join(f"{k}={'on' if v else 'off'}" for k, v in allowed.items()))
            res["autopilot"] = _autopilot()
        elif op in ("draft_edit", "draft_discard"):
            from .smallbiz import autopilot

            did = str(msg.get("id") or "")[:12]
            all_d = autopilot.drafts()
            if did not in all_d:
                raise ValueError("That draft is gone (sent or discarded already).")
            if op == "draft_edit":
                text = str(msg.get("text") or "").strip()[:2000]
                if not text:
                    raise ValueError("The reply is empty.")
                all_d[did]["text"] = text
            else:
                all_d.pop(did)
            autopilot.save_drafts(all_d)
            res["drafts"] = _drafts()
        elif op == "task_drop":
            from . import continuity

            continuity.set_status(str(msg.get("id") or "")[:40], "dropped")
            res["unfinished"] = _unfinished()
        elif op == "away":
            res["away"] = away_check()
        elif op == "pc_alerts":
            from . import mobile

            mobile.STORE.data["pc_alerts"] = bool(msg.get("on"))
            mobile.STORE.save()
            res["pc_alerts"] = bool(msg.get("on"))
        else:
            raise ValueError("Unknown request.")
    except ValueError as e:
        res["error"] = str(e)
    except Exception as e:
        logger.exception("phone office request failed")
        res["error"] = f"Couldn't do that on the PC ({type(e).__name__})."
    return res
