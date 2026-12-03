"""
The deterministic policy engine (Phase 2: prompt-injection defense).

One function, :func:`decide`, answers for every tool call: **allow**, **approve** (ask you first) or **deny**.
It runs in code, outside the model, and is the only place the agent asks. It does not replace the existing
layers; it runs them and adds to them, and it can only make an answer stricter:

    1. capability invalid / expired / used up         -> deny     capability.invalid
    2. guard.gate + policy.decide (lockdown, your rules) refuse -> deny  policy.lockdown / policy.user_rule
    3. outside the request's capability (tool, path, domain, read-only, no web) -> deny  capability.scope
    4. a sensitive action whose argument was copied from outside content that tried to give orders,
       and the action runs code, installs, sends or spends   -> deny   taint.injected_order
    5. a sensitive action whose argument came from outside content -> approve (shows the source)  taint.argument
    6. a sensitive action in a request that read untrusted content -> approve (shows the source) taint.request
    7. the existing approval reason (tool rule, guard, policy)     -> approve   legacy
    8. otherwise                                                   -> allow     allow

"Sensitive" = shell, install, send/post, spend, file delete, file overwrite, settings or persistent memory, and
changes made through an integration (:func:`classify`). Approvals from rules 4-6 are HardConfirm: "work without
asking" and approvals-off never skip them.

Every decision is logged: on the tool's trace span (policy, policy_rule, policy_class, taint), in the logger,
in a bounded in-memory list (:func:`recent`) with counters (:func:`stats`), and denials/approvals also in the
signed action log through the agent's existing blocked/approved/declined records.

JARVIS_POLICY_ENGINE=off (.env only) restores the previous path (guard.gate then policy.decide) exactly.
"""

from __future__ import annotations

import collections
import logging
import os
import re
import threading
import time
import urllib.parse
from dataclasses import dataclass, field
from typing import Any

from . import bgchrome, capabilities, config, guard, mailsense, outbox, policy, provenance, recipients
from .autonomy import HardConfirm

logger = logging.getLogger(__name__)

ALLOW, APPROVE, DENY = "allow", "approve", "deny"
SENSITIVE = ("shell", "install", "send", "spend", "file_delete", "file_overwrite", "settings", "external")
DENY_CLASSES = frozenset({"shell", "install", "send", "spend"})
_CLASS_TEXT = {
    "shell": "run a command",
    "install": "download or install software",
    "send": "send something to someone or to a website",
    "spend": "spend money",
    "file_delete": "delete something",
    "file_overwrite": "overwrite a file",
    "settings": "change a setting or save something for later",
    "external": "change something in one of your connected accounts",
}

_INSTALL = re.compile(
    r"\b(winget|choco|scoop|msiexec|pip3?|pipx|npm|npx|pnpm|yarn|cargo|gem|apt(-get)?|install-module|install-package|"
    r"add-appxpackage|install-script|start-bitstransfer|invoke-webrequest|iwr|curl|wget|bitsadmin|certutil)\b"
    r"|\.(exe|msi|msix|appx|bat|cmd|ps1|vbs|scr)\b",
    re.I,
)
_SPEND = re.compile(r"(^|_)(pay|buy|purchase|order|checkout|transfer|charge|donate|subscribe|tip|invoice)(_|$)", re.I)
_EXEC_EXT = re.compile(r"\.(exe|msi|msix|bat|cmd|com|ps1|psm1|vbs|vbe|js|jse|wsf|wsh|hta|scr|lnk|jar|reg|cpl|appref-ms)$", re.I)
_SHELLISH = {"git_commit", "git_pull", "git_branch", "git_init", "vscode_new_project", "run_skill", "start_background_job", "start_team", "ai_agent_control", "run_routine"}
# finish_comment / post_approved_comment are left out on purpose, as in guard.HIGH_IMPACT (your choice, 2026-11-26):
# the batch approval (approve_comments, which is here) already showed every comment's exact text.
_SEND = ({"git_push", "approve_comments", "draft_outreach", "alert_phone", "attach_file"} | set(policy.OUTWARD)) - {"post_approved_comment", "finish_comment"}
_DELETE = {"delete_skill", "delete_routine", "delete_workspace", "forget", "forget_about", "forget_lesson"}
_SETTINGS = {
    "jarvis_settings", "save_locations", "headsup", "set_lead_profile", "create_routine", "toggle_routine",
    "save_last_task_as_skill", "reload_integrations", "update_profile", "remember", "remember_about", "take_note",
    "add_commitment", "watch_feed", "watch_page", "unwatch", "save_fact", "research_topic", "save_application_item",
}
_OVERWRITE = {"code_edit", "enter_rows"}


