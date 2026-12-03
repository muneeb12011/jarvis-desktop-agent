"""
Experience: what went wrong before, why, and what to do instead (INTELLIGENCE-2.md).

The compiler (compiler.py) learns from tasks that WORKED. Lessons (learning.py) keep the user's own rules. This
file learns from steps that FAILED, so the same mistake isn't made again:

  1. Every failed step is classified: environment (not installed, no window, offline), tool_selection (the wrong
     tool for the job, refused by an active rule), execution (it ran but the effect isn't there), reasoning (the
     user corrected the result), declined (the user said no: never retried, never a pitfall).
  2. The same failure twice (same tool, class and message shape) becomes a PITFALL with a safer alternative. One
     failure is not a rule: things fail once for many reasons.
  3. Pitfalls for the tools on offer are shown to the model before it picks a tool.
  4. Each pitfall is MEASURED: how often it was shown and how often the same failure happened anyway in that run.
     After 4 showings, a pitfall that didn't reduce the failure (it recurred in half or more of those runs) is
     retired and marked "not helping", so the prompt only carries rules that earn their place.

It also counts per-tool outcomes and run-level numbers the intelligence benchmark reads (repeated mistakes,
false "done" claims, fast-path and skill reuse).

Privacy: stored only in DATA_DIR/experience.json on this PC. Messages are shortened and paths, numbers and
anything that looks like a secret are masked before saving. JARVIS_LEARNING=off stops all recording.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import threading
import time

from . import config

FILE = config.DATA_DIR / "experience.json"
_lock = threading.Lock()
MAX_PITFALLS = 80
SHOWN_MAX = 4
TRIAL_SHOWS = 4
WINDOW_S = 30 * 86400

_SECRET = re.compile(r"(sk-|AIza|gsk_|ghp_|xox[baprs]-)[\w-]{8,}|\b(password|token|api[ _-]?key)\b\S*", re.I)


def enabled() -> bool:
    """Off with JARVIS_LEARNING=off or the switch in Settings > Learning (standing_prefs "learning")."""
    if os.environ.get("JARVIS_LEARNING", "on").lower() == "off" or os.environ.get("JARVIS_INTEL", "on") == "off":
        return False
    from . import standing_prefs

    return standing_prefs.get("learning") != "off"


def _load() -> dict:
    try:
        data = json.loads(FILE.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            data.setdefault("pitfalls", {})
            data.setdefault("tools", {})
            data.setdefault("runs", {})
            return data
    except Exception:
        pass
    return {"pitfalls": {}, "tools": {}, "runs": {}}


def _save(data: dict) -> None:
    pits = data["pitfalls"]
    if len(pits) > MAX_PITFALLS:  # keep the most recent
        for key in sorted(pits, key=lambda k: pits[k].get("last", 0))[: len(pits) - MAX_PITFALLS]:
            pits.pop(key, None)
    FILE.write_text(json.dumps(data, indent=1, ensure_ascii=False), encoding="utf-8")


def mask(text: str) -> str:
    t = _SECRET.sub("***", text or "")
    t = re.sub(r"[A-Za-z]:\\[^\s'\"]+|/(?:Users|home)/[^\s'\"]+", "<path>", t)
    t = re.sub(r"https?://\S+", "<url>", t)
    t = re.sub(r"\d+", "#", t)
    return re.sub(r"\s+", " ", t).strip()[:160]


# ------------------------------------------------------------------ classifying a failure

_DECLINED = re.compile(r"declined|cancelled by the user|didn'?t allow|you said no|not approved", re.I)
_RULE = re.compile(r"^Not done: (you told me|you asked (me )?(for|to|not)|.*separate browser|.*chrome only|that "
                   r"command would open edge|that would open the default browser)", re.I)
_ENV = re.compile(r"not found|couldn'?t find|can'?t find|isn'?t installed|not installed|no window|doesn'?t exist|"
                  r"does not exist|no such|timed out|timeout|offline|connection|unreachable|not a folder|"
                  r"access is denied|permission denied|isn'?t available", re.I)
_EXEC = re.compile(r"contract \w+: (FAILED|not proven)|effect isn'?t there|still in the box|didn'?t change|"
                   r"not done, checked in code", re.I)

ALTERNATIVES = [
    (r"^(browser_|mcp_browser)", "tool_selection",
     "Don't use the separate automation browser: use open_url or chrome_tab in the user's own Chrome."),
    (r"^open_app$", "environment",
     "If the app isn't installed, say so once and offer its web version in the user's browser (word.new, "
     "excel.new) instead of trying other launchers."),
    (r"^open_url$", "execution",
     "Focus the user's Chrome window and look at it (screenshot) before opening the page again."),
    (r"^(click|click_element)$", "execution",
     "Take a fresh screenshot and click the control by its name with click_element instead of guessing points."),
    (r"^type_text$", "execution", "Click into the right box first, check it has focus, then type once."),
    (r"^run_powershell$", "tool_selection",
     "Don't launch apps or pages from PowerShell: use open_app, open_url or chrome_tab."),
    (r".*", "tool_selection", "That tool is ruled out by the user's instructions: pick the allowed route."),
    (r".*", "environment", "Check what is actually there (list_windows, list_dir) before trying again."),
    (r".*", "execution", "Don't repeat the same call: look at the result, then try a different method."),
    (r".*", "reasoning", "The user corrected this kind of request: follow their correction next time."),
]


# A passing glitch (a timeout, a dropped connection, a busy server): the same call may well work a moment later, so it
# gets more retries than an execution failure (adversarial_bench "transient" found Zuvo refusing the third try).
_TRANSIENT = re.compile(
    r"timed? ?out|timeout|connection (?:reset|aborted|refused|closed)|temporar(?:y|ily)|try again|\b(?:429|502|503|504)\b|"
    r"too many requests|rate.?limit|service unavailable|server (?:is )?busy|network (?:is )?unreachable|econnreset",
    re.I)
MAX_TRANSIENT = 4  # tries of one exact call that keeps hitting glitches


def classify(tool: str, text: str) -> str:
    t = text or ""
    if _DECLINED.search(t):
        return "declined"
    if _RULE.search(t) or "chrome.only" in t:
        return "tool_selection"
    if _TRANSIENT.search(t):
        return "transient"
    if _EXEC.search(t):
        return "execution"
    if _ENV.search(t):
        return "environment"
    return "execution"


def alternative(tool: str, klass: str) -> str:
    for pat, k, alt in ALTERNATIVES:
        if k == klass and re.match(pat, tool or ""):
            return alt
    return ""


def signature(tool: str, klass: str, text: str) -> str:
    shape = mask(text)[:70].lower()
    return f"{tool}|{klass}|{shape}"


# ------------------------------------------------------------------ recording

class RunLog:
    """One request's view: which pitfalls were shown and which failures happened (agent keeps one per run)."""

    def __init__(self) -> None:
        self.shown: set[str] = set()
        self.failed: list[str] = []
        self.declined: set[str] = set()
        self.failed_calls: dict[str, tuple[int, str, str]] = {}  # call key -> (times, class, message)


