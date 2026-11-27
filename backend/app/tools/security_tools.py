"""Security and "call me" tools: run the security self-test, check the action log, lock Zuvo, alert the phone."""

from __future__ import annotations

import secrets

from .. import audit, policy, security_check
from . import ToolResult, tool


@tool(
    "security_check",
    "Run Zuvo's security self-test (login token, encrypted keys, approvals, injection guard, action log, phones) "
    "and report what passed and what needs fixing.",
    category="security",
)
def security_check_tool() -> ToolResult:
    return ToolResult(security_check.summary())


@tool(
    "verify_action_log",
    "Check that the tamper-evident log of everything Zuvo did is intact, and show the last few actions.",
    {"last": {"type": "integer", "description": "How many recent actions to list (default 10)."}},
    category="security",
)
def verify_action_log(last: int = 10) -> ToolResult:
    v = audit.verify()
    head = (
        f"Action log intact: {v['entries']} entries."
        if v["ok"]
        else f"The action log was TAMPERED with: {v['problem']}."
    )
    rows = audit.recent(max(1, min(int(last or 10), 50)))
    lines = [
        f"- #{r['seq']} {r['kind']} {r.get('tool', '')} {'ok' if r.get('ok') else ('failed' if r.get('ok') is False else '')}".rstrip()
        for r in rows
    ]
    return ToolResult(head + ("\nRecent:\n" + "\n".join(lines) if lines else ""))


@tool(
    "lock_jarvis",
    "Lock Zuvo: block every action that changes anything (only looking and answering keep working) until the "
    "user unlocks it at the PC. Use when the user says lock yourself / lockdown / my phone was stolen.",
    category="security",
)
def lock_jarvis() -> ToolResult:
    policy.set_locked(True, by="voice or chat")
    return ToolResult(
        "Locked. I won't change anything until you unlock me at the PC (Settings > Security).",
        ui={"type": "security", "policy": policy.status()},
    )


@tool(
    "alert_phone",
    "Get the user's attention on their phone when you NEED them: a decision only they can make, something to check "
    "on screen, a problem, or important news. urgent=true keeps ringing until they acknowledge it; use urgent only "
    "when waiting would cause harm or the task is blocked on them. Not for routine progress.",
    {
        "message": {"type": "string", "description": "What you need from them, in one or two plain sentences."},
        "urgent": {"type": "boolean", "description": "Keep alerting until acknowledged (default false)."},
    },
    required=["message"],
    category="assistant",
)
def alert_phone(message: str, urgent: bool = False) -> ToolResult:
    text = " ".join(str(message).split())[:400]
    if not text:
        return ToolResult("Nothing to send.", ok=False)
    aid = secrets.token_hex(5)
    return ToolResult(
        f"Sent to the phone{' as an urgent alert (it keeps ringing until they answer)' if urgent else ''}.",
        ui={"type": "urgent" if urgent else "phone_alert", "id": aid, "text": text},
    )
