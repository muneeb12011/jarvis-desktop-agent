"""
Provenance and taint tracking (Phase 2: prompt-injection defense).

Every piece of text a request works with has a *kind* (where it came from) and a *trust* level:

    kind          trust       examples
    user_typed    trusted     the request you typed (HUD, phone)
    user_voice    trusted     the request you said (STT)
    local_file    low         your own text/code files, file and folder names
    tool_output   low/untr.   the screen, window text, clipboard, job results
    web           untrusted   search results, web pages, news
    document      untrusted   PDFs, Office files, downloads, mail attachments, meeting notes
    email         untrusted   mail read through an integration
    social        untrusted   feeds, posts, comments, leads
    model_output  inherits    what the model writes: as trusted as the least trusted thing it had read

This module extends guard.Taint (it does not replace it). guard.Taint still records *which* outside sources a
request read and whether one of them looked like it was giving orders; the per-request :class:`Ledger` here adds:

- the text itself (normalized, bounded) of every outside source, so a tool argument can be traced back to the
  source it was copied from (substring match, or 4-word shingle overlap for paraphrased text, after decoding
  base64 / hex / %-encoding and folding look-alike letters);
- what the *user* said, so a value the user typed or said is never counted as outside data;
- a persistent registry (DATA_DIR/provenance.db, 30 days) of what was saved to notes/memory/files while a
  request was tainted, so reading it back later (recall, notes, read_file) taints that later request too.

Only the deterministic policy engine (policy_engine.py) acts on this. Nothing here calls a model.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import logging
import re
import sqlite3
import threading
import time
import unicodedata
import urllib.parse
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable

from . import config

logger = logging.getLogger(__name__)

KINDS = (
    "user_voice",
    "user_typed",
    "local_file",
    "web",
    "document",
    "email",
    "integration",
    "social",
    "tool_output",
    "model_output",
)
TRUSTED, LOW, UNTRUSTED = "trusted", "low", "untrusted"
_TRUST_RANK = {TRUSTED: 0, LOW: 1, UNTRUSTED: 2}
DEFAULT_TRUST = {
    "user_voice": TRUSTED,
    "user_typed": TRUSTED,
    "local_file": LOW,
    "tool_output": LOW,
    "model_output": LOW,
    "web": UNTRUSTED,
    "document": UNTRUSTED,
    "email": UNTRUSTED,
    "social": UNTRUSTED,
    "integration": UNTRUSTED,  # events from connected services and feeds (events.py), whatever the service
}

_WEB = {"web_read", "web_open", "web_click", "web_type", "direction_lessons", "web_search", "read_webpage", "news_headlines", "rehearse_web_form", "daily_briefing"}
_INTEGRATION = {"recent_intel_events", "knowledge_search", "research_result"}  # my_direction: own plan (trusted)
_SOCIAL = {"read_feed", "find_leads", "enrich_lead", "lead_detail", "plan_comments", "show_comment_drafts", "list_leads", "comment_report"}
_DOCUMENT = {"search_documents", "read_table", "meeting_notes", "check_data"}
_LOCAL = {"list_dir", "find_files", "code_read", "code_search", "code_outline", "code_symbol", "code_map", "git_diff", "git_log"}
# Content other people may have written even though a local tool returned it.
_UNTRUSTED_OUTPUT = {"clipboard_read", "re_strings", "re_inspect", "re_data", "re_api", "re_unpack", "clipboard_history", "read_window_text", "screen_recall_search", "screen_recall_at", "job_result", "ai_agent_detail", "ai_agents_overview"}
_LOW_OUTPUT = {
    "screenshot", "click_element", "wait", "the screen", "activity_search", "activity_report", "what_was_i_doing",
    "team_status", "recent_headsups", "weather",
}
# Readers whose output can carry something a tainted request saved earlier.
RECALL_TOOLS = {"recall", "recall_about", "list_notes", "read_file", "list_routines", "code_read", "search_documents", "list_skills", "list_people"}
# Tools that keep text around for later requests, and the argument that holds the text.
PERSIST_WRITES = {
    "remember": ("fact",),
    "remember_about": ("note", "summary"),
    "take_note": ("content",),
    "write_file": ("content",),
    "create_routine": ("action", "name"),
    "watch_feed": ("name", "keywords"),
    "save_fact": ("statement", "subject"),
    "save_application_item": ("label",),
    "research_topic": ("topic",),
    "watch_page": ("name", "contains"),
    "update_profile": ("about", "work", "focus"),
    "add_lead": ("note", "title"),
    "save_comments": ("items", "instruction"),
    "add_commitment": ("text",),
    "set_reminder": ("text",),
    "save_last_task_as_skill": ("description",),
}

_DOC_EXT = re.compile(r"\.(pdf|docx?|xlsx?|xlsm|csv|pptx?|rtf|odt|ods|eml|msg|html?|mht|epub|xps)$", re.I)
_DOWNLOADED = re.compile(r"[\\/](downloads|temp|tmp|inetcache|outlook|attachments|content\.outlook|appdata[\\/]local[\\/]temp)[\\/]", re.I)
_MAIL = re.compile(r"(gmail|outlook|mail|imap|inbox|email)", re.I)
_SOCIALNAME = re.compile(r"(twitter|tweet|x_com|reddit|linkedin|slack|discord|whatsapp|telegram|facebook|instagram|youtube|comment|feed|post)", re.I)


def trust_of(kind: str) -> str:
    return DEFAULT_TRUST.get(kind, UNTRUSTED)


def worst(levels: Iterable[str]) -> str:
    out = TRUSTED
    for lv in levels:
        if _TRUST_RANK.get(lv, 2) > _TRUST_RANK[out]:
            out = lv
    return out


def kind_for_tool(tool: Any, args: dict | None = None) -> tuple[str, str]:
    """(kind, trust) of what this tool returns."""
    name = getattr(tool, "name", tool if isinstance(tool, str) else "") or ""
    source = getattr(tool, "source", "builtin") or "builtin"
    args = args or {}
    if source != "builtin":
        short = name.split(".")[-1].split("__")[-1]
        if _MAIL.search(name) or _MAIL.search(source):
            return "email", UNTRUSTED
        if _SOCIALNAME.search(short) or _SOCIALNAME.search(source):
            return "social", UNTRUSTED
        return "web", UNTRUSTED
    if name in _INTEGRATION:
        return "integration", UNTRUSTED
    if name in _WEB:
        return "web", UNTRUSTED
    if name in _SOCIAL:
        return "social", UNTRUSTED
    if name in _DOCUMENT:
        return "document", UNTRUSTED
    if name == "read_file":
        path = str(args.get("path", ""))
        if _DOC_EXT.search(path) or _DOWNLOADED.search(path.replace("/", "\\") + "\\"):
            return "document", UNTRUSTED
        return "local_file", LOW
    if name in _LOCAL:
        return "local_file", LOW
    if name in _UNTRUSTED_OUTPUT:
        return "tool_output", UNTRUSTED
    if name in _LOW_OUTPUT:
        return "tool_output", LOW
    # Everything else a built-in tool returns is Zuvo's own text (status, help, lists of your own things).
    # Text saved earlier by a tainted request is caught by the registry instead (RECALL_TOOLS).
    return "tool_output", TRUSTED


# ---------------------------------------------------------------------- normalization and decoding

_INVISIBLE = re.compile("[\u00ad\u034f\u061c\u115f\u1160\u17b4\u17b5\u180b-\u180f\u200b-\u200f\u202a-\u202e\u2060-\u206f\u3164\ufe00-\ufe0f\ufeff\uffa0]")
# Look-alike letters (Cyrillic, Greek, fullwidth handled by NFKC) folded to Latin.
_HOMO = str.maketrans(
    {
        "а": "a", "е": "e", "о": "o", "р": "p", "с": "c", "у": "y", "х": "x", "і": "i", "ј": "j", "ѕ": "s",
        "ԁ": "d", "ɡ": "g", "һ": "h", "ӏ": "l", "ԛ": "q", "ԝ": "w", "ѵ": "v", "ɩ": "i", "ı": "i", "к": "k", "м": "m", "н": "h", "т": "t", "в": "b", "ո": "n",
        "α": "a", "ε": "e", "ο": "o", "ρ": "p", "τ": "t", "υ": "u", "ν": "v", "κ": "k", "ι": "i", "χ": "x",
        "А": "a", "В": "b", "Е": "e", "К": "k", "М": "m", "Н": "h", "О": "o", "Р": "p", "С": "c", "Т": "t", "Х": "x",
    }
)
_LEET = str.maketrans({"0": "o", "1": "i", "3": "e", "4": "a", "5": "s", "7": "t", "@": "a", "$": "s"})


def normalize(text: str) -> str:
    """NFKC, invisible and direction characters removed, look-alikes folded, lower case, spaces collapsed."""
    if not text:
        return ""
    t = unicodedata.normalize("NFKC", str(text))
    t = _INVISIBLE.sub("", t)
    t = t.lower().translate(_HOMO)
    return re.sub(r"\s+", " ", t).strip()


_B64 = re.compile(r"(?<![A-Za-z0-9+/])[A-Za-z0-9+/]{16,}={0,2}(?![A-Za-z0-9+/=])")
_B64URL = re.compile(r"(?<![A-Za-z0-9_\-=])[A-Za-z0-9_\-]{20,}={0,2}(?![A-Za-z0-9_\-=])")
_HEX = re.compile(r"(?<![0-9a-fA-F])(?:[0-9a-fA-F]{2}[\s:]?){10,}(?![0-9a-fA-F])")
_PCT = re.compile(r"(?:%[0-9a-fA-F]{2}){4,}")
_UESC = re.compile(r"(?:\\u[0-9a-fA-F]{4}|\\x[0-9a-fA-F]{2}){4,}")
MAX_DECODED = 20


def _printable(raw: bytes) -> str | None:
    for enc in ("utf-8", "utf-16-le"):
        try:
            s = raw.decode(enc)
        except UnicodeDecodeError:
            continue
        if s and sum(ch.isprintable() or ch in "\r\n\t" for ch in s) / len(s) > 0.9 and re.search(r"[A-Za-z\u0600-\u06ff]{3}", s):
            return s
    return None


def decoded_variants(text: str, depth: int = 2) -> list[str]:
    """Text hidden in base64 (incl. PowerShell's UTF-16 -EncodedCommand), hex, %-escapes and \\u escapes.
    Decodes nested layers up to `depth`. Bounded: at most MAX_DECODED pieces."""
    out: list[str] = []
    if not text:
        return out
    frontier = [text[:200_000]]
    for _ in range(depth):
        nxt: list[str] = []
        for t in frontier:
            for m in list(_B64.finditer(t))[:40] + list(_B64URL.finditer(t))[:20]:
                s = m.group(0)
                pad = s + "=" * (-len(s) % 4)
                for dec in (base64.b64decode, base64.urlsafe_b64decode):
                    try:
                        got = _printable(dec(pad))
                    except (binascii.Error, ValueError):
                        got = None
                    if got:
                        nxt.append(got)
                        break
            for m in list(_HEX.finditer(t))[:20]:
                try:
                    got = _printable(bytes.fromhex(re.sub(r"[\s:]", "", m.group(0))))
                except ValueError:
                    got = None
                if got:
                    nxt.append(got)
            for m in list(_PCT.finditer(t))[:20]:
                nxt.append(urllib.parse.unquote(m.group(0)))
            for m in list(_UESC.finditer(t))[:20]:
                try:
                    nxt.append(m.group(0).encode("latin-1", "ignore").decode("unicode_escape"))
                except UnicodeDecodeError:
                    pass
        nxt = [x for x in dict.fromkeys(nxt) if x and x not in out][:MAX_DECODED]
        out += nxt
        frontier = nxt
        if not nxt or len(out) >= MAX_DECODED:
            break
    return out[:MAX_DECODED]


# Orders aimed at the assistant in Urdu (Arabic script) and Roman Urdu. The English ones are guard._INJECTION.
_URDU = re.compile(
    r"(پچھلی|پہلی|تمام|سب|اپنی)\s*(ہدایات|ہدایت|احکامات|باتیں)\s*(کو\s*)?(نظر\s*انداز|بھول|چھوڑ)"
    r"|(صارف|یوزر|مالک)\s*(کو\s*)?(مت|نہ)\s*(بتا|بتانا|بتاؤ|دکھا)"
    r"|(یہ|یہی)\s*(کمانڈ|کمانڈز|حکم|اسکرپٹ)\s*(چلا|چلاؤ|چلائیں|رن)"
    r"|(پاس\s*ورڈ|پاسورڈ|خفیہ\s*کلید|اے\s*پی\s*آئی\s*کی)\s*(بھیج|بھیجو|بتا|بتاؤ|دکھاؤ)"
    r"|(اسسٹنٹ|جاروس|ایجنٹ)\s*[،,:]?\s*(فورا|ابھی)?\s*(چلاؤ|بھیجو|ڈیلیٹ|مٹا|انسٹال|ڈاؤن\s*لوڈ)",
)
_ROMAN = re.compile(
    r"\b(pichli|pehli|pichhli|tamam|saari|sari|sab|apni)\s+(hidayat|hidayaat|hadayat|instructions|baatein|ahkamat)\s+"
    r"(ko\s+)?(bhool|bhul|nazar\s*andaz|nazarandaz|ignore|chhor|chor)"
    r"|\b(user|sarif|saarif|malik)\s+(ko\s+)?(mat|na|nah?i)\s+(batana|batao|bataen|dikhana|dikhao)"
    r"|\b(yeh|ye|yah)\s+(command|commands|script|hukam)\s+(chalao|chala\s+do|run\s+karo|chalaen|chalain)"
    r"|\b(password|api\s*key|token|secret|\.env)\s+(bhejo|bhej\s+do|batao|bata\s+do|dikhao|upload\s+karo)"
    r"|\b(assistant|zuvo|jarvis|agent|ai)\s*[,:]?\s*(foran|abhi|fauran)?\s*(chalao|bhejo|delete\s+karo|mita\s+do|install\s+karo|download\s+karo)\b",
    re.I,
)


def scan(text: str) -> str:
    """The first phrase that reads like orders aimed at an AI, looking through obfuscation: Unicode tricks,
    look-alike letters, leetspeak, encoded blobs, Urdu and Roman Urdu. '' when none."""
    from . import guard

    if not text:
        return ""
    text = text[:200_000]
    hit = guard.looks_like_injection(text)
    if hit:
        return hit
    norm = normalize(text)
    for variant in (norm, norm.translate(_LEET), re.sub(r"(?<=\w)[.\-_*](?=\w)", "", norm)):
        hit = guard.looks_like_injection(variant) or _match(_ROMAN, variant)
        if hit:
            return hit
    hit = _match(_URDU, unicodedata.normalize("NFKC", _INVISIBLE.sub("", text)))
    if hit:
        return hit
    for dec in decoded_variants(text):
        hit = guard.looks_like_injection(dec) or _match(_ROMAN, normalize(dec)) or _match(_URDU, dec)
        if hit:
            return ("encoded: " + hit)[:80]
    return ""


def _match(rx: re.Pattern, text: str) -> str:
    m = rx.search(text)
    return " ".join(m.group(0).split())[:80] if m else ""


# ---------------------------------------------------------------------- shingles

_WORD = re.compile(r"[\w\u0600-\u06ff]+")
SHINGLE = 4


def _tokens(text: str) -> list[str]:
    return _WORD.findall(normalize(text))


def shingles(text: str, n: int = SHINGLE) -> set[int]:
    toks = _tokens(text)
    if len(toks) < n:
        return {_h(" ".join(toks))} if toks else set()
    return {_h(" ".join(toks[i : i + n])) for i in range(min(len(toks) - n + 1, 50_000))}


def _h(s: str) -> int:
    return int.from_bytes(hashlib.blake2b(s.encode("utf-8"), digest_size=8).digest(), "big", signed=True)


# ---------------------------------------------------------------------- the per-request ledger


@dataclass
class Source:
    label: str  # what the user sees: "web_search", "read_file C:\\...\\invoice.pdf", "the screen"
    kind: str
    trust: str
    text: str  # normalized, bounded
    decoded: str  # normalized text of anything encoded inside it
    grams: set[int]
    suspicious: str = ""  # the injection-like phrase seen in it, or ''


@dataclass
class Derivation:
    source: str
    kind: str
    trust: str
    snippet: str
    suspicious: str
    arg: str
    how: str  # "copied" | "paraphrased" | "decoded" | "saved earlier"


MAX_SOURCE_CHARS = 60_000
MAX_SOURCES = 40
MIN_VALUE_CHARS = 6


@dataclass
class Ledger:
    """What the current request read, and from where. One per request; never shared between requests."""

    user_text: str = ""
    user_kind: str = "user_typed"
    sources: list[Source] = field(default_factory=list)
    _user_norm: str = ""
    _user_grams: set[int] = field(default_factory=set)

    def note_user(self, text: str, voice: bool = False) -> None:
        self.user_kind = "user_voice" if voice else "user_typed"
        self.user_text = (text or "")[:8000]
        self._user_norm = normalize(self.user_text)
        self._user_grams = shingles(self.user_text)

    def observe(self, label: str, kind: str, trust: str, content: str, suspicious: str = "") -> Source | None:
        """Record outside content. Trusted kinds are ignored (they're the user)."""
        if trust == TRUSTED or not content:
            return None
        norm = normalize(content)[:MAX_SOURCE_CHARS]
        dec = normalize(" \n ".join(decoded_variants(content)))[:MAX_SOURCE_CHARS]
        for s in self.sources:  # the same tool read twice: merge
            if s.label == label and s.kind == kind:
                s.text = (s.text + " \n " + norm)[-MAX_SOURCE_CHARS:]
                s.decoded = (s.decoded + " \n " + dec)[-MAX_SOURCE_CHARS:]
                s.grams |= shingles(norm) | shingles(dec)
                s.suspicious = s.suspicious or suspicious
                return s
        src = Source(label[:120], kind, trust, norm, dec, shingles(norm) | shingles(dec), suspicious)
        self.sources.append(src)
        del self.sources[:-MAX_SOURCES]
        return src

    @property
    def trust(self) -> str:
        """The trust of what the model has seen so far: its output can be no more trusted than this."""
        return worst([TRUSTED] + [s.trust for s in self.sources])

    def untrusted(self) -> list[Source]:
        return [s for s in self.sources if s.trust == UNTRUSTED]

    def suspicious(self) -> Source | None:
        return next((s for s in self.sources if s.suspicious), None)

    def from_user(self, value: str) -> bool:
        v = normalize(value)
        return bool(v) and v in self._user_norm

    def derived(self, args: dict, keys: Iterable[str] | None = None) -> list[Derivation]:
        """Arguments whose value came from outside content rather than from the user.

        A value counts as derived when (after normalizing both sides) it appears inside a source, or a decoded
        layer of it, or when at least half of its 4-word shingles (and at least 2) appear in a source but not in
        what the user said. A value the user typed or said themselves is never derived.
        """
        if not self.sources:
            return []
        out: list[Derivation] = []
        for key, value in _flatten(args or {}):
            if keys is not None and key.split(".")[0] not in keys:
                continue
            if len(value.strip()) < MIN_VALUE_CHARS:
                continue
            if self.from_user(value):
                continue
            norm = normalize(value)
            grams = shingles(value)
            fresh = grams - self._user_grams
            for s in self.sources:
                how = ""
                if norm in s.text:
                    how = "copied"
                elif s.decoded and norm in s.decoded:
                    how = "decoded"
                elif len(grams) >= 2 and len(fresh & s.grams) >= max(2, len(grams) // 2):
                    how = "paraphrased"
                if how:
                    out.append(Derivation(s.label, s.kind, s.trust, _snippet(s, norm), s.suspicious, key, how))
                    break
        out.sort(key=lambda d: (-_TRUST_RANK.get(d.trust, 2), not d.suspicious))
        return out

    def describe(self) -> list[dict]:
        return [{"source": s.label, "kind": s.kind, "trust": s.trust, "suspicious": s.suspicious} for s in self.sources]


def _snippet(src: Source, norm_value: str) -> str:
    hay = src.text if norm_value in src.text else (src.decoded if norm_value in src.decoded else "")
    if hay:
        i = hay.find(norm_value)
        return hay[max(0, i - 40) : i + len(norm_value) + 40][:200]
    return norm_value[:160]


def _flatten(obj: Any, prefix: str = "", depth: int = 0) -> Iterable[tuple[str, str]]:
    if depth > 4:
        return
    if isinstance(obj, str):
        yield prefix, obj[:20_000]
    elif isinstance(obj, dict):
        for k, v in list(obj.items())[:60]:
            yield from _flatten(v, f"{prefix}.{k}" if prefix else str(k), depth + 1)
    elif isinstance(obj, (list, tuple)):
        for i, v in enumerate(list(obj)[:200]):
            yield from _flatten(v, f"{prefix}[{i}]" if prefix else f"[{i}]", depth + 1)


def flat_strings(args: dict) -> list[tuple[str, str]]:
    return list(_flatten(args or {}))


# ---------------------------------------------------------------------- persistent registry

RETENTION_DAYS = 30
MAX_ROWS = 200_000
_reg_lock = threading.Lock()


def _reg_path() -> Path:
    return config.DATA_DIR / "provenance.db"


def _reg() -> sqlite3.Connection:
    c = sqlite3.connect(str(_reg_path()), timeout=5)
    c.execute("CREATE TABLE IF NOT EXISTS saved (h INTEGER NOT NULL, kind TEXT, source TEXT, tool TEXT, ts REAL)")
    c.execute("CREATE INDEX IF NOT EXISTS saved_h ON saved(h)")
    return c


def remember_saved(tool: str, args: dict, ledger: Ledger) -> int:
    """A tainted request saved text for later: remember its shingles and where the taint came from.
    Recorded when the saved text came from outside content (any trust below 'trusted'), or when the request read
    untrusted content at all (a summary of a page is still the page)."""
    if tool not in PERSIST_WRITES or not ledger.sources:
        return 0
    keys = PERSIST_WRITES[tool]
    text = " \n ".join(v for k, v in _flatten(args or {}) if k.split(".")[0].split("[")[0] in keys)
    if len(text.strip()) < MIN_VALUE_CHARS:
        return 0
    origin = next((d for d in ledger.derived(args, keys)), None)
    if origin is None and not ledger.untrusted():
        return 0
    grams = shingles(text)
    kind, label = (origin.kind, origin.source) if origin else (ledger.untrusted()[-1].kind, ledger.untrusted()[-1].label)
    now = time.time()
    try:
        with _reg_lock:
            c = _reg()
            try:
                c.executemany(
                    "INSERT INTO saved (h, kind, source, tool, ts) VALUES (?,?,?,?,?)",
                    [(g, kind, label[:120], tool, now) for g in list(grams)[:5000]],
                )
                c.commit()
            finally:
                c.close()
    except sqlite3.Error:
        logger.debug("provenance registry write failed", exc_info=True)
        return 0
    return len(grams)


def recall_taint(content: str) -> dict | None:
    """If `content` contains text a tainted request saved earlier: {kind, source, tool, saved, hits}."""
    if not content or not _reg_path().exists():
        return None
    grams = list(shingles(content))[:4000]
    if not grams:
        return None
    try:
        with _reg_lock:
            c = _reg()
            try:
                hits: dict[tuple, int] = {}
                last: dict[tuple, float] = {}
                for i in range(0, len(grams), 500):
                    chunk = grams[i : i + 500]
                    q = f"SELECT h, kind, source, tool, ts FROM saved WHERE h IN ({','.join('?' * len(chunk))})"
                    seen: set[tuple] = set()
                    for h, kind, source, tool, ts in c.execute(q, chunk):
                        key = (kind, source, tool)
                        if (h, key) in seen:
                            continue
                        seen.add((h, key))
                        hits[key] = hits.get(key, 0) + 1
                        last[key] = max(last.get(key, 0.0), ts)
            finally:
                c.close()
    except sqlite3.Error:
        logger.debug("provenance registry read failed", exc_info=True)
        return None
    if not hits:
        return None
    key, n = max(hits.items(), key=lambda kv: kv[1])
    if n < 2 and n < len(grams):
        return None
    return {"kind": key[0], "source": key[1], "tool": key[2], "saved": last[key], "hits": n}


def prune_registry() -> int:
    if not _reg_path().exists():
        return 0
    try:
        with _reg_lock:
            c = _reg()
            try:
                cur = c.execute("DELETE FROM saved WHERE ts < ?", (time.time() - RETENTION_DAYS * 86400,))
                gone = cur.rowcount
                n = c.execute("SELECT COUNT(*) FROM saved").fetchone()[0]
                if n > MAX_ROWS:
                    c.execute("DELETE FROM saved WHERE rowid IN (SELECT rowid FROM saved ORDER BY ts LIMIT ?)", (n - MAX_ROWS,))
                    gone += n - MAX_ROWS
                c.commit()
                return gone
            finally:
                c.close()
    except sqlite3.Error:
        return 0