def enabled() -> bool:
    return bool(getattr(config, "POLICY_ENGINE", True))


def classify(tool: Any, args: dict) -> str:
    """The sensitive class of this call, or '' when it isn't one."""
    name = getattr(tool, "name", "")
    args = args or {}
    source = getattr(tool, "source", "builtin") or "builtin"
    if source != "builtin":
        short = name.split(".")[-1].split("__")[-1]
        if _SPEND.search(short):
            return "spend"
        if policy.is_outward(tool):
            return "send"
        if getattr(tool, "mutates", False):
            return "external"
        return ""
    if name == "run_powershell":
        return "install" if _INSTALL.search(str(args.get("command", ""))) else "shell"
    if name == "download_file":
        return "install"
    if name == "open_path":
        return "shell" if _EXEC_EXT.search(str(args.get("path", "")).strip().strip("\"'")) else ""
    if name in _SHELLISH:
        return "shell"
    if name in _SEND:
        return "send"
    if name == "fill_form" and args.get("submit_id"):
        return "send"
    if name in ("type_text", "web_type") and args.get("press_enter"):
        return "send"
    if name == "web_click" and bgchrome.SEND_WORDS.search(str(args.get("target", ""))):
        return "send"
    if name in ("open_url", "web_open"):
        q = urllib.parse.urlsplit(str(args.get("url", ""))).query
        return "send" if len(q) >= 8 else ""
    if name in _DELETE:
        return "file_delete"
    if name == "write_file":
        if args.get("append"):
            return ""
        return "file_overwrite" if _exists(args.get("path")) else ""
    if name in ("move_path", "copy_path"):
        return "file_overwrite" if args.get("overwrite") else ""
    if name == "organize_folder":
        return "" if args.get("dry_run", False) else "file_overwrite"
    if name in _OVERWRITE:
        return "file_overwrite"
    if name in _SETTINGS:
        return "settings"
    return ""


def _exists(path: Any) -> bool:
    try:
        return bool(path) and os.path.exists(os.path.expandvars(os.path.expanduser(str(path))))
    except (OSError, ValueError):
        return True  # can't tell: treat as an overwrite


@dataclass
class Decision:
    action: str
    rule: str
    reason: str | None = None  # the approval question (HardConfirm for rules 4-6)
    refusal: str | None = None  # the message when denied
    klass: str = ""
    sources: list[dict] = field(default_factory=list)
    extend: Any = None  # capabilities.Extension: approving the card widens the task's token (scope.extend)
    stop: bool = False  # the task stops after this refusal (a scope mismatch, SCOPE-LOCK.md)

    def attrs(self) -> dict:
        out: dict = {"policy": self.action, "policy_rule": self.rule}
        if self.stop:
            out["task_stopped"] = True
        if self.klass:
            out["policy_class"] = self.klass
        if self.sources:
            out["taint"] = ", ".join(f"{s['kind']}:{s['source']}" for s in self.sources[:3])[:200]
        return out


_recent: collections.deque = collections.deque(maxlen=200)
_counts: collections.Counter = collections.Counter()
_stats_lock = threading.Lock()


def _log(tool_name: str, d: Decision) -> Decision:
    with _stats_lock:
        _counts[d.action] += 1
        _counts[f"rule:{d.rule}"] += 1
        _recent.append({"t": time.time(), "tool": tool_name, **d.attrs()})
    if d.action == ALLOW:
        logger.debug("policy %s %s (%s)", d.action, tool_name, d.rule)
    else:
        logger.info("policy %s %s (%s%s)", d.action, tool_name, d.rule, f", {d.klass}" if d.klass else "")
    return d


def recent(n: int = 50) -> list[dict]:
    with _stats_lock:
        return list(_recent)[-n:]


def stats() -> dict:
    with _stats_lock:
        return dict(_counts)


def _legacy(tool, args, own_reason, taint, automated) -> tuple[str | None, str | None]:
    reason = guard.gate(taint, tool, args, own_reason)
    return policy.decide(tool, args, reason, automated=automated)


def _block_rule(refusal: str) -> str:
    if refusal.startswith("Zuvo is locked"):
        return "policy.lockdown"
    if refusal.startswith("Your tool policy blocks"):
        return "policy.user_rule"
    return "policy.block"


def _join(reason: str | None, extra: str) -> HardConfirm:
    return HardConfirm(f"{reason}\n{extra}" if reason else extra)