def _targets(args: dict) -> set[str]:
    out = set()
    for k in ("url", "name", "path", "title", "command", "app", "text"):
        v = (args or {}).get(k)
        if isinstance(v, str) and len(v.strip()) >= 3:
            out.add(_target_key(v))
    return out


def _target_key(v: str) -> str:
    v = v.strip().lower()
    m = re.search(r"https?://(?:www\.)?([^/\s\"']+)", v)
    if m:
        return m.group(1)
    m = re.search(r"\b([\w-]+\.(?:com|org|net|io|new|pk|co|ai|dev|app))\b", v)
    if m:
        return m.group(1)
    return re.sub(r"\s+", " ", v)[:80]


_SAME_APP = {"winword": "word", "ms word": "word", "microsoft word": "word", "excel.exe": "excel", "microsoft excel": "excel",
             "powerpnt": "powerpoint", "msedge": "edge", "microsoft edge": "edge"}


def _call_key(tool: str, args: dict) -> str:
    if tool == "open_app":
        n = str((args or {}).get("name", "")).lower().strip().removesuffix(".exe")
        args = {"name": _SAME_APP.get(n, n)}
    return tool + ":" + json.dumps(args or {}, sort_keys=True, ensure_ascii=False)[:400]


def blind_retry(log: RunLog | None, name: str, args: dict) -> str:
    """The very same call already failed in this request: an environment failure (not installed, not found) won't
    change by trying again; an execution failure gets one retry. Then a different approach is required."""
    if log is None or not log.failed_calls:
        return ""
    n, klass, why = log.failed_calls.get(_call_key(name, args), (0, "", ""))
    if (klass == "environment" and n >= 1) or (klass == "execution" and n >= 2) or (klass == "transient" and n >= MAX_TRANSIENT):
        return (f"Not done: this exact {name} call already failed {n}x in this request ({why}). Repeating it won't "
                "help: use a different method, or tell the user plainly what's wrong.")
    return ""


