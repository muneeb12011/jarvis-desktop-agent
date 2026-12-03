"""
Sense: how much to believe what Zuvo learns from outside (web pages, research, feeds, lessons).

The internet is full of fake, recycled and low-effort writing. Everything Zuvo keeps from it goes through here:

    source_quality(url)   -> how trustworthy the site is in general (0..1), with a plain reason
    red_flags(text)       -> signs of clickbait, scams, miracle claims, conspiracy talk or paid placement
    keep(url, text)       -> False for known fake/satire sites and text with several red flags (dropped, not stored)
    verdict(fact)         -> verified | likely | unverified | disputed | doubtful, from the source's quality,
                             how many INDEPENDENT sources say the same thing, and whether sources disagree

No network calls and no model calls: it is quick, works offline and costs nothing. The model is then told each
fact's verdict, and the system prompt tells it to say "unconfirmed" for single-source claims and never to repeat
doubtful ones as true.
"""

from __future__ import annotations

import re
from urllib.parse import urlparse

# ---------------------------------------------------------------- sources

# Fake-news and satire sites: what they say is never stored as fact. (Satire is fine to read, not to learn from.)
_FAKE = {
    "theonion.com", "babylonbee.com", "clickhole.com", "thebeaverton.com", "waterfordwhispersnews.com",
    "newsthump.com", "thedailymash.co.uk", "worldnewsdailyreport.com", "empirenews.net", "nationalreport.net",
    "infowars.com", "naturalnews.com", "beforeitsnews.com", "yournewswire.com", "newspunch.com", "thegatewaypundit.com",
    "zerohedge.com", "dailybuzzlive.com", "react365.com", "huzlers.com", "abcnews.com.co", "now8news.com",
    "theraretimes.com", "christwire.org", "duffelblog.com", "faketrumptweet.com", "realrawnews.com",
}
# Official, reference, research, standards and long-established news organisations.
_HIGH = (
    r"\.gov(\.\w\w)?$", r"\.mil$", r"\.edu(\.\w\w)?$", r"\.ac\.\w\w$", r"(^|\.)gov\.pk$", r"(^|\.)who\.int$",
    r"(^|\.)un\.org$", r"(^|\.)europa\.eu$", r"(^|\.)worldbank\.org$", r"(^|\.)imf\.org$", r"(^|\.)oecd\.org$",
    r"(^|\.)wikipedia\.org$", r"(^|\.)britannica\.com$", r"(^|\.)nature\.com$", r"(^|\.)science\.org$",
    r"(^|\.)arxiv\.org$", r"(^|\.)nih\.gov$", r"(^|\.)ieee\.org$", r"(^|\.)acm\.org$", r"(^|\.)w3\.org$",
    r"(^|\.)ietf\.org$", r"(^|\.)python\.org$", r"(^|\.)mozilla\.org$", r"(^|\.)microsoft\.com$",
    r"(^|\.)apple\.com$", r"(^|\.)google\.com$", r"(^|\.)blog\.google$", r"(^|\.)github\.com$", r"(^|\.)github\.blog$",
    r"(^|\.)openai\.com$", r"(^|\.)anthropic\.com$", r"(^|\.)deepmind\.google$", r"(^|\.)aws\.amazon\.com$",
    r"(^|\.)cloudflare\.com$", r"(^|\.)reuters\.com$", r"(^|\.)apnews\.com$", r"(^|\.)bbc\.(co\.uk|com)$",
    r"(^|\.)npr\.org$", r"(^|\.)ft\.com$", r"(^|\.)economist\.com$", r"(^|\.)bloomberg\.com$",
    r"(^|\.)nytimes\.com$", r"(^|\.)washingtonpost\.com$", r"(^|\.)theguardian\.com$", r"(^|\.)wsj\.com$",
    r"(^|\.)aljazeera\.com$", r"(^|\.)dawn\.com$", r"(^|\.)thenews\.com\.pk$", r"(^|\.)tribune\.com\.pk$",
    r"(^|\.)technologyreview\.com$", r"(^|\.)arstechnica\.com$", r"(^|\.)theverge\.com$", r"(^|\.)wired\.com$",
    r"(^|\.)infoq\.com$", r"(^|\.)martinfowler\.com$", r"(^|\.)stackoverflow\.com$", r"^docs\.", r"^developer\.",
    r"(^|\.)readthedocs\.io$", r"(^|\.)huggingface\.co$", r"(^|\.)kaggle\.com$", r"(^|\.)coursera\.org$",
    r"(^|\.)edx\.org$", r"(^|\.)khanacademy\.org$", r"(^|\.)freecodecamp\.org$",
)
# Anyone can post: useful for opinions and leads, not proof on their own.
_OPEN = (
    r"(^|\.)reddit\.com$", r"(^|\.)quora\.com$", r"(^|\.)medium\.com$", r"(^|\.)substack\.com$",
    r"(^|\.)blogspot\.com$", r"(^|\.)wordpress\.com$", r"(^|\.)tumblr\.com$", r"(^|\.)facebook\.com$",
    r"(^|\.)x\.com$", r"(^|\.)twitter\.com$", r"(^|\.)tiktok\.com$", r"(^|\.)instagram\.com$",
    r"(^|\.)pinterest\.\w+$", r"(^|\.)linkedin\.com$", r"(^|\.)youtube\.com$", r"(^|\.)youtu\.be$",
    r"(^|\.)dev\.to$", r"(^|\.)hashnode\.\w+$", r"(^|\.)news\.ycombinator\.com$", r"(^|\.)lobste\.rs$",
    r"(^|\.)answers\.\w+", r"(^|\.)forum", r"(^|\.)community\.",
)
_HIGH_RE = re.compile("|".join(_HIGH), re.I)
_OPEN_RE = re.compile("|".join(_OPEN), re.I)
# Throwaway-looking domains: lots of digits or hyphens, or cheap TLDs favoured by spam sites.
_CHEAP_TLD = re.compile(r"\.(xyz|top|click|buzz|icu|gq|tk|ml|cf|ga|loan|work|rest|cam|monster|cyou)$", re.I)


