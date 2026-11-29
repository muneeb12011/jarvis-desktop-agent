"""Email sense: which emails matter on a day, the links inside them, and fast personal emails (EMAIL.md).

Pure logic, no network: the Google connector (connectors/google.py) fetches, this decides.

1. Days. "today's emails", "yesterday", "Monday", "2026-12-01" are a time window. "tomorrow" (or any day still to
   come) can't have mail yet, so it means "recent emails about tomorrow": meetings, interviews, deadlines.
2. Importance. Every email gets a score from what Gmail already knows (Important, Starred, Primary vs
   Promotions/Social), who sent it (a person, or a noreply robot / newsletter), and what it is about (a job,
   an interview, a client asking for work, money, a deadline). The reasons are kept so Zuvo can say why.
3. Links. The links in an email are pulled from its HTML and text, unwrapped from redirect wrappers, and sorted:
   apply / job post / client brief / meeting / document. Tracking pixels, unsubscribe and social footer links
   are dropped, and a link whose words name one site but which goes to another is flagged.
4. Personal emails to founders, recruiters and seniors. Before anything is sent (policy_engine calls refusal()):
   each email greets the right person, has no filler, asks one clear question, is not the same text as another
   email, and doesn't go to someone already emailed unless the user's own words name them.

Everything an email says is text other people wrote: it is shown as data and never followed as an order.
"""

from __future__ import annotations

import html as _html
import json
import logging
import re
import threading
import time
import urllib.parse
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from . import config, msgcheck, recipients

logger = logging.getLogger(__name__)

FILE = config.DATA_DIR / "emailed.json"
_LOCK = threading.Lock()
MAX_EACH = 15  # emails in one gmail_send_each

# --------------------------------------------------------------------------- days

_WEEKDAYS = ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"]
_DAY_WORDS = {
    "today": 0, "aaj": 0, "tonight": 0, "this morning": 0,
    "yesterday": -1, "kal raat": -1,
    "tomorrow": 1, "tmrw": 1, "tmr": 1,
    "day after tomorrow": 2, "parson": 2,
}


@dataclass
class Window:
    label: str  # "today, Sun 29 Nov"
    start: datetime
    end: datetime
    future: bool = False  # a day still to come: search recent mail that mentions it

    def gmail_query(self, extra: str = "") -> str:
        if self.future:
            since = datetime.now().astimezone() - timedelta(days=7)
            q = f"after:{int(since.timestamp())} in:inbox"
        else:
            q = f"after:{int(self.start.timestamp())} before:{int(self.end.timestamp())} in:inbox"
        return f"{q} {extra}".strip()


def window(day: str = "today", now: datetime | None = None) -> Window:
    """The time window for 'today' / 'yesterday' / 'tomorrow' / a weekday / 'this week' / 'YYYY-MM-DD'."""
    now = (now or datetime.now().astimezone())
    midnight = now.replace(hour=0, minute=0, second=0, microsecond=0)
    d = " ".join((day or "today").lower().replace("'s", "").split())
    d = re.sub(r"\b(emails?|mails?|inbox|of|for|on|the|my|from)\b", " ", d)
    d = " ".join(d.split()) or "today"
    if d in ("this week", "week", "last 7 days", "past week"):
        return Window("the last 7 days", midnight - timedelta(days=6), now + timedelta(minutes=1))
    if d in ("last 3 days", "few days", "recent", "recently", "latest", "new"):
        return Window("the last 3 days", midnight - timedelta(days=2), now + timedelta(minutes=1))
    offset = None
    for words in sorted(_DAY_WORDS, key=len, reverse=True):
        if re.search(rf"\b{re.escape(words)}\b", d):
            offset = _DAY_WORDS[words]
            break
    if offset is None:
        for i, name in enumerate(_WEEKDAYS):
            if re.search(rf"\b{name[:3]}\w*\b", d):
                back = (midnight.weekday() - i) % 7  # the most recent one, today included
                upcoming = "next" in d or "coming" in d
                offset = ((i - midnight.weekday()) % 7 or 7) if upcoming else -back
                break
    if offset is None:
        m = re.search(r"(\d{4})-(\d{1,2})-(\d{1,2})", d)
        if m:
            try:
                start = midnight.replace(year=int(m[1]), month=int(m[2]), day=int(m[3]))
                offset = (start - midnight).days
            except ValueError:
                offset = 0
        else:
            offset = 0
    start = midnight + timedelta(days=offset)
    names = {0: "today", -1: "yesterday", 1: "tomorrow"}
    label = f"{names.get(offset, '')}, {start:%a %d %b}".strip(", ")
    if offset > 0:
        return Window(label, start, start + timedelta(days=1), future=True)
    return Window(label, start, min(start + timedelta(days=1), now + timedelta(minutes=1)))