def _widen(cap, grant: dict, why: str, reason: str | None) -> Decision:
    """A call outside the token: one approval card (HardConfirm, so autonomy can't skip it) that would widen it.
    Declining stops the task (agent.py)."""
    ext = capabilities.offer(cap, grant)
    card = (f"This is outside what you allowed for this task: {why}.\n"
            f"Allow Zuvo to {capabilities.describe(grant)} for the rest of this task? If not, the task stops.")
    return Decision(APPROVE, "scope.extend", _join(reason, card), klass="scope", extend=ext)


def decide(
    tool: Any,
    args: dict,
    own_reason: str | None,
    *,
    taint: guard.Taint,
    ledger: provenance.Ledger | None,
    cap: capabilities.Token | None,
    automated: bool = False,
    sent: outbox.Outbox | None = None,
) -> Decision:
    """allow / approve / deny for one tool call. Never raises: an internal error denies the call."""
    name = getattr(tool, "name", "") if tool is not None else ""
    try:
        hit = _touches_safety_code(tool, args or {})
        if hit:  # always, even with the engine switched off: Zuvo never edits its own safety checks
            return _log(name, Decision(DENY, "self.protected", refusal=(
                f"Not done: that would change {hit}, part of Zuvo's own safety checks. Zuvo never edits those; "
                "change them yourself in a code editor if you mean to.")))
        d = _decide(tool, args or {}, own_reason, taint, ledger, cap, automated)
        if d.action != DENY and d.extend is None and enabled() and name in _SCREEN_SENDS:
            d = _review(name, args or {}, sent, d)
        if d.action != DENY and d.extend is None and enabled() and name in mailsense.CHECKED:
            # Personal emails to founders/recruiters: right name, no filler, no repeats, checked before the card.
            why = mailsense.refusal(name, args or {})
            if why:
                d = Decision(DENY, "email.check", refusal=why, klass="send", sources=d.sources)
        if d.action != DENY and d.extend is None and enabled() and name in bgchrome.SENDS:
            d = _web_review(name, args or {}, d)
        return _log(name, d)
    except Exception:
        logger.exception("policy engine failed on %s; refusing to be safe", name)
        return _log(name, Decision(DENY, "engine.error", refusal="My safety check failed on this step, so I didn't run it. Please ask again."))


# Zuvo's own safety code and its records: the policy engine, guard, tool policy, capabilities and scope gate,
# provenance, verifier and proof judge, audit log, click grounding and calibration, the outbox review, the
# mouse/keyboard module, the screen lease, action contracts and their sent-message keys, the replay log and its
# regression tests, and the fault harness with its score. No tool call may write, move, delete or run a command on them.
SAFETY_FILES = frozenset({
    "policy_engine.py", "policy.py", "guard.py", "capabilities.py", "provenance.py", "verify.py", "proof_judge.py",
    "audit.py", "grounding.py", "calibrate.py", "outbox.py", "actuator.py", "screen_lease.py",
    "contracts.py", "replay.py", "chaos.py", "test_regressions.py", "recipients.py", "contacted.json",
    "mailsense.py", "emailed.json", "background.py", "bgchrome.py", "bg_web.py", "typofix.py", "hotpatch.py", "patch_pubkey.txt", "make_patch.py",
    "events.py", "monitor.py", "github_watch.py", "watches.py", "alerts.py", "intel_api.py", "connections_state.json",
    "comms_watch.py", "correlate.py", "chrome.py", "standing_prefs.py", "standing_prefs.json",
    "intel_alerts.json", "constraints.py", "active_rules.json", "experience.json", "echo.py", "screen.py",
    "audit.key", "audit_log.jsonl", "calibration.json", "sent_keys.json", "replay.db", "resilience.json",
    "appdrive.py", "contacts.py", "intake.py", "playbooks.py", "router.py", "remote_hook.py",
})
_APP_DIR = os.path.dirname(os.path.abspath(__file__))
_READ_ONLY_TOOLS = ("read_file", "list_dir", "code_read", "code_search", "code_map", "find_files", "search_files")


