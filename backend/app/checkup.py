"""Check everything in Settings at once: does each thing you set up actually work right now?

Settings > Check everything runs this. Each check is real, not a guess from whether a field is filled in:
- Brain: every model provider with a key is called once (the same test as the Test button).
- Connections: every connected service is called once (Gmail, Calendar, GitHub, Slack, ...).
- Voice: one short sentence is spoken by the online voice (not played), timed.
- Hearing: which speech-to-text engine will be used, and whether its key is there.
- About you: the profile you gave is filled in AND is inside the prompt the agent and Talk actually send
  (so "taking details of users should go to the brain" is checked, not assumed).
- Business details: name and address are there for invoices and letters.
- Chrome, phone (paired phones, reaching the PC from away), memory store.

Every check has its own time limit and can't break the others. No secrets are ever in the result: messages from
services go through the connectors' redaction, and keys are only reported as "there" or "missing".
"""

from __future__ import annotations

import asyncio
import concurrent.futures as cf
import logging
import time
from typing import Any, Callable

from . import config

logger = logging.getLogger(__name__)

LIMIT = 25.0  # seconds for any single check

Item = dict[str, Any]


def _item(area: str, name: str, ok: bool | None, detail: str, fix: str = "") -> Item:
    """ok: True works, False broken (needs you), None not set up (optional)."""
    return {"area": area, "name": name, "ok": ok, "detail": detail[:300], "fix": fix[:300]}


# ------------------------------------------------------------------ the checks (each returns a list of items)


def check_brain() -> list[Item]:
    from . import onboarding

    out: list[Item] = []
    jobs: list[tuple[dict, Callable[[], dict]]] = []
    off = set(getattr(config, "LLM_OFF", []) or [])
    local = None
    for spec in onboarding.PROVIDERS:
        pid = spec["id"]
        if pid in off:
            continue
        if pid == "ollama":
            local = spec  # always "set up" but often not running: only checked when it is the only brain
            continue
        if not getattr(config, spec.get("key_attr") or "", ""):
            continue
        jobs.append((spec, lambda pid=pid: onboarding.check_provider(pid)))
    if not jobs and local is not None:
        jobs.append((local, lambda: onboarding.check_provider("ollama")))
    if not jobs:
        return [_item("Brain", "Language model", False, "No model provider has a key, so Zuvo can't think.",
                      "Settings > Brain: add a free Groq or Gemini key.")]
    with cf.ThreadPoolExecutor(max_workers=min(6, len(jobs))) as pool:
        futs = {pool.submit(fn): spec for spec, fn in jobs}
        for fut, spec in futs.items():
            try:
                res = fut.result(timeout=LIMIT)
                ok = bool(res.get("ok"))
                out.append(_item("Brain", spec["label"], ok, str(res.get("message", "")),
                                 "" if ok else "Settings > Brain: check the key, or move another provider to the top."))
            except Exception as e:
                out.append(_item("Brain", spec["label"], False, f"No answer in time ({type(e).__name__}).",
                                 "Check the internet connection, or the provider may be down for now."))
    return out


def check_connections() -> list[Item]:
    from . import connectors

    out = []
    for cid, conn in list(connectors.CONNECTORS.items()):
        try:
            if not conn.connected():
                continue
        except Exception:
            continue
        res = connectors.health(cid)
        status = res.get("status", "")
        if status == "disabled":
            out.append(_item("Connections", conn.name, None, "Connected but switched off."))
            continue
        ok = bool(res.get("ok"))
        fix = ""
        if not ok:
            fix = ("Sign in again in Settings > Connections." if status == "needs_sign_in"
                   else "Settings > Connections: Test it, or paste a new key.")
        out.append(_item("Connections", conn.name, ok, str(res.get("message", "")), fix))
    if not out:
        out.append(_item("Connections", "Services", None, "Nothing connected yet (Gmail, Calendar, GitHub, Slack...).",
                         "Optional: Settings > Connections."))
    return out


def check_voice() -> list[Item]:
    from . import voice

    if not getattr(config, "TTS_ENABLED", True):
        return [_item("Voice", "Speaking", None, "Speech is switched off; replies are text only.")]
    started = time.monotonic()
    try:
        audio = asyncio.run(asyncio.wait_for(voice.synthesize("Hello."), timeout=LIMIT))
    except Exception as e:
        return [_item("Voice", "Online voice", False, f"Couldn't make speech ({type(e).__name__}). The computer's own "
                      "voice is used instead.", "Check the internet connection; pick another voice in Settings.")]
    ms = int((time.monotonic() - started) * 1000)
    if not audio:
        return [_item("Voice", "Online voice", False, "The voice service sent nothing back; the computer's own "
                      "voice is used instead.", "Pick another voice in Settings.")]
    return [_item("Voice", "Online voice", True, f"Working ({ms} ms for a short sentence), voice {config.TTS_VOICE}.")]


def check_hearing() -> list[Item]:
    if getattr(config, "GROQ_API_KEY", ""):
        return [_item("Hearing", "Speech to text", True, "Fast online hearing (Groq) is set up; the local model "
                      "takes over if it is busy.")]
    return [_item("Hearing", "Speech to text", True, "Local hearing on this PC (slower on older PCs).",
                  "Optional: a free Groq key in Settings > Brain makes listening much faster.")]