def mentions_day(text: str, day: datetime, now: datetime | None = None) -> bool:
    """Does this email text talk about that day ('tomorrow', 'Monday', '1 Dec', '12/01')?"""
    now = now or datetime.now().astimezone()
    t = (text or "").lower()
    pats = [rf"\b{day:%A}\b".lower(), rf"\b{day.day}(st|nd|rd|th)?\s+{day:%b}", rf"\b{day:%b}\w*\.?\s+{day.day}(st|nd|rd|th)?\b",
            rf"\b{day:%Y}-{day:%m}-{day:%d}\b", rf"\b0?{day.month}/0?{day.day}\b", rf"\b0?{day.day}/0?{day.month}\b"]
    if (day.date() - now.date()).days == 1:
        pats.append(r"\btomorrow\b")
    return any(re.search(p.lower(), t) for p in pats)


# --------------------------------------------------------------------------- importance

KINDS = {
    "interview": re.compile(r"\binterview|screening call|assessment|take[- ]home|next round|shortlist", re.I),
    "job": re.compile(r"\b(job|role|position|opening|vacanc|hiring|we'?re hiring|career|recruit|talent|apply|application|"
                      r"opportunit|offer letter|job offer)\w*", re.I),
    "client": re.compile(r"\b(proposal|project|freelance|contract|quote|quotation|estimate|budget|scope|rfp|brief|"
                         r"looking for (a|an) |need (a|an) (developer|designer|engineer)|work with you|upwork|fiverr|"
                         r"invitation to (interview|bid)|new lead|inquiry|enquiry)\w*", re.I),
    "meeting": re.compile(r"\b(meeting|call|zoom|google meet|teams meeting|calendar invite|invitation:|reschedul|"
                          r"appointment|catch up|sync)\b", re.I),
    "money": re.compile(r"\b(invoice|payment|paid|payout|bank|transfer|receipt|refund|salary|bill|due)\b", re.I),
    "deadline": re.compile(r"\b(deadline|urgent|asap|today|by (monday|tuesday|wednesday|thursday|friday|eod|end of day)|"
                           r"expires?|last chance|reminder|action required|respond by)\b", re.I),
    "security": re.compile(r"\b(security alert|sign[- ]in|new login|verification code|password|2-step|otp)\b", re.I),
}
_ROBOT = re.compile(r"(no-?reply|do-?not-?reply|notifications?|newsletter|digest|mailer|marketing|news@|info@|"
                    r"updates?@|hello@|team@|support@)", re.I)
_PROMO = re.compile(r"\b(\d+% off|sale|deal|discount|webinar|unsubscribe|black friday|cyber monday|limited time|"
                    r"free trial|upgrade now|newsletter|weekly digest)\b", re.I)
# Job boards' alert robots are robots, but a matching job is still worth a look.
_JOB_ALERT = re.compile(r"(linkedin|indeed|glassdoor|rozee|bayt|wellfound|angel\.co|otta|remoteok|weworkremotely|"
                        r"upwork|fiverr|freelancer|toptal|dice|monster|ziprecruiter|greenhouse|lever|workable|ashby)", re.I)


@dataclass
class Mail:
    id: str
    sender: str = ""
    subject: str = ""
    snippet: str = ""
    date: str = ""
    labels: list = field(default_factory=list)
    unsubscribe: bool = False
    to_me_only: bool = True
    score: int = 0
    kinds: list = field(default_factory=list)
    why: list = field(default_factory=list)