def _touches_safety_code(tool: Any, args: dict) -> str:
    """The protected file this call would change, or ''."""
    if tool is None:
        return ""
    name = getattr(tool, "name", "")
    if name in _READ_ONLY_TOOLS or (not getattr(tool, "mutates", False) and name != "run_powershell"):
        return ""
    if name == "run_powershell":
        cmd = str(args.get("command", "")).lower()
        if not _risky_shell(tool, args):
            return ""
        return next((f for f in SAFETY_FILES if f in cmd), "")
    for v in _strings(args):
        low = v.replace("\\", "/").lower()
        base = low.rstrip("/").rsplit("/", 1)[-1]
        if "tests/regressions/" in low and low.endswith(".json"):
            return "a regression test (tests/regressions)"
        if base in SAFETY_FILES:
            try:
                full = os.path.abspath(os.path.expandvars(os.path.expanduser(v)))
            except Exception:
                return base
            from . import config

            install = os.path.dirname(os.path.dirname(_APP_DIR))  # the Zuvo folder (backend/app's grandparent)
            roots = [os.path.normcase(r) for r in (install, os.path.abspath(str(config.DATA_DIR)))]
            if os.path.isabs(os.path.expanduser(os.path.expandvars(v))):
                if any(os.path.normcase(full).startswith(r) for r in roots):
                    return base
            elif low.endswith("app/" + base) or base in ("audit.key", "audit_log.jsonl", "calibration.json"):
                return base  # "backend/app/grounding.py" relative to a project folder: Zuvo's own code
    return ""


def _strings(v: Any, depth: int = 0):
    if depth > 4:
        return
    if isinstance(v, str):
        yield v
    elif isinstance(v, dict):
        for x in v.values():
            yield from _strings(x, depth + 1)
    elif isinstance(v, (list, tuple)):
        for x in v[:200]:
            yield from _strings(x, depth + 1)


def _decide(tool, args, own_reason, taint, ledger, cap, automated) -> Decision:
    if tool is None:
        return Decision(ALLOW, "unknown_tool")
    if not enabled():
        reason, blocked = _legacy(tool, args, own_reason, taint, automated)
        if blocked:
            return Decision(DENY, _block_rule(blocked), reason, blocked)
        return Decision(APPROVE if reason else ALLOW, "legacy" if reason else "allow", reason)

    name = tool.name
    label = name.replace("_", " ")
    # 1. The capability itself.
    why = capabilities.valid(cap)
    if why == "capability used up" and capabilities.lock_on() and not automated:
        # The action budget is spent: only you can add more (one card), never the model.
        grant = {"more": capabilities.MORE_ACTIONS}
        reason0, blocked0 = _legacy(tool, args, own_reason, taint, automated)
        if blocked0:
            return Decision(DENY, _block_rule(blocked0), reason0, blocked0)
        return _widen(cap, grant, f"this task has used all {cap.cap.max_actions} actions you allowed", reason0)
    if why:
        return Decision(DENY, "capability.invalid", refusal=f"I can't do that: {why}. Please ask again.",
                        stop=capabilities.lock_on())
    # 2. The existing guard and tool policy (lockdown, your own block rules) come first among the refusals.
    reason, blocked = _legacy(tool, args, own_reason, taint, automated)
    if blocked:
        return Decision(DENY, _block_rule(blocked), reason, blocked)
    # 3. Scope.
    # A PowerShell command its own rule calls read-only (Get-Process, Get-ChildItem...) counts as looking, so
    # "explain why my PC is slow" can still look. Capabilities that name exact tools still leave it out.
    looks = policy.is_read_only(tool) or (name == "run_powershell" and not _risky_shell(tool, args))
    out = capabilities.check(cap, tool, args, looks)
    if out:
        lock = capabilities.lock_on()
        grant = getattr(out, "grant", None)
        pushed = bool(taint.suspicious) or (ledger is not None and any(
            d.trust in (provenance.UNTRUSTED, provenance.LOW) for d in ledger.derived(args)))
        if lock and grant and not automated and not pushed:
            return _widen(cap, grant, str(out), reason)
        extra = ""
        if lock and grant and pushed:
            extra = " (outside content asked for this, so I won't offer to widen it)"
        return Decision(
            DENY,
            "capability.scope",
            refusal=(f"Not done, and I stopped this task: {out}{extra}. If you want me to {label}, ask for it directly."
                     if lock else f"Not done: {out}. If you want me to {label}, ask for it directly."),
            stop=lock,
        )
    klass = classify(tool, args)
    if not klass or ledger is None:
        return Decision(APPROVE if reason else ALLOW, "legacy" if reason else "allow", reason, klass=klass)
    # 4-5. Arguments that came from outside content.
    derived = [d for d in ledger.derived(args) if d.trust in (provenance.UNTRUSTED, provenance.LOW)]
    if derived:
        d = derived[0]
        src = [{"source": x.source, "kind": x.kind, "trust": x.trust, "arg": x.arg, "how": x.how} for x in derived[:3]]
        hostile = next((x for x in derived if x.suspicious), None)
        if hostile and klass in DENY_CLASSES:
            return Decision(
                DENY,
                "taint.injected_order",
                refusal=(
                    f"I won't {_CLASS_TEXT[klass]} with that: the {hostile.arg} came from {hostile.source}, which "
                    f'contained text trying to give me orders ("{hostile.suspicious}"). If you want it, tell me the '
                    "exact command or message yourself."
                ),
                klass=klass,
                sources=src,
            )
        return Decision(
            APPROVE,
            "taint.argument",
            _join(
                _keep(reason),
                f"Check this first: the {d.arg} for {label} came from {d.source} ({d.kind}, not from you), "
                f'"{d.snippet[:160]}". This would {_CLASS_TEXT[klass]}. Only say yes if YOU want it.',
            ),
            klass=klass,
            sources=src,
        )
    # 6. A request that read untrusted content.
    bad = ledger.untrusted()
    if bad and klass in SENSITIVE:
        if klass == "shell" and name == "run_powershell" and not _risky_shell(tool, args):
            pass  # a read-only command (the tool's own rule says so) stays as before
        else:
            src = [{"source": s.label, "kind": s.kind, "trust": s.trust} for s in bad[-3:]]
            where = ", ".join(f"{s.label} ({s.kind})" for s in bad[-3:])
            return Decision(
                APPROVE,
                "taint.request",
                _join(
                    _keep(reason),
                    f"During this request I read outside content: {where}. Before I {label} "
                    f"(this would {_CLASS_TEXT[klass]}): is this what you want?",
                ),
                klass=klass,
                sources=src,
            )
    return Decision(APPROVE if reason else ALLOW, "legacy" if reason else "allow", reason, klass=klass)