def declined_before(log: RunLog | None, name: str, args: dict) -> str:
    """The user said no to this target earlier in the request: another tool for the same thing is a retry too
    (on the PC, a declined browser_navigate was followed by Start-Process for the same page)."""
    if log is None or not log.declined:
        return ""
    hit = _targets(args) & log.declined
    if not hit:
        blob = json.dumps(args or {}, ensure_ascii=False).lower()
        hit = {t for t in log.declined if len(t) >= 6 and "." in t and t in blob}
    if hit:
        return (f"Not done: you already declined this ({sorted(hit)[0]}) in this request. Don't retry it in another "
                "way; ask the user what they'd prefer.")
    return ""


def record(tool: str, args: dict, ok: bool, text: str, seconds: float = 0.0, log: RunLog | None = None) -> None:
    if not enabled() or not tool:
        return
    klass = "" if ok else classify(tool, text)
    if log is not None and klass == "declined":
        log.declined |= _targets(args)
    if log is not None and klass in ("environment", "execution", "transient"):
        key = _call_key(tool, args)
        n = log.failed_calls.get(key, (0, "", ""))[0]
        log.failed_calls[key] = (n + 1, klass, mask(text)[:120])
    with _lock:
        data = _load()
        t = data["tools"].setdefault(tool, {"ok": 0, "failed": 0, "seconds": 0.0})
        t["ok" if ok else "failed"] += 1
        t["seconds"] = round(t["seconds"] + max(0.0, seconds), 2)
        if not ok and klass != "declined":
            sig = signature(tool, klass, text)
            now = time.time()
            p = data["pitfalls"].setdefault(sig, {
                "tool": tool, "class": klass, "example": mask(text), "count": 0, "first": now, "last": now,
                "shown": 0, "recurred": 0, "status": "watching", "alternative": alternative(tool, klass)})
            if now - p.get("last", now) > WINDOW_S:
                p["count"] = 0  # a failure a month ago isn't a pattern
            p["count"] += 1
            p["last"] = now
            p["targets"] = sorted(set(p.get("targets", [])) | _targets(args))[-10:]
            if p["status"] == "watching" and p["count"] >= 2 and p["alternative"]:
                p["status"] = "active"
            if log is not None:
                if sig in log.shown:
                    p["recurred"] += 1  # it was shown and happened anyway: counts against the pitfall
                    log.shown.discard(sig)  # once per run
                log.failed.append(sig)
        _save(data)


def failed_before(tool: str, args: dict) -> bool:
    """This exact tool already failed on this target here (an app that isn't installed, a page that wouldn't open).
    The fast path then leaves the request to the model, which sees the pitfall and picks another route."""
    if not enabled():
        return False
    want = _targets(args)
    if not want:
        return False
    with _lock:
        data = _load()
    return any(p["tool"] == tool and p["status"] in ("active", "watching") and p["class"] in ("environment", "execution")
               and want & set(p.get("targets", [])) for p in data["pitfalls"].values())


def note_correction(previous_goal: str, tools: list[str]) -> None:
    """The user corrected the last result: a reasoning failure for its main tool."""
    if not enabled() or not tools:
        return
    record(tools[-1], {}, False, f"user corrected the result of: {previous_goal[:80]}")


def finish_run(log: RunLog | None, outcome: dict) -> None:
    """Run-level numbers for the benchmark: route used, false claims caught, repeated mistakes."""
    if not enabled():
        return
    with _lock:
        data = _load()
        runs = data["runs"]
        for k in ("total", "fastpath", "compiled", "skill", "false_done_caught", "repeated_mistakes", "stopped"):
            runs.setdefault(k, 0)
        runs["total"] += 1
        route = outcome.get("route", "llm")
        if route in ("fastpath", "compiled", "skill"):
            runs[route] += 1
        if outcome.get("false_done_caught"):
            runs["false_done_caught"] += 1
        if outcome.get("stopped"):
            runs["stopped"] += 1
        if log is not None:
            seen: set[str] = set()
            for sig in log.failed:
                p = data["pitfalls"].get(sig)
                if sig in seen or (p and p["count"] > 1):
                    runs["repeated_mistakes"] += 1
                seen.add(sig)
        _retire(data)
        _save(data)


def _retire(data: dict) -> None:
    for p in data["pitfalls"].values():
        if p["status"] == "active" and p["shown"] >= TRIAL_SHOWS and p["recurred"] * 2 >= p["shown"]:
            p["status"] = "not helping"


def _about(p: dict, request: str) -> bool:
    """A failure seen once is shown only when this request is about the same thing (same app, page or file)."""
    low = (request or "").lower()
    keys = {_SAME_APP.get(t, t) for t in p.get("targets", [])} | set(p.get("targets", []))
    return bool(low) and any(len(t) >= 3 and re.search(r"(?<![\w])" + re.escape(t) + r"(?![\w])", low) for t in keys)