def check_profile() -> list[Item]:
    from . import prompts, talk, user_profile

    out = []
    p = user_profile.get()
    name = (getattr(config, "USER_NAME", "") or "").strip()
    filled = [k for k in ("role", "work", "about") if p.get(k)] + [k for k in ("stack", "focus") if p.get(k)]
    if not name and not filled:
        return [_item("About you", "Your details", False, "Zuvo knows nothing about you yet, so replies and drafts "
                      "are generic.", "Settings > About you, or just tell Zuvo: \"I'm a ... and I work on ...\".")]
    missing = user_profile.missing()
    out.append(_item("About you", "Your details", True if filled else None,
                     f"Saved: {', '.join(([ 'name'] if name else []) + filled) or 'name only'}."
                     + (f" Not filled in: {', '.join(missing)}." if missing else ""),
                     "" if not missing else "Settings > About you."))
    # Is it really in what the model is sent?
    block = user_profile.prompt_block()
    agent_prompt = prompts.system_prompt(False, "check")
    probe = p.get("role") or p.get("work") or (p.get("stack") or [""])[0] or name
    in_agent = bool(probe) and probe in agent_prompt and (not block or block.strip()[:40] in agent_prompt)
    talk_prompt = talk.system_prompt()
    in_talk = bool(probe) and probe in talk_prompt
    out.append(_item("About you", "Reaches the brain", in_agent and in_talk,
                     "Your details are in every request the agent sends and in Talk." if in_agent and in_talk else
                     "Your details are saved but missing from " + " and ".join(
                         [w for w, ok in (("the agent's prompt", in_agent), ("Talk's prompt", in_talk)) if not ok]) + ".",
                     "" if in_agent and in_talk else "Restart Zuvo; if it stays, tell me."))
    return out


def check_business() -> list[Item]:
    from .office import business

    prof = business.profile()
    have = [business.FIELDS[k].lower() for k in ("company", "address", "phone", "email", "tax_id", "bank") if prof.get(k)]
    if not prof.get("company"):
        return [_item("Business", "Company details", None, "No business name yet; invoices and letters will ask for it.",
                      "Optional: say \"my business is ... at ...\" or fill it in Settings.")]
    return [_item("Business", "Company details", True, "Saved: " + ", ".join(have) + ".")]


def check_chrome() -> list[Item]:
    from . import chrome

    exe = chrome.chrome_exe()
    if not exe:
        return [_item("Computer", "Google Chrome", False, "Chrome isn't installed; web tasks need it.",
                      "Install Chrome from google.com/chrome.")]
    return [_item("Computer", "Google Chrome", True, "Found.")]


def check_phone() -> list[Item]:
    from . import mobile, phone_extra

    out = []
    n = len(mobile.STORE.devices)
    out.append(_item("Phone", "Paired phones", True if n else None,
                     f"{n} phone{'s' if n != 1 else ''} paired." if n else "No phone paired yet.",
                     "" if n else "Optional: Settings > Phone, scan the code."))
    if n:
        try:
            away = phone_extra.away_check()
            bad = [i for i in away.get("items", []) if i.get("ok") is False]
            out.append(_item("Phone", "Reach the PC from anywhere", not bad,
                             "Ready." if not bad else "Not ready: " + "; ".join(i["label"] for i in bad[:3]) + ".",
                             bad[0].get("fix", "") if bad else ""))
        except Exception as e:
            out.append(_item("Phone", "Reach the PC from anywhere", None, f"Couldn't check ({type(e).__name__})."))
    return out


def check_memory() -> list[Item]:
    from . import memory

    try:
        memory.kv_set("checkup_probe", str(int(time.time())))
        ok = bool(memory.kv_get("checkup_probe", ""))
    except Exception as e:
        return [_item("Memory", "Memory store", False, f"Can't write to the memory store ({type(e).__name__}).",
                      "Check that the disk isn't full, then restart Zuvo.")]
    return [_item("Memory", "Memory store", ok, "Saving and reading back works." if ok else "Read back failed.")]


CHECKS: list[Callable[[], list[Item]]] = [check_brain, check_connections, check_voice, check_hearing, check_profile,
                                          check_business, check_chrome, check_phone, check_memory]


def run(checks: list[Callable[[], list[Item]]] | None = None) -> dict:
    """Run every check in parallel, each with its own time limit. Never raises."""
    checks = checks or CHECKS
    items: list[Item] = []
    started = time.monotonic()
    pool = cf.ThreadPoolExecutor(max_workers=len(checks))
    futs = [(fn, pool.submit(fn)) for fn in checks]
    for fn, fut in futs:
        area = fn.__name__.replace("check_", "").replace("_", " ").title()
        try:
            items.extend(fut.result(timeout=LIMIT + 5))
        except cf.TimeoutError:
            items.append(_item(area, area, False, "This check took too long and was skipped."))
        except Exception as e:
            logger.warning("checkup: %s failed", fn.__name__, exc_info=True)
            items.append(_item(area, area, False, f"The check itself failed ({type(e).__name__})."))
    pool.shutdown(wait=False, cancel_futures=True)
    good = sum(1 for i in items if i["ok"] is True)
    bad = sum(1 for i in items if i["ok"] is False)
    off = sum(1 for i in items if i["ok"] is None)
    summary = f"{good} working" + (f", {bad} need{'s' if bad == 1 else ''} you" if bad else "") + \
              (f", {off} not set up (optional)" if off else "")
    return {"ran": time.time(), "ms": int((time.monotonic() - started) * 1000), "items": items, "summary": summary,
            "ok": bad == 0}
