"""
How well a post fits what the user actually wants: a client who needs their work, or a job they would take.

Used by read_feed (posts read off a social feed), find_leads (public job boards) and save_screen_leads. Pure code,
no model call, so the same post always gets the same score and a reason a person can check.

What "wants" means, in order of weight:
1. The lead profile the user gave (set_lead_profile): what they offer, good words, words to avoid, countries,
   and now also goal (clients / jobs / both), work mode (remote / onsite / hybrid / any) and location.
   Missing pieces fall back to the personal profile (stack, city).
2. What the post is: someone asking for help or hiring (good), a job opening (good for jobs), or someone selling
   their own services / looking for work themselves (bad: a competitor, not a client).
3. What the user did with earlier leads: posts like the ones they kept, drafted or contacted rank higher, posts
   like the ones they skipped rank lower (word log-odds over their own lead history, capped at +-20).

Score 0-100. GOOD >= 50, MAYBE 30-49, POOR < 30. Failure modes: no profile at all -> intent and freshness only
(the tool says so and asks for a profile); empty or unreadable history -> no learned part; any error reading the
history -> no learned part (logged), never a crash.
"""

from __future__ import annotations

import logging
import math
import re
from collections import Counter
from contextlib import closing
from dataclasses import dataclass, field

logger = logging.getLogger("jarvis.fit")

GOOD = 50
MAYBE = 30
GOALS = ("clients", "jobs", "both")
MODES = ("remote", "onsite", "hybrid", "any")
KEPT = ("interesting", "drafted", "approved", "contacted", "won")
LEARN_MIN = 4  # labelled leads needed before history counts
LEARN_CAP = 20


@dataclass
class Want:
    goal: str = "both"
    work_mode: str = "any"
    location: str = ""
    offer: str = ""
    keywords: list[str] = field(default_factory=list)
    avoid: list[str] = field(default_factory=list)
    countries: list[str] = field(default_factory=list)
    from_profile: bool = False  # keywords came from the personal profile, not the lead profile

    @property
    def known(self) -> bool:
        return bool(self.keywords or self.offer)

    def summary(self) -> str:
        bits = [
            {"clients": "clients who need your work", "jobs": "jobs for you", "both": "clients or jobs"}[self.goal],
            f"work: {self.work_mode}" if self.work_mode != "any" else "",
            f"near {self.location}" if self.location else "",
            ("good words: " + ", ".join(self.keywords[:8])) if self.keywords else "no good words saved yet",
            ("avoid: " + ", ".join(self.avoid[:6])) if self.avoid else "",
        ]
        return "; ".join(b for b in bits if b)


def _norm_goal(v: str) -> str:
    v = (v or "").strip().lower()
    if v in ("client", "clients", "customers", "leads", "outreach", "buyers"):
        return "clients"
    if v in ("job", "jobs", "work", "employment", "career", "naukri"):
        return "jobs"
    return "both"


def _norm_mode(v: str) -> str:
    v = (v or "").strip().lower().replace("-", "").replace(" ", "")
    if v in ("remote", "wfh", "workfromhome", "online"):
        return "remote"
    if v in ("onsite", "office", "inoffice", "inperson", "local"):
        return "onsite"
    if v == "hybrid":
        return "hybrid"
    return "any"


def load_want() -> Want:
    """The lead profile plus goal/mode/location, with the personal profile filling the gaps."""
    from . import leads

    p = leads.load_profile()
    extra = leads.load_prefs()
    w = Want(
        goal=_norm_goal(extra.get("goal", "")),
        work_mode=_norm_mode(extra.get("work_mode", "")),
        location=extra.get("location", "").strip(),
        offer=p.offer,
        keywords=list(p.keywords),
        avoid=list(p.avoid),
        countries=list(p.countries),
    )
    if not w.keywords or not w.location:
        try:
            from . import config, user_profile

            up = user_profile.get()
            if not w.keywords and up.get("stack"):
                w.keywords = [s for s in up["stack"] if len(s) >= 2][:10]
                w.from_profile = True
            if not w.location:
                w.location = (getattr(config, "HOME_CITY", "") or "").strip()
        except Exception as e:  # the personal profile is a nice-to-have here
            logger.debug("personal profile unavailable: %s", e)
    return w