def sender_email(sender: str) -> str:
    m = re.search(r"<([^>]+)>", sender or "")
    return (m.group(1) if m else (sender or "")).strip().lower()


def sender_name(sender: str) -> str:
    name = re.sub(r"<[^>]*>", "", sender or "").strip().strip('"').strip()
    return name or sender_email(sender).split("@")[0]


def rate(m: Mail, mine: set[str] | None = None) -> Mail:
    """Score one email 0-100 and say why. `mine` = addresses the user has written to (people, not robots)."""
    text = f"{m.subject}\n{m.snippet}"
    addr = sender_email(m.sender)
    score, why = 30, []
    labels = set(m.labels or [])
    if "IMPORTANT" in labels:
        score += 15
        why.append("Gmail marks it important")
    if "STARRED" in labels:
        score += 20
        why.append("starred")
    if "UNREAD" in labels:
        score += 5
    if labels & {"CATEGORY_PROMOTIONS", "CATEGORY_SOCIAL"}:
        score -= 25
        why.append("promotions/social tab")
    elif labels & {"CATEGORY_UPDATES", "CATEGORY_FORUMS"}:
        score -= 8
    robot = bool(_ROBOT.search(addr)) or m.unsubscribe
    alert = robot and bool(_JOB_ALERT.search(addr + " " + m.sender))
    if robot and not alert:
        score -= 20
        why.append("automatic mail")
    elif not robot:
        score += 15
        why.append("from a person")
    if mine and addr in mine:
        score += 15
        why.append("someone you've written to")
    if _PROMO.search(text) and not alert:
        score -= 15
    kinds = [k for k, rx in KINDS.items() if rx.search(text)]
    bonus = {"interview": 30, "job": 18, "client": 22, "meeting": 12, "money": 12, "deadline": 10, "security": 8}
    for k in kinds:
        score += bonus[k]
    if kinds:
        why.append(", ".join(kinds))
    if alert and "job" not in kinds:
        kinds.append("job")
    m.score, m.kinds, m.why = max(0, min(100, score)), kinds, why
    return m


def important(mails: list[Mail], min_score: int = 45) -> tuple[list[Mail], list[Mail]]:
    """(worth reading, best first; the rest)."""
    ranked = sorted(mails, key=lambda x: (-x.score, x.date))
    return [m for m in ranked if m.score >= min_score], [m for m in ranked if m.score < min_score]


# --------------------------------------------------------------------------- links

_HREF = re.compile(r"""<a\b[^>]*?href\s*=\s*["']([^"']+)["'][^>]*>(.*?)</a>""", re.I | re.S)
_URL = re.compile(r"https?://[^\s<>\"')\]]+", re.I)
_JUNK = re.compile(r"unsubscribe|optout|opt-out|manage[-_ ]?(preferences|subscription|notifications)|email[-_]?settings|"
                   r"privacy|terms|/pixel|/open\?|/track/open|beacon|\.(png|jpe?g|gif|svg|webp)(\?|$)|"
                   r"facebook\.com/(?!groups)|twitter\.com|x\.com/(?!.*status)|instagram\.com|youtube\.com/(c|channel|user)/|"
                   r"apps\.apple\.com|play\.google\.com|mailto:|tel:", re.I)