def prompt_block(tool_names: list[str] | set[str], log: RunLog | None = None, request: str = "") -> str:
    if not enabled():
        return ""
    names = set(tool_names or [])
    with _lock:
        data = _load()
        pits = [(k, p) for k, p in data["pitfalls"].items()
                if (p["status"] == "active" and (p["tool"] in names or p["class"] == "tool_selection"))
                or (p["status"] == "watching" and p["class"] == "environment" and p["tool"] in names
                    and _about(p, request))]
        pits.sort(key=lambda kp: (-kp[1]["count"], -kp[1]["last"]))
        pits = pits[:SHOWN_MAX]
        if log is not None:
            for k, p in pits:
                if k not in log.shown:
                    p["shown"] += 1
                    log.shown.add(k)
            if pits:
                _save(data)
    out = tricks_block(request)
    if not pits:
        return out
    lines = [f"- {p['tool']} failed {p['count']}x here ({p['example'][:80]}). {p['alternative']}" for _, p in pits]
    return out + "KNOWN PITFALLS ON THIS PC (learned from earlier failures):\n" + "\n".join(lines) + "\n\n"


# ------------------------------------------------------------------ what works on a site
#
# "Learn it so you don't waste my time": on LinkedIn, Enter didn't send the message; Tab to the Send button and Enter
# did. A trick is kept per site (linkedin, gmail, ...) and shown to the model whenever Zuvo works on that site again.
# It comes from what Zuvo saw work (the Send button after Enter failed) or from you saying "learn it" / "remember
# this" right after something worked. Only plain steps are kept (keys, which button): never the text typed, a
# password or an address. Settings > Rules and learning lists them; each can be switched off or forgotten.

MAX_TRICKS = 60
_GENERIC_SITES = {"google chrome", "chrome", "new tab", "zuvo", "jarvis", ""}


def site_key(text: str) -> str:
    """'https://www.linkedin.com/mynetwork/' or 'Connections | LinkedIn - Google Chrome' -> 'linkedin'."""
    t = (text or "").strip().lower()
    if not t:
        return ""
    m = re.match(r"^(?:[a-z]+://)?([^/\s:]+\.[a-z]{2,})(?:[:/]|$)", t)
    if m:
        parts = [p for p in m.group(1).split(".") if p not in ("www", "m", "web", "app", "mail")]
        if len(parts) >= 2 and parts[-2] in ("co", "com", "org", "net", "gov", "edu") and len(parts) >= 3:
            return parts[-3]
        return parts[-2] if len(parts) >= 2 else (parts[0] if parts else "")
    t = re.sub(r"\s+-\s+(google chrome|microsoft edge|mozilla firefox|brave)$", "", t)
    seg = [x.strip() for x in re.split(r"\s[|\-\u2013\u2014]\s", t) if x.strip()]
    name = seg[-1] if seg else t
    name = re.sub(r"^\(\d+\)\s*", "", name)
    return "" if name in _GENERIC_SITES else re.sub(r"[^a-z0-9 ]", "", name).strip()[:40]


def current_site() -> str:
    """The site Zuvo is working on now: the address it last opened, else the browser window's title."""
    try:
        from . import worldstate

        for kind in ("url", "tab"):
            p = worldstate.get(kind)
            if p is not None and site_key(p.label):
                return site_key(p.label)
        win = worldstate.browser_window()
        if win is not None:
            return site_key(getattr(win, "title", ""))
    except Exception:
        pass
    return ""


def _clean_how(how: str) -> str:
    h = _SECRET.sub("***", how or "")
    h = re.sub(r"https?://\S+", "<link>", h)
    h = re.sub(r"\S+@\S+\.\w+", "<email>", h)
    return re.sub(r"\s+", " ", h).strip()[:220]


def note_trick(site: str, how: str, source: str = "seen") -> dict | None:
    """Keep 'how' as something that works on `site`. Returns the trick, or None when it isn't kept."""
    site = site_key(site) or (site or "").strip().lower()[:40]
    how = _clean_how(how)
    if not enabled() or not site or len(how) < 6 or "***" in how:
        return None
    with _lock:
        data = _load()
        tricks = data.setdefault("tricks", {})
        key = "trick-" + hashlib.sha1(f"{site}|{how.lower()}".encode()).hexdigest()[:10]
        t = tricks.get(key) or {"site": site, "how": how, "source": source, "count": 0, "first": time.time(),
                                "status": "on"}
        t["count"] += 1
        t["last"] = time.time()
        if source == "you":
            t["source"] = "you"
        tricks[key] = t
        if len(tricks) > MAX_TRICKS:
            for k in sorted(tricks, key=lambda k: tricks[k].get("last", 0))[: len(tricks) - MAX_TRICKS]:
                tricks.pop(k, None)
        _save(data)
    return {"id": key, **t}