# ------------------------------------------------------------------ what kind of post is it

_HIRING = re.compile(
    r"\b(looking for (an? |some(one|body) |)?(\w+ ){0,2}(developer|designer|freelancer|agency|expert|programmer|"
    r"engineer|editor|writer|marketer|consultant|va|virtual assistant|help|someone|somebody|partner|dev)s?|"
    r"(need|needs|needed|require|requires|seeking) (an? |some(one|body) |help|urgent(ly)? )?|"
    r"who can (build|make|create|design|fix|help|develop|set ?up)|"
    r"(can|could) (any(one|body)|someone) (build|make|help|recommend|do)|"
    r"any(one|body) (know|recommend|available|here)|recommend (an? |me )|"
    r"hiring|we'?re hiring|is hiring|budget (is|of|:)|willing to pay|paid (gig|project|task)|"
    r"dm me if you can|quote for|get a quote|"
    r"chahiye|chaiye|zaroorat|zarurat|koi (\w+ ){0,3}(bana|kar) sakta|banwani|banwana)\b",
    re.I,
)
_JOB = re.compile(
    r"\b(job opening|open (role|position)s?|position|vacanc(y|ies)|apply (now|here|at|via)|how to apply|"
    r"salary|per (month|year|annum)|\bpkr\b|ctc|full[- ]time|part[- ]time|internship|we are hiring|join (our|the) team|"
    r"careers?|role:|requirements:|qualifications?|years? of experience|send (your )?(cv|resume)|naukri)\b",
    re.I,
)
_SELLING = re.compile(
    r"\b(i am an? (\w+ ){0,2}(freelancer|developer|designer|expert|agency)|i'?m an? (\w+ ){0,2}(freelancer|developer|"
    r"designer|expert)|i (offer|provide|build|create|design|make) |we (offer|provide|build|specialize)|our (services|agency|team "
    r"offers)|my (services|portfolio|gig)|hire me|available for (work|hire|projects?)|open to work|#opentowork|"
    r"looking for (work|clients|projects|a job|job|opportunities)|need (more )?(clients|work|projects)|dm (me )?for (orders|services|details)|order now|"
    r"check out my|\d+% off|discount|limited offer|promo code|subscribe to|link in bio)\b",
    re.I,
)


def intent(text: str) -> str:
    """'hiring' (someone needs help), 'job' (a job post), 'selling' (offering their own services or seeking work),
    or 'other'. Selling wins over hiring: 'I am a developer looking for clients' is a competitor."""
    t = text or ""
    if _SELLING.search(t):
        return "selling"
    if _JOB.search(t) and not re.search(r"\b(need|needs|looking for (an? |someone))\b", t, re.I):
        return "job"
    if _HIRING.search(t):
        return "hiring"
    if _JOB.search(t):
        return "job"
    return "other"


_REMOTE = re.compile(r"\b(remote(ly)?|work from home|wfh|anywhere|worldwide|online|distributed)\b", re.I)
_ONSITE = re.compile(r"\b(on[- ]?site|in[- ]office|in[- ]person|office based|relocat\w+|must be (based|located) in|walk[- ]in)\b", re.I)
_HYBRID = re.compile(r"\bhybrid\b", re.I)


def mode_of(text: str, location: str = "") -> str:
    t = f"{text or ''} {location or ''}"
    if _HYBRID.search(t):
        return "hybrid"
    on, rem = bool(_ONSITE.search(t)), bool(_REMOTE.search(t))
    if on and not rem:
        return "onsite"
    if rem and not on:
        return "remote"
    return "unknown"