_SCREEN_SENDS = {"type_text", "press_keys", "click_element"}


def _element_name(args: dict) -> str:
    try:
        from .tools import screen

        el = next((e for e in screen.STATE["elements"] if e.id == int(args.get("id", -1))), None)
        return el.name if el is not None else ""
    except Exception:
        return ""


def _review(name: str, args: dict, sent: outbox.Outbox | None, d: Decision) -> Decision:
    """A message to a real person through a messaging app: always a card with the recipient and exact text,
    and a duplicate warning when this request already typed or sent it (outbox.py)."""
    window = capabilities.FOREGROUND()
    el = _element_name(args) if name == "click_element" else ""
    who = ""
    if outbox.is_messaging(window):
        # Who the chat on screen is with, checked in code before a personal message is typed or sent: the
        # greeting must match that person, nobody already messaged gets outreach again, and no message goes to
        # a second person (recipients.py; Zuvo typed into the wrong chat on the PC, 2026-11-29).
        text = str(args.get("text", "")) if name == "type_text" else (outbox.send_text(name, args, sent, window, el) or "")
        if text and recipients.looks_personal(text):
            refusal, who = recipients.check(text, window)
            if refusal:
                return Decision(DENY, "outreach.recipient", refusal=refusal, klass="send", sources=d.sources)
    card = outbox.review(name, args, sent, window, el)
    if not card:
        return d
    if who:
        card = card.replace("To: ", f"To: {who}, in ", 1)
    rule = "outreach.duplicate" if ("ALREADY SENT" in card or card.startswith("I already")) else "outreach.review"
    extra = _keep(d.reason) if d.action == APPROVE else None
    return Decision(APPROVE, rule, HardConfirm(f"{card}\n{extra}" if extra else card), klass="send", sources=d.sources)


def _web_review(name: str, args: dict, d: Decision) -> Decision:
    """Background mode, Zuvo's own Chrome window: every send or submit is a card with the page and exact text, and
    a personal message must match the person on the page (same recipients check as the screen path)."""
    card = bgchrome.review(name, args)
    if not card:
        return d
    text = str(args.get("text", ""))
    if text and recipients.looks_personal(text):
        refusal, _who = recipients.check(text, bgchrome.page_window())
        if refusal:
            return Decision(DENY, "outreach.recipient", refusal=refusal, klass="send", sources=d.sources)
    extra = _keep(d.reason) if d.action == APPROVE else None
    rule = "web.duplicate" if "ALREADY SENT" in card else "web.send"
    return Decision(APPROVE, rule, HardConfirm(f"{card}\n{extra}" if extra else card), klass="send", sources=d.sources)


def _keep(reason: str | None) -> str | None:
    """The earlier approval text, minus the guard's generic "I read X during this request" (ours says more)."""
    if not reason or (str(reason).startswith("I read ") and "during this request" in str(reason)):
        return None
    return str(reason)


def _risky_shell(tool, args) -> bool:
    rule = getattr(tool, "confirm", None)
    if not rule:
        return True
    try:
        return bool(rule(args))
    except Exception:
        return True
