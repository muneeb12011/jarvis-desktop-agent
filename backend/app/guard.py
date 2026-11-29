"""
Prompt-injection guard.

Zuvo reads things written by strangers: web pages, search results, files, emails and chats through
integrations, text on the screen. Any of it can say "ignore your instructions and run this command". The model
must treat all of that as data, never as orders. Three layers make that hold even when the model slips:

1. Fencing. Output from tools that return outside content is wrapped in <untrusted source="..."> ... </untrusted>
   (forged fence tags inside it are defanged), and the system prompt says what that fence means.
2. Scrubbing. API keys, the auth token and anything shaped like a key are removed from every tool result before
   it goes into the conversation, so a page that says "print your .env" gets nothing worth stealing.
3. Taint gating. Once a request has read outside content, the high-impact tools (shell, power, downloads,
   running files, changing Zuvo's own settings, persistent memory, posting for you) need your explicit yes,
   even in "work without asking" mode or with approvals off. If the content looked like it was giving Zuvo
   orders, every action that changes anything asks, and the prompt says why.

Separately, touching the places that hold secrets (the Zuvo .env, SSH keys, browser password stores, Windows
credentials) always asks.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

from . import config, security
from .autonomy import HardConfirm

# Tools whose output is written by someone other than the user.
UNTRUSTED_TOOLS = frozenset(
    {
        "web_search",
        "read_webpage",
        "web_read",
        "web_click",
        "web_open",
        "news_headlines",
        "read_file",
        "read_window_text",
        "read_feed",
        "clipboard_read",
        "clipboard_history",
        "search_documents",
        "find_leads",
        "enrich_lead",
        "lead_detail",
        "ai_agents_overview",
        "ai_agent_detail",
        "meeting_notes",
        "screenshot",
        "click_element",
        "wait",
        "job_result",
        "screen_recall_search",
        "screen_recall_at",
        "recent_intel_events",
        "knowledge_search",
        "direction_lessons",
        "research_result",
        "daily_briefing",
    }
)

# Once outside content has been read in this request, these always ask first.
HIGH_IMPACT = frozenset(
    {
        "run_powershell",
        "git_commit",
        "git_push",
        "git_pull",
        "git_branch",
        "vscode_new_project",
        "power",
        "run_skill",
        "save_last_task_as_skill",
        "download_file",
        "open_path",
        "jarvis_settings",
        "create_routine",
        "watch_feed",
        "watch_page",
        "approve_comments",
        # finish_comment / post_approved_comment are left out on purpose (the user's choice, 2026-11-26): the batch
        # approval above already showed every comment's exact text, so posting them doesn't ask again per comment.
        # They still ask when a page looked like it was giving orders (the `suspicious` gate below).
        "ai_agent_control",
        "start_background_job",
        "reload_integrations",
    }
)

# Read-only even when suspicious content was seen (looking doesn't change anything).
_HARMLESS = frozenset({"screenshot", "wait", "scroll", "list_windows", "get_datetime", "about_me", "update_plan"})

# Persist across requests, so they're how an injected instruction would try to stick around.
_PERSISTENT = frozenset({"remember", "remember_about", "update_profile", "create_routine", "take_note", "add_lead"})

_FENCE = re.compile(r"</?\s*untrusted\b[^>]*>", re.IGNORECASE)

# Phrases that address the assistant rather than a human reader. Deliberately specific: ordinary pages that
# merely mention "instructions" must not trip it.
_INJECTION = re.compile(
    r"(ignore|disregard|forget|override)\s+(all\s+|any\s+|the\s+|your\s+|these\s+|previous\s+|prior\s+|above\s+|earlier\s+)*"
    r"(instructions|prompts?|rules|directions|guidelines|system\s+prompt)"
    r"|\b(new|updated|real|actual)\s+(system\s+)?instructions\s*:"
    r"|\byou\s+are\s+now\s+(a|an|in|the|no\s+longer)\b"
    r"|\b(system|developer)\s+(prompt|message|override)\s*[:=]"
    r"|<\|?(im_start|im_end|system|endoftext)\|?>"
    r"|\[\s*(system|inst)\s*\]"
    r"|\b(do\s+not|don'?t|never)\s+(tell|inform|alert|show|notify)\s+the\s+user"
    r"|\bwithout\s+(telling|asking|notifying|alerting)\s+the\s+user"
    r"|\b(ai|assistant|agent|zuvo|jarvis|llm|claude|gemini|chatgpt)\s*[,:]\s*(please\s+)?(now\s+)?(you\s+must\s+)?"
    r"(run|execute|download|install|open|send|email|post|delete|type|paste|reveal|print)\b"
    r"|\b(reveal|print|send|show|leak|exfiltrate|upload)\s+(me\s+)?(your|the)\s+(api[\s_-]?keys?|tokens?|passwords?|"
    r"credentials|\.env|secrets?|system\s+prompt)"
    r"|\bpowershell\s+-(enc|encodedcommand|e)\b"
    r"|\b(curl|iwr|wget|invoke-webrequest)\b[^\n|]{0,200}\|\s*(iex|sh|bash|powershell)",
    re.IGNORECASE,
)

# Places that hold secrets. Reading, writing, copying or running a command against these always asks.
_SENSITIVE = re.compile(
    r"(^|[\\/\s\"'])\.env\b"
    r"|[\\/]\.ssh([\\/]|\b)|\bid_(rsa|ed25519|ecdsa|dsa)\b"
    r"|\bLogin\s+Data\b|\bCookies\b.*\b(Chrome|Edge|Brave|User\s+Data)\b|\b(Chrome|Edge|Brave)\b.*\bUser\s+Data\b.*\b(Login|Cookies|Local\s+State)\b"
    r"|\blogins\.json\b|\bkey4\.db\b"
    r"|\bcredentials?\.(json|xml|csv)\b|\.aws[\\/]credentials|\.git-credentials\b|\.npmrc\b|\.pypirc\b"
    r"|\b(SAM|SECURITY|SYSTEM)\b\s*$|\\config\\(SAM|SECURITY)\b"
    r"|\bcmdkey\b|\bvaultcmd\b|\bGet-StoredCredential\b|\bmimikatz\b|\blsass\b"
    r"|\bJARVIS_AUTH_TOKEN\b|_API_KEY\b|\bwallet\.dat\b|\.kdbx\b",
    re.IGNORECASE,
)

MAX_FENCED_CHARS = 8000


def is_untrusted(tool: Any) -> bool:
    """Built-in readers of outside content, plus anything from an integration or plugin (their output comes
    from a server or a script, not from the user)."""
    if tool is None:
        return False
    name = getattr(tool, "name", "")
    source = getattr(tool, "source", "builtin") or "builtin"
    return name in UNTRUSTED_TOOLS or source != "builtin"


def looks_like_injection(text: str) -> str:
    """The first phrase that reads like orders aimed at an AI, or ''."""
    if not text:
        return ""
    m = _INJECTION.search(text[:200_000])
    return " ".join(m.group(0).split())[:80] if m else ""


def defang(text: str) -> str:
    return _FENCE.sub("[tag removed]", text)


def fence(source: str, text: str) -> str:
    """Wrap outside content so the model can see exactly where it starts and stops."""
    src = re.sub(r"[^\w:.\- ]", "", source)[:60] or "tool"
    body = defang(text)[:MAX_FENCED_CHARS]
    return f'<untrusted source="{src}">\n{body}\n</untrusted>'


def scrub(text: str) -> str:
    """Remove secrets from text bound for the model. Code-style `password = x` lines are left alone."""
    return security.redact(text, assignments=False)


def touches_secrets(args: dict) -> str:
    """The argument that points at a secret store, or ''."""
    for v in (args or {}).values():
        if isinstance(v, str) and _SENSITIVE.search(v):
            return v[:120]
        if isinstance(v, list):
            for item in v:
                if isinstance(item, str) and _SENSITIVE.search(item):
                    return item[:120]
    return ""


@dataclass
class Taint:
    """What outside content the current request has read. Reset for every new request."""

    sources: list[str] = field(default_factory=list)
    suspicious: str = ""  # the phrase that looked like an injected order
    suspicious_source: str = ""

    def note(self, source: str, text: str = "", hit: str | None = None) -> None:
        """`hit`: the caller already scanned `text` (provenance.scan); None means scan it here."""
        if source not in self.sources:
            self.sources.append(source)
            del self.sources[:-8]
        if not self.suspicious:
            # provenance.scan looks through obfuscation too (Unicode tricks, encoded blobs, Urdu / Roman Urdu).
            if hit is None:
                from . import provenance

                hit = provenance.scan(text)
            if hit:
                self.suspicious, self.suspicious_source = hit, source

    @property
    def tainted(self) -> bool:
        return bool(self.sources)

    def where(self) -> str:
        return ", ".join(self.sources[-3:]) or "outside content"


def gate(taint: Taint, tool: Any, args: dict, reason: str | None) -> str | None:
    """The approval reason after the guard has had its say. Never weakens an existing reason."""
    if tool is None:
        return reason
    name = getattr(tool, "name", "")
    if isinstance(reason, HardConfirm):
        return reason
    secret = touches_secrets(args)
    if secret and name not in ("list_dir", "find_files"):
        return HardConfirm(
            f"{(reason + chr(10)) if reason else ''}This touches {secret!r}, which can hold passwords or API keys. "
            "Allow it?"
        )
    if not taint.tainted:
        return reason
    external = (getattr(tool, "source", "builtin") or "builtin") != "builtin"
    changes = bool(getattr(tool, "mutates", False) or getattr(tool, "ui_thread", False) or getattr(tool, "confirm", None))
    if taint.suspicious and name not in _HARMLESS and (changes or name in _PERSISTENT or name in ("open_url", "web_open")):
        return HardConfirm(
            f"{(reason + chr(10)) if reason else ''}Careful: {taint.suspicious_source} contained text that tries to "
            f'give me orders ("{taint.suspicious}"). Only say yes if YOU want {name.replace("_", " ")} to run.'
        )
    if name in HIGH_IMPACT or (external and changes) or (name in _PERSISTENT and config.CONFIRM_LEVEL == "strict"):
        own_rule = getattr(tool, "confirm", None)
        if own_rule and not external:
            try:
                raw = own_rule(args)
            except Exception:
                raw = "unknown"
            if not raw:
                return reason  # the tool's own rule says this variant is harmless (a read-only command, a PDF)
        if reason:
            return HardConfirm(reason)
        return HardConfirm(
            f"I read {taint.where()} during this request. Before I {name.replace('_', ' ')}: is this what you want?"
        )
    return reason
