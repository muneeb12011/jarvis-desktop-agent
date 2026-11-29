"""
Tool policy: what Zuvo may do at all, what always needs your OK, and the lockdown switch.

This sits on top of the existing approval rules (each tool's own `confirm`, autonomy.py and the
prompt-injection guard in guard.py) and can only make them stricter, never looser:

1. Lockdown. "Lock Zuvo" (HUD, phone, or saying it) blocks every action that changes anything until you
   unlock it at the PC. Looking, reading and answering still work. Meant for "my phone was stolen" or "I'm
   stepping away and don't want anything to happen".
2. Your own rules, in DATA_DIR/tool_policy.json: per tool or per category, "ask" (always ask) or "block"
   (never run). For example {"rules": {"run_powershell": "ask", "category:leads": "block"}}.
3. Risky actions always ask, even in "work without asking" mode: anything that contacts other people or
   spends money (send, post, reply, email, message, pay, buy, transfer, publish, invite, share, delete) from an
   integration, plus power/shell/downloads when their own rule says the variant is risky.
4. Strict obedience (on by default, JARVIS_STRICT_OBEDIENCE=0 turns it off): Zuvo acts only on your
   commands. A request that didn't come from you (a routine, a background trigger, a heads-up) can't send,
   post, pay, delete or run shell commands without asking you first.

`decide()` returns (reason, blocked): `blocked` is a refusal message and the tool does not run; otherwise
`reason` is the approval question (or None to run freely).
"""

from __future__ import annotations

import json
import logging
import re
import threading
import time
from typing import Any

from . import config
from .autonomy import HardConfirm

logger = logging.getLogger(__name__)

STRICT_OBEDIENCE = config._get_bool("JARVIS_STRICT_OBEDIENCE", True)  # type: ignore[attr-defined]

# Tools that only look or answer: allowed even in lockdown.
READ_ONLY_PREFIXES = ("list_", "get_", "read_", "find_", "recall", "search_", "what_", "activity_", "code_")
READ_ONLY = {
    "screenshot",
    "wait",
    "scroll",
    "web_search",
    "weather",
    "news_headlines",
    "system_status",
    "about_me",
    "update_plan",
    "daily_briefing",
    "knowledge_search",
    "research_result",
    "integrations_status",
    "job_result",
    "team_status",
    "lead_detail",
    "comment_report",
    "meeting_status",
    "meeting_notes",
    "screen_recall_at",
    "headsup",
    "recent_headsups",
    "undo_history",
    "clipboard_history",
    "security_check",
    "verify_action_log",
    "ai_agent_detail",
    "ai_agents_overview",
    "read_webpage",
    "git_status",
    "git_diff",
    "git_log",
    "powershell_help",
}
# Never blocked by lockdown: stopping things is always allowed.
STOPPERS = {"cancel_job", "cancel_team", "pause_job", "cancel_reminder", "stop_meeting", "lock_jarvis", "alert_phone"}

# Tools whose own approval rule, when it fires, is about something that can't be taken back.
CRITICAL = {"power", "run_powershell", "download_file", "git_push", "git_pull"}
# Built-in tools that reach other people.
OUTWARD = {"post_approved_comment", "finish_comment", "approve_comments", "draft_outreach"}
_OUTWARD_VERB = re.compile(
    r"(^|_)(send|post|reply|email|mail|message|dm|tweet|publish|invite|share|pay|buy|purchase|order|transfer|"
    r"charge|refund|delete|remove|destroy|archive|merge|deploy|comment)(_|$)",
    re.IGNORECASE,
)

_lock = threading.RLock()
_cache: dict | None = None


def _path():
    return config.DATA_DIR / "tool_policy.json"


def load() -> dict:
    global _cache
    with _lock:
        if _cache is not None:
            return _cache
        data: dict = {}
        try:
            data = json.loads(_path().read_text(encoding="utf-8"))
            if not isinstance(data, dict):
                data = {}
        except (OSError, ValueError):
            data = {}
        rules = data.get("rules") if isinstance(data.get("rules"), dict) else {}
        data["rules"] = {str(k): str(v).lower() for k, v in rules.items() if str(v).lower() in ("ask", "block")}
        data["locked"] = bool(data.get("locked"))
        _cache = data
        return data


def _save(data: dict) -> None:
    global _cache
    with _lock:
        p = _path()
        tmp = p.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, indent=1), encoding="utf-8")
        tmp.replace(p)
        _cache = data