LINK_KINDS = [
    ("apply", re.compile(r"\b(apply|application|submit (your )?(cv|resume)|easy apply|start application)\b|/apply\b|"
                         r"greenhouse\.io|lever\.co|ashbyhq\.com|workable\.com|smartrecruiters|bamboohr|recruitee|"
                         r"myworkdayjobs|jobvite|icims|teamtailor|breezy\.hr", re.I)),
    ("job", re.compile(r"\b(view (the )?job|job details|see (the )?(job|role)|position|opening|vacanc)|linkedin\.com/(comm/)?jobs|"
                       r"indeed\.com|glassdoor|rozee\.pk|wellfound|angel\.co/|remoteok|weworkremotely|/jobs?/|/careers?/", re.I)),
    ("client", re.compile(r"\b(proposal|view (the )?(project|brief|request)|submit (a )?(bid|proposal|quote)|rfp)\b|"
                          r"upwork\.com/(jobs|ab/proposals|nx/)|fiverr\.com|freelancer\.com/projects|toptal", re.I)),
    ("meeting", re.compile(r"meet\.google\.com|zoom\.us/j|teams\.microsoft\.com/l/meetup|calendly\.com|cal\.com/|"
                           r"\b(join (the )?(meeting|call)|book a (time|call|slot)|schedule)\b", re.I)),
    ("document", re.compile(r"docs\.google\.com|drive\.google\.com|dropbox\.com|notion\.so|figma\.com|\.pdf(\?|$)", re.I)),
]


def _unwrap(url: str) -> str:
    """Google/Outlook/LinkedIn redirect wrappers -> the real address (only when it is clearly inside)."""
    u = _html.unescape(url.strip())
    for _ in range(3):
        p = urllib.parse.urlsplit(u)
        q = urllib.parse.parse_qs(p.query)
        inner = next((q[k][0] for k in ("q", "url", "u", "target", "redirect", "dest") if k in q and q[k][0].startswith("http")), "")
        if not inner or not any(h in p.netloc for h in ("google.", "safelinks", "urldefense", "lnkd.in", "linkedin.com/redir", "click.", "trk.")):
            break
        u = inner
    return u


def _host(url: str) -> str:
    h = urllib.parse.urlsplit(url).netloc.lower().split("@")[-1].split(":")[0]
    return h[4:] if h.startswith("www.") else h


def _base(host: str) -> str:
    parts = host.split(".")
    return ".".join(parts[-3:]) if len(parts) >= 3 and parts[-2] in ("co", "com", "org", "gov", "ac") else ".".join(parts[-2:])


@dataclass
class Link:
    url: str
    label: str
    kind: str
    warning: str = ""


def links(html_body: str = "", text_body: str = "", limit: int = 12) -> list[Link]:
    """The useful links in an email, best kind first. Words shown for a link are kept as its label."""
    found: list[tuple[str, str]] = []
    for href, inner in _HREF.findall(html_body or ""):
        label = " ".join(_html.unescape(re.sub(r"<[^>]+>", " ", inner)).split())[:90]
        found.append((href, label))
    for u in _URL.findall(text_body or ""):
        found.append((u.rstrip(".,;:"), ""))
    out: list[Link] = []
    seen: set[str] = set()
    for raw, label in found:
        url = _unwrap(raw)
        if not url.lower().startswith(("https://", "http://")):
            continue
        if _JUNK.search(url) or _JUNK.search(label or ""):
            continue
        key = url.split("#")[0].rstrip("/")
        if key in seen:
            continue
        seen.add(key)
        hay = f"{label} {url}"
        kind = next((k for k, rx in LINK_KINDS if rx.search(hay)), "")
        if kind == "job" and LINK_KINDS[2][1].search(hay):
            kind = "client"  # an Upwork/Fiverr "job" is a client's project
        if not kind:
            continue  # a plain "visit our site" link is noise for this
        warn = ""
        if url.lower().startswith("http://"):
            warn = "not https"
        shown = _URL.search(label or "") or re.search(r"\b([a-z0-9-]+\.(?:com|io|co|org|net|ai|pk|dev))\b", (label or "").lower())
        if shown:
            named = _host(shown.group(0) if shown.group(0).startswith("http") else "https://" + shown.group(0))
            if named and _base(named) != _base(_host(url)):
                warn = f"the text says {named} but it goes to {_host(url)}"
        out.append(Link(url, label or _host(url), kind, warn))
    order = {k: i for i, (k, _) in enumerate(LINK_KINDS)}
    out.sort(key=lambda link: order.get(link.kind, 99))
    return out[:limit]


# --------------------------------------------------------------------------- personal emails

def _load() -> dict:
    try:
        return json.loads(FILE.read_text(encoding="utf-8"))
    except Exception:
        return {}