# ------------------------------------------------------------------ learning from what the user kept and skipped

_TOKEN = re.compile(r"[a-z][a-z0-9+#.]{2,}")
_STOP = set(
    "the and for with you your are this that from have has was were will can our who what not but all any "
    "need looking want help please thanks just like get also more some one out about would into them they their "
    "http https www com posted post".split()
)


def tokens(text: str) -> set[str]:
    return {w.strip(".") for w in _TOKEN.findall((text or "").lower()) if w.strip(".") not in _STOP}


@dataclass
class Learned:
    weights: dict[str, float] = field(default_factory=dict)
    kept: int = 0
    skipped: int = 0

    @property
    def active(self) -> bool:
        return self.kept + self.skipped >= LEARN_MIN and self.kept > 0 and self.skipped > 0

    def adjust(self, text: str) -> tuple[int, list[str], list[str]]:
        if not self.active:
            return 0, [], []
        hit = [(w, self.weights[w]) for w in tokens(text) if w in self.weights]
        total = sum(v for _, v in hit)
        pos = [w for w, v in sorted(hit, key=lambda x: -x[1]) if v > 0][:3]
        neg = [w for w, v in sorted(hit, key=lambda x: x[1]) if v < 0][:3]
        return int(max(-LEARN_CAP, min(LEARN_CAP, round(total)))), pos, neg


def learn(rows: list[tuple[str, str]] | None = None) -> Learned:
    """Word weights from the user's own lead history: (status, text) rows, read from the leads table by default."""
    if rows is None:
        try:
            from . import leads

            with closing(leads._conn()) as c:
                rows = [
                    (r["status"], f"{r['title'] or ''} {r['summary'] or ''}")
                    for r in c.execute(
                        "SELECT status,title,summary FROM leads WHERE status IN (%s) ORDER BY id DESC LIMIT 500"
                        % ",".join("?" * (len(KEPT) + 1)),
                        (*KEPT, "skip"),
                    )
                ]
        except Exception as e:
            logger.warning("couldn't read lead history for learning: %s", e)
            return Learned()
    good, bad = Counter(), Counter()
    kept = skipped = 0
    for status, text in rows:
        if status in KEPT:
            good.update(tokens(text))
            kept += 1
        elif status == "skip":
            bad.update(tokens(text))
            skipped += 1
    weights: dict[str, float] = {}
    for w in set(good) | set(bad):
        g, b = good[w], bad[w]
        if g + b < 2:
            continue
        lo = math.log((g + 0.5) / (kept + 1)) - math.log((b + 0.5) / (skipped + 1))
        if abs(lo) >= 0.7:
            weights[w] = max(-6.0, min(6.0, 3.0 * lo))
    return Learned(weights, kept, skipped)


# ------------------------------------------------------------------ the score


@dataclass
class Fit:
    score: int
    why: str
    label: str
    intent: str
    mode: str


def _label(score: int) -> str:
    return "good" if score >= GOOD else "maybe" if score >= MAYBE else "poor"


def place_points(want: Want, whole: str, location: str = "", mode: str | None = None) -> tuple[int, list[str]]:
    """Points for remote / on-site / location against what the user wants."""
    mode = mode or mode_of(whole, location)
    points, why = 0, []
    place = f"{location} {whole}".lower()
    near = bool(want.location and want.location.lower() in place) or any(c.lower() in place for c in want.countries)
    if want.work_mode == "remote":
        if mode == "onsite":
            points -= 45 if not near else 5
            why.append("on-site" + ("" if near else ", you want remote"))
        elif mode == "remote":
            points += 8
            why.append("remote")
    elif want.work_mode in ("onsite", "hybrid"):
        if mode in ("onsite", "hybrid") and want.location and not near:
            points -= 20
            why.append(f"{mode} but not near {want.location}")
        elif near:
            points += 12
            why.append(f"near {want.location or 'you'}")
        elif mode == "remote":
            points -= 8
            why.append("remote, you want " + want.work_mode)
    elif near and want.location:
        points += 6
        why.append(f"near {want.location}")

    return points, why