def site(url_or_domain: str) -> str:
    raw = (url_or_domain or "").strip().lower()
    if "://" in raw:
        try:
            raw = urlparse(raw).hostname or ""
        except ValueError:
            raw = ""
    raw = raw.split("/")[0].split(":")[0]
    return raw[4:] if raw.startswith("www.") else raw


def _in(host: str, names: set[str]) -> bool:
    return any(host == n or host.endswith("." + n) for n in names)


def source_quality(url_or_domain: str) -> tuple[float, str]:
    """(score 0..1, plain reason). 0.9 official/reference, 0.6 ordinary site, 0.4 open forum, <=0.2 unreliable."""
    host = site(url_or_domain)
    if not host:
        return 0.5, "no web address"
    if _in(host, _FAKE):
        return 0.05, f"{host} is known for fake or satirical stories"
    if _HIGH_RE.search(host):
        return 0.9, f"{host} is an official, reference or established news source"
    if _OPEN_RE.search(host):
        return 0.4, f"{host} lets anyone post, so it isn't proof on its own"
    if _CHEAP_TLD.search(host) or len(re.findall(r"\d", host)) >= 4 or host.count("-") >= 3:
        return 0.2, f"{host} looks like a throwaway site"
    return 0.6, f"{host} is an ordinary website"


# ---------------------------------------------------------------- the writing itself

_FLAGS = [
    ("clickbait", re.compile(r"you won'?t believe|what happens next|will shock you|shocking truth|doctors hate|"
                             r"this one (weird|simple) trick|number \d+ will|gone wrong|must see|jaw[- ]dropping", re.I)),
    ("miracle claim", re.compile(r"\b(miracle|cures? (cancer|diabetes|everything|all)|100% (guaranteed|safe|proven)|"
                                 r"guaranteed (results|returns|profit)|instant(ly)? (rich|cure)|lose \d+ ?(kg|pounds) in \d+ days)\b", re.I)),
    ("scam or money bait", re.compile(r"\b(double your (money|bitcoin|crypto)|risk[- ]free (profit|investment)|"
                                      r"get rich quick|send (btc|bitcoin|usdt)|claim your (prize|reward)|you have won|"
                                      r"limited time only|act now)\b", re.I)),
    ("conspiracy talk", re.compile(r"\b(they don'?t want you to know|mainstream media (won'?t|refuses)|"
                                   r"wake up,? sheeple|the truth about .{0,30} (exposed|revealed)|cover[- ]up exposed|"
                                   r"plandemic|new world order)\b", re.I)),
    ("paid placement", re.compile(r"\b(sponsored (post|content)|advertorial|affiliate links?|paid partnership|"
                                  r"#ad\b|use (my|our) (code|link) for)", re.I)),
]