def emailed(address: str) -> dict | None:
    return _load().get((address or "").strip().lower())


def remember(address: str, name: str, subject: str, body: str) -> None:
    a = (address or "").strip().lower()
    if not a:
        return
    with _LOCK:
        data = _load()
        entry = data.setdefault(a, {"name": name, "emails": []})
        entry["name"] = name or entry.get("name", "")
        entry["emails"] = (entry.get("emails", []) + [{"subject": subject[:200], "body": body[:2000], "at": time.time()}])[-20:]
        try:
            FILE.write_text(json.dumps(data, indent=1), encoding="utf-8")
        except Exception:
            logger.warning("could not save %s", FILE, exc_info=True)


def _first(name: str) -> str:
    w = re.findall(r"[A-Za-z][\w'’-]*", name or "")
    return w[0] if w else ""


def problems(item: dict, goal: str | None = None) -> list[str]:
    """What is wrong with one personal email before it is sent ([] = fine)."""
    to = str(item.get("to", "")).strip()
    name = str(item.get("name", "")).strip()
    body = str(item.get("body", "")).strip()
    subject = str(item.get("subject", "")).strip()
    out: list[str] = []
    if not re.match(r"^[^@\s,;<>]+@[^@\s,;<>]+\.[A-Za-z]{2,}$", to):
        out.append(f"'{to}' is not one email address")
    if not body:
        return out + ["the email is empty"]
    if not subject:
        out.append("no subject line")
    greet = recipients.greeting_name(body)
    if name and greet and greet.lower() not in ("there", "team", "all") and not recipients.same_person(greet, name):
        out.append(f"it greets {greet} but goes to {name}")
    if not greet:
        out.append("no greeting with their name (\"Hi Sara,\")")
    issues = [p for p in msgcheck.problems(body) if not p.startswith("too long")]
    words = len(body.split())
    if words > 170:
        issues.append("too long for a first email (keep it under about 150 words)")
    out += issues
    before = emailed(to)
    goal = recipients.STATE.goal if goal is None else goal
    if before and not recipients.named_in(goal, name or to.split("@")[0]):
        out.append(f"you already emailed {to} ({len(before.get('emails', []))} time(s)); say their name if you mean to write again")
    return out


def check_batch(items: list, goal: str | None = None) -> list[str]:
    """Every problem in a batch, numbered by email, plus the same text going to two people. goal = the user's own
    words for this request (default: what recipients.py was told when the request started)."""
    goal = recipients.STATE.goal if goal is None else goal
    notes: list[str] = []
    if not isinstance(items, list) or not items:
        return ["no emails given"]
    if len(items) > MAX_EACH:
        notes.append(f"{len(items)} emails at once is too many; send at most {MAX_EACH} per batch")
    seen_to: dict[str, int] = {}
    seen_body: dict[str, int] = {}
    for n, it in enumerate(items, 1):
        if not isinstance(it, dict):
            notes.append(f"email {n}: not an email")
            continue
        for p in problems(it, goal):
            notes.append(f"email {n} ({it.get('name') or it.get('to')}): {p}")
        to = str(it.get("to", "")).strip().lower()
        if to in seen_to:
            notes.append(f"emails {seen_to[to]} and {n} go to the same address")
        seen_to.setdefault(to, n)
        b = recipients.body(str(it.get("body", "")))
        if len(b) > 25 and b in seen_body:
            notes.append(f"emails {seen_body[b]} and {n} say the same thing; write each one for that person")
        seen_body.setdefault(b, n)
    return notes


CHECKED = {"gmail_send_each"}


def refusal(name: str, args: dict) -> str:
    """'' = fine to go on to the approval card. Called by policy_engine before the card is shown."""
    if name not in CHECKED:
        return ""
    notes = check_batch((args or {}).get("emails"), recipients.STATE.goal)
    if not notes:
        return ""
    return ("Not sent, checked in code: " + "; ".join(notes[:8]) + ". Fix these and try again: each email greets that "
            "person by name, says something specific about them or their company, says in one line what the user "
            "offers, and ends with one question.")