def locked() -> bool:
    return load()["locked"]


def set_locked(on: bool, by: str = "you") -> dict:
    data = dict(load())
    data["locked"] = bool(on)
    data["locked_at"] = time.time() if on else None
    data["locked_by"] = by[:60] if on else ""
    _save(data)
    from . import audit

    audit.record("lockdown", detail="locked" if on else "unlocked", source=by)
    return status()


def set_rule(target: str, action: str) -> dict:
    """action: "ask", "block", or "" to remove the rule. target: a tool name or "category:<name>"."""
    target = target.strip()[:80]
    if not re.fullmatch(r"(category:)?[a-z0-9_:\-]{1,80}", target):
        raise ValueError("Name a tool (like run_powershell) or a category (like category:shell).")
    data = dict(load())
    rules = dict(data["rules"])
    if action in ("ask", "block"):
        rules[target] = action
    else:
        rules.pop(target, None)
    data["rules"] = rules
    _save(data)
    from . import audit

    audit.record("policy", tool=target, detail=action or "removed")
    return status()


def status() -> dict:
    d = load()
    return {
        "locked": d["locked"],
        "locked_by": d.get("locked_by", ""),
        "rules": d["rules"],
        "strict_obedience": STRICT_OBEDIENCE,
    }


def is_read_only(tool: Any) -> bool:
    name = getattr(tool, "name", "")
    if name in READ_ONLY:
        return True
    if getattr(tool, "mutates", False) or getattr(tool, "ui_thread", False):
        return False
    if (getattr(tool, "source", "builtin") or "builtin") != "builtin":
        return name.startswith(READ_ONLY_PREFIXES)
    return name.startswith(READ_ONLY_PREFIXES)


def is_outward(tool: Any) -> bool:
    """Contacts other people, spends money or deletes something outside this PC."""
    name = getattr(tool, "name", "")
    if name in OUTWARD:
        return True
    source = getattr(tool, "source", "builtin") or "builtin"
    return source != "builtin" and bool(_OUTWARD_VERB.search(name.split(".")[-1].split("__")[-1]))


def _rule_for(tool: Any) -> str:
    rules = load()["rules"]
    name = getattr(tool, "name", "")
    return rules.get(name) or rules.get(f"category:{getattr(tool, 'category', '')}") or ""


def decide(tool: Any, args: dict, reason: str | None, automated: bool = False) -> tuple[str | None, str | None]:
    """(approval reason or None, refusal or None). Never weakens `reason`."""
    if tool is None:
        return reason, None
    name = getattr(tool, "name", "")
    if locked() and name not in STOPPERS and not is_read_only(tool):
        return reason, (
            "Zuvo is locked, so I can't do that. Unlock it at the PC (Settings > Security) and ask again."
        )
    rule = _rule_for(tool)
    if rule == "block":
        return reason, f"Your tool policy blocks {name.replace('_', ' ')}. Change it in Settings > Security."
    if isinstance(reason, HardConfirm):
        return reason, None
    label = name.replace("_", " ")
    if is_outward(tool):
        return HardConfirm(reason or f"This will {label} - it reaches other people or can't be undone. Go ahead?"), None
    if name in CRITICAL and getattr(tool, "confirm", None):
        # Asked even in "work without asking": the tool's own rule only fires for the risky variants
        # (a read-only PowerShell command or a PDF download stays free).
        try:
            own = tool.confirm(args)
        except Exception:
            own = f"Run {label}?"
        if own:
            return HardConfirm(reason or own), None
    risky_unasked = (
        name in CRITICAL
        or getattr(tool, "category", "") in ("shell", "system", "git")
        or (getattr(tool, "source", "builtin") != "builtin" and getattr(tool, "mutates", True))
    )
    if STRICT_OBEDIENCE and automated and not is_read_only(tool) and risky_unasked:
        return HardConfirm(
            reason or f"This wasn't a request from you (it came from a routine or a trigger). Allow {label}?"
        ), None
    if rule == "ask":
        return HardConfirm(reason or f"Your tool policy says to ask first: {label}?"), None
    return reason, None


def prompt_block() -> str:
    if locked():
        return (
            "\nLOCKED: the user locked Zuvo. Don't try to change anything (apps, files, messages, settings); "
            "only look, read and answer. If asked to act, say Zuvo is locked and can be unlocked at the PC.\n"
        )
    return ""


def reset_for_tests() -> None:
    global _cache
    _cache = None