def board_adjust(want: Want, learned: Learned | None, text: str, location: str = "") -> tuple[int, str]:
    """For job-board leads that leads.score already scored: only the place and learned parts."""
    delta, why = place_points(want, text, location)
    if learned is not None:
        adj, pos, neg = learned.adjust(text)
        if adj:
            delta += adj
            why.append(("like ones you kept: " + ", ".join(pos)) if adj > 0 else ("like ones you skipped: " + ", ".join(neg)))
    return delta, "; ".join(why)


def fit(
    want: Want, text: str, title: str = "", location: str = "", posted: str = "", learned: Learned | None = None,
    source_kind: str = "feed",
) -> Fit:
    """`source_kind` 'board' = a job board (every item is a job post, so intent is not scored)."""
    from . import leads

    whole = f"{title or ''} {text or ''}"
    low, t_low = whole.lower(), (title or "").lower()
    points, why = 30, []
    kw_hits = [k for k in want.keywords if k.lower() in low]
    if kw_hits:
        in_title = [k for k in kw_hits if k.lower() in t_low]
        points += min(35, 15 * len(in_title) + 8 * (len(kw_hits) - len(in_title)))
        why.append("mentions " + ", ".join(kw_hits[:4]))
    elif want.keywords:
        points -= 15
        why.append("none of your words")
    bad = [a for a in want.avoid if a.lower() in low]
    if bad:
        points -= 25 * len(bad)
        why.append("avoid: " + ", ".join(bad[:3]))

    kind = "job" if source_kind == "board" else intent(whole)
    if source_kind != "board":
        if kind == "selling":
            points -= 35
            why.append("they are selling / looking for work themselves")
        elif kind == "hiring":
            points += 25 if want.goal in ("clients", "both") else 15
            why.append("asking for help / hiring")
        elif kind == "job":
            points += 25 if want.goal in ("jobs", "both") else 8
            why.append("job post")
        else:
            points -= 10
            why.append("not asking for anything")

    mode = mode_of(whole, location)
    delta, more = place_points(want, whole, location, mode)
    points += delta
    why += more

    age = leads._days_old(posted) if posted else None
    if age is not None:
        if age <= 3:
            points += 8
            why.append("fresh")
        elif age > 30:
            points -= 10
            why.append("old")

    if learned is not None:
        adj, pos, neg = learned.adjust(whole)
        if adj:
            points += adj
            why.append(("like ones you kept: " + ", ".join(pos)) if adj > 0 else ("like ones you skipped: " + ", ".join(neg)))

    score = max(0, min(100, points))
    return Fit(score, "; ".join(why) or "weak match", _label(score), kind, mode)


def suggest_queries(want: Want, tried: list[str] | None = None, n: int = 5) -> list[str]:
    """Other searches to try when a feed or board is thin."""
    tried_low = {t.lower() for t in (tried or [])}
    words = want.keywords[:4] or ([want.offer.split()[1]] if len(want.offer.split()) > 1 else []) or ["developer"]
    where = want.location or (want.countries[0] if want.countries else "")
    out: list[str] = []
    for k in words:
        if want.goal in ("clients", "both"):
            out += [f"looking for {k}", f"need {k}", f"{k} freelancer needed"]
        if want.goal in ("jobs", "both"):
            out += [f"{k} {'remote ' if want.work_mode == 'remote' else ''}job", f"hiring {k}"]
            if where and want.work_mode != "remote":
                out.append(f"{k} jobs {where}")
        if re.search(r"pakistan|lahore|karachi|islamabad|rawalpindi|faisalabad|multan|peshawar", where, re.I):
            out.append(f"{k} chahiye")
    seen: list[str] = []
    for q in out:
        if q.lower() not in tried_low and q not in seen:
            seen.append(q)
    return seen[:n]