def tricks_for(site: str) -> list[dict]:
    site = site_key(site) or (site or "").lower()
    if not site or not enabled():
        return []
    with _lock:
        data = _load()
    got = [{"id": k, **t} for k, t in data.get("tricks", {}).items() if t.get("site") == site and t.get("status") == "on"]
    got.sort(key=lambda t: (t.get("source") != "you", -t.get("count", 0), -t.get("last", 0)))
    return got[:5]


def tricks_block(request: str = "") -> str:
    sites = [current_site()]
    m = re.search(r"\b[\w-]+\.(?:com|org|net|io|pk|ai|dev|app)\b", request or "", re.I)
    if m:
        sites.append(site_key(m.group(0)))
    sites = [x for i, x in enumerate(sites) if x and x not in sites[:i]]
    with _lock:
        data = _load()
    known = {t.get("site") for t in data.get("tricks", {}).values()}
    for name in known:
        if name and re.search(rf"\b{re.escape(name)}\b", request or "", re.I) and name not in sites:
            sites.append(name)
    lines = []
    for site in sites[:2]:
        for t in tricks_for(site):
            lines.append(f"- On {site}: {t['how']}" + (" (you taught me this)" if t.get("source") == "you" else ""))
    if not lines:
        return ""
    return "WHAT WORKS ON THIS SITE (learned on this PC; use it first):\n" + "\n".join(lines) + "\n\n"


def describe_steps(steps: list[tuple[str, dict, bool, str]]) -> str:
    """The plain steps that worked after the last failure, e.g. "press tab+tab+enter, then click the 'Send'
    button". `steps` are (tool, args, ok, result text) in order, newest last."""
    last_fail = max((i for i, s in enumerate(steps) if not s[2]), default=-1)
    after = [s for s in steps[last_fail + 1:] if s[2]]
    if last_fail < 0:
        after = steps[-3:]
    parts: list[str] = []
    for tool, args, ok, text in after:
        if tool == "press_keys":
            keys = [str(k).lower() for k in (args.get("keys") or [])]
            if keys:
                parts.append("press " + "+".join(keys))
        elif tool == "click_element":
            m = re.search(r"Clicked \[\d+\] (\w+) '([^']{1,40})'", text or "")
            if m:
                parts.append(f"click the '{m.group(2)}' {m.group(1).lower()}")
        elif tool == "type_text":
            parts.append("type the text" + (" and press Enter" if args.get("press_enter") else ""))
        elif tool == "scroll":
            continue
        if len(parts) >= 3:
            break
    return ", then ".join(parts)


# ------------------------------------------------------------------ controls (Settings > Learning, /api/learning)

def public() -> dict:
    with _lock:
        data = _load()
    pits = [{"id": k, **p} for k, p in sorted(data["pitfalls"].items(), key=lambda kp: -kp[1]["last"])]
    tricks = [{"id": k, **t} for k, t in sorted(data.get("tricks", {}).items(), key=lambda kt: -kt[1].get("last", 0))]
    return {"pitfalls": pits, "tricks": tricks, "tools": data["tools"], "runs": data["runs"], "enabled": enabled()}


def forget(pitfall_id: str = "") -> int:
    with _lock:
        data = _load()
        if not pitfall_id:
            n = len(data["pitfalls"])
            data = {"pitfalls": {}, "tools": {}, "runs": {}}
        elif pitfall_id.startswith("trick-"):
            n = 1 if data.setdefault("tricks", {}).pop(pitfall_id, None) else 0
        else:
            n = 1 if data["pitfalls"].pop(pitfall_id, None) else 0
        _save(data)
    return n


def set_status(pitfall_id: str, status: str) -> bool:
    if status not in ("active", "watching", "off"):
        return False
    with _lock:
        data = _load()
        if pitfall_id.startswith("trick-"):
            t = data.setdefault("tricks", {}).get(pitfall_id)
            if not t:
                return False
            t["status"] = "off" if status == "off" else "on"
            _save(data)
            return True
        p = data["pitfalls"].get(pitfall_id)
        if not p:
            return False
        p["status"] = status
        if status == "active":
            p["shown"] = p["recurred"] = 0  # a fresh trial
        _save(data)
    return True