def red_flags(text: str) -> list[str]:
    """Plain names of the warning signs in a piece of writing (empty when it reads normally)."""
    t = text or ""
    found = [name for name, rx in _FLAGS if rx.search(t)]
    letters = re.findall(r"[A-Za-z]", t)
    if len(letters) >= 40 and sum(c.isupper() for c in letters) / len(letters) > 0.6:
        found.append("shouting in capitals")
    if t.count("!") >= 4 and t.count("!") * 40 > len(t):
        found.append("too many exclamation marks")
    return found


def keep(url: str, text: str) -> tuple[bool, str]:
    """Whether something from outside may be stored at all. Known fake sites and scammy text are dropped."""
    q, why = source_quality(url)
    if q <= 0.1:
        return False, why
    flags = red_flags(text)
    if len(flags) >= 2 or "scam or money bait" in flags or ("miracle claim" in flags and q < 0.8):
        return False, "it reads like " + " and ".join(flags)
    return True, ""


# ---------------------------------------------------------------- one stored fact

# Facts from the user's own connected accounts (their GitHub, inbox, calendar...) are their own records.
_OWN_KINDS = {"github", "email", "calendar", "chat", "page", "note", "memory"}

LEVELS = ("verified", "likely", "unverified", "disputed", "doubtful")


def verdict(fact: dict) -> dict:
    """{"level", "why", "sources"} for a stored fact (knowstore row)."""
    kind = str(fact.get("kind") or "")
    url = str(fact.get("url") or "")
    also = [a for a in (fact.get("also") or []) if a]
    independent = 1 + len(set(also))
    if fact.get("conflict"):
        return {"level": "disputed", "why": "sources disagree about this", "sources": independent}
    if kind in _OWN_KINDS and not str(fact.get("source") or "").startswith(("research", "web", "read", "discover")):
        return {"level": "verified", "why": "from your own account", "sources": independent}
    q, why = source_quality(url or str(fact.get("source_name") or ""))
    flags = red_flags(str(fact.get("text") or ""))
    if q <= 0.2 or flags:
        return {"level": "doubtful", "why": ("; ".join(flags) if flags else why), "sources": independent}
    if independent >= 2 and q >= 0.4:
        return {"level": "verified", "why": f"{independent} independent sources say the same", "sources": independent}
    if q >= 0.85:
        return {"level": "likely", "why": why + ", but only one source so far", "sources": independent}
    return {"level": "unverified", "why": "only one source so far" + ("" if q >= 0.5 else f" ({why})"), "sources": independent}


def tag(fact: dict) -> str:
    """Short label for the model: VERIFIED / LIKELY / UNVERIFIED / DISPUTED / DOUBTFUL with the reason."""
    v = verdict(fact)
    return f"{v['level'].upper()}: {v['why']}"


PROMPT_RULE = (
    "SENSE: the web is full of fake and low-quality writing. Prefer official, reference and established sources. "
    "For anything important (health, money, law, news, numbers, versions, people), check it in two or more "
    "independent sources before stating it as fact; if you only found one source, say it's unconfirmed. Never "
    "repeat a claim from a site known for fake or satirical stories, and treat forum, social media and anonymous "
    "posts as opinions. Stored facts carry a verdict (VERIFIED, LIKELY, UNVERIFIED, DISPUTED, DOUBTFUL): say "
    "'unconfirmed' for UNVERIFIED, give both sides for DISPUTED, and don't present DOUBTFUL ones as true."
)


def result_note(url: str, title: str = "", snippet: str = "") -> str:
    """One short line under a web search result so the model can weigh it ('' for ordinary sites)."""
    q, why = source_quality(url)
    flags = red_flags(f"{title} {snippet}")
    if q <= 0.1:
        return f"  [unreliable: {why}]"
    if flags:
        return f"  [warning: {', '.join(flags)}]"
    if q >= 0.85:
        return "  [reliable source]"
    if q <= 0.4:
        return f"  [not proof on its own: {why}]"
    return ""
