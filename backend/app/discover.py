"""
Feeds from the whole internet, picked by what you care about: Zuvo looks up the newest posts for your interests on
open, key-free sources and keeps them in the knowledge store (knowstore.py) with their source, link and date.

    interests  = your profile (stack, focus, work) + your Direction path + what you opened in Feeds,
                 minus what you hid (knowstore.interest_weights). They change after every click, so the next
                 refresh already looks for more of what you open and less of what you hide.
    sources    = two kinds, both key-free:
                 - BROAD: always-on feeds that need no interests, so Feeds is full from the first minute:
                   Hacker News front page, Lobsters, GitHub trending, arXiv (AI/ML/NLP/SE), dev.to top,
                   and the engineering/AI blogs in BLOGS (all checked from the user's PC).
                 - SEARCH: per interest, Hacker News search, dev.to tag, Google News.
                 With no interests yet, DEFAULT_INTERESTS are searched so it is never empty.
                 No accounts, no keys, nothing about you is sent except the search words.
    every      = REFRESH_EVERY while the HUD is open, plus "Load more" in Feeds (the next page of each search).

Safety: everything found is other people's writing. It goes through knowstore.add_fact (text that reads like
orders is dropped, links must be http(s)), is shown as text only, and reaches the model only through
knowledge_search, which the injection defense marks untrusted. Fetches have short timeouts, a size cap, and
a per-source pause after a failure, so a slow or blocked site never holds anything up.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import threading
import time
from collections.abc import Callable
from urllib.parse import quote_plus

import requests

from . import knowstore

logger = logging.getLogger(__name__)

REFRESH_EVERY = 30 * 60.0
TIMEOUT = 8.0
MAX_BYTES = 1_500_000
PER_QUERY = 8
MAX_QUERIES = 6
FAIL_PAUSE = 20 * 60.0
RETRY_SOON = 5 * 60.0  # nothing answered at all: try again after this, not after REFRESH_EVERY
PER_FEED = 10
WORKERS = 10
DEFAULT_INTERESTS = ["artificial intelligence", "software engineering", "programming", "machine learning"]
_UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) Zuvo-feeds/1.0",
       "Accept": "application/json, application/rss+xml, application/atom+xml, application/xml;q=0.9, */*;q=0.8"}

_lock = threading.Lock()
_paused: dict[str, float] = {}
_pages: dict[str, int] = {}  # query -> next page for "Load more"
_last_round: dict = {}  # what the last round did, per source (Feeds shows it)
GET: Callable = requests.get  # tests replace this
_WORD = re.compile(r"^[a-z0-9.+#-]{2,30}$")


def _get(url: str) -> bytes:
    r = GET(url, headers=_UA, timeout=TIMEOUT, stream=True)
    r.raise_for_status()
    data = b""
    for chunk in r.iter_content(65536):
        data += chunk
        if len(data) > MAX_BYTES:
            break
    return data


def _ts(value) -> float:
    try:
        from . import events

        return events.parse_ts(value)[0]
    except Exception:
        return time.time()


# ------------------------------------------------------------------ sources (each returns items)


def hn(query: str, page: int = 0) -> list[dict]:
    return hn_items(json.loads(_get(f"https://hn.algolia.com/api/v1/search_by_date?tags=story&hitsPerPage={PER_QUERY}&page={page}&query={quote_plus(query)}")))


def hn_items(data: dict) -> list[dict]:
    out = []
    for h in data.get("hits", []):
        url = h.get("url") or f"https://news.ycombinator.com/item?id={h.get('objectID')}"
        title = h.get("title") or ""
        if title:
            pts = h.get("points") or 0
            out.append({"title": title, "summary": f"{pts} points, {h.get('num_comments') or 0} comments on Hacker News",
                        "url": url, "ts": h.get("created_at_i") or h.get("created_at"), "site": "Hacker News", "id": f"hn{h.get('objectID')}"})
    return out


def devto(query: str, page: int = 0) -> list[dict]:
    tag = re.sub(r"[^a-z0-9]", "", query.lower().split()[0]) if query.strip() else ""
    if not tag:
        return []
    data = json.loads(_get(f"https://dev.to/api/articles?tag={tag}&per_page={PER_QUERY}&page={page + 1}&state=fresh"))
    return [{"title": a.get("title", ""), "summary": a.get("description", ""), "url": a.get("url", ""),
             "ts": a.get("published_at"), "site": "dev.to", "id": f"devto{a.get('id')}"} for a in data if isinstance(a, dict) and a.get("title")]


def gnews(query: str, page: int = 0) -> list[dict]:
    if page:
        return []  # one page only
    from .watches import parse_feed

    items = parse_feed(_get(f"https://news.google.com/rss/search?q={quote_plus(query + ' when:7d')}&hl=en&gl=US&ceid=US:en"))
    out = []
    for it in items[:PER_QUERY]:
        title = it["title"]
        site = title.rsplit(" - ", 1)[1] if " - " in title else "Google News"
        out.append({"title": title.rsplit(" - ", 1)[0], "summary": "", "url": it["link"], "ts": it["ts"], "site": site[:60],
                    "id": f"gn{it['id'][-60:]}"})
    return out


def reddit(query: str, page: int = 0) -> list[dict]:
    if page:
        return []
    return reddit_items(json.loads(_get(f"https://www.reddit.com/search.json?q={quote_plus(query)}&sort=new&t=week&limit={PER_QUERY}")))


def reddit_items(data: dict) -> list[dict]:
    out = []
    for c in data.get("data", {}).get("children", []):
        d = c.get("data", {})
        if d.get("over_18") or not d.get("title"):
            continue
        out.append({"title": d["title"], "summary": (d.get("selftext") or "")[:300], "url": "https://www.reddit.com" + d.get("permalink", ""),
                    "ts": d.get("created_utc"), "site": f"r/{d.get('subreddit', '')}", "id": f"rd{d.get('id')}"})
    return out


# ------------------------------------------------------------------ broad sources (no interests needed)

# Engineering and AI blogs with public RSS/Atom feeds: (name, site, topic, url)
BLOGS: list[tuple[str, str, str, str]] = [
    ("openai", "OpenAI", "AI", "https://openai.com/news/rss.xml"),
    ("deepmind", "Google DeepMind", "AI", "https://deepmind.google/blog/rss.xml"),
    ("googleai", "Google AI", "AI", "https://blog.google/technology/ai/rss/"),
    ("huggingface", "Hugging Face", "AI", "https://huggingface.co/blog/feed.xml"),
    ("awsml", "AWS Machine Learning", "AI", "https://aws.amazon.com/blogs/machine-learning/feed/"),
    ("mittr", "MIT Technology Review", "AI", "https://www.technologyreview.com/topic/artificial-intelligence/feed"),
    ("simonw", "Simon Willison", "AI", "https://simonwillison.net/atom/everything/"),
    ("github_blog", "GitHub Blog", "Engineering", "https://github.blog/feed/"),
    ("cloudflare", "Cloudflare", "Engineering", "https://blog.cloudflare.com/rss/"),
    ("netflix", "Netflix Tech Blog", "Engineering", "https://netflixtechblog.com/feed"),
    ("meta_eng", "Engineering at Meta", "Engineering", "https://engineering.fb.com/feed/"),
    ("infoq", "InfoQ", "Engineering", "https://feed.infoq.com/"),
    ("fowler", "Martin Fowler", "Engineering", "https://martinfowler.com/feed.atom"),
    ("pragmatic", "The Pragmatic Engineer", "Engineering", "https://newsletter.pragmaticengineer.com/feed"),
]
REDDIT_SUBS = "programming+MachineLearning+LocalLLaMA+ExperiencedDevs+webdev+cscareerquestions"


def _rss(url: str, site: str, prefix: str) -> list[dict]:
    from .watches import parse_feed

    out = []
    for it in parse_feed(_get(url))[:PER_FEED]:
        if it["title"] and it["link"].startswith("https://"):
            out.append({"title": it["title"], "summary": it.get("summary", "")[:280], "url": it["link"], "ts": it["ts"],
                        "site": site, "id": f"{prefix}{(it['id'] or it['link'])[-80:]}"})
    return out


def hn_front() -> list[dict]:
    return hn_items(json.loads(_get("https://hn.algolia.com/api/v1/search?tags=front_page&hitsPerPage=30")))


def lobsters() -> list[dict]:
    data = json.loads(_get("https://lobste.rs/hottest.json"))
    return [{"title": d["title"], "summary": f"{d.get('score', 0)} points on Lobsters, tags: {', '.join(d.get('tags', [])[:4])}",
             "url": d.get("url") or d.get("short_id_url", ""), "ts": d.get("created_at"), "site": "Lobsters",
             "id": f"lb{d.get('short_id')}"} for d in data[:20] if isinstance(d, dict) and d.get("title")]


def github_trending() -> list[dict]:
    since = time.strftime("%Y-%m-%d", time.gmtime(time.time() - 7 * 86400))
    data = json.loads(_get(f"https://api.github.com/search/repositories?q=created:%3E{since}&sort=stars&order=desc&per_page=15"))
    out = []
    for r in data.get("items", []):
        lang = f" ({r['language']})" if r.get("language") else ""
        out.append({"title": f"{r.get('full_name')}{lang}: {r.get('stargazers_count', 0)} stars this week",
                    "summary": r.get("description") or "", "url": r.get("html_url", ""), "ts": r.get("created_at"),
                    "site": "GitHub trending", "id": f"gh{r.get('id')}"})
    return out


def arxiv() -> list[dict]:
    q = "cat:cs.AI+OR+cat:cs.LG+OR+cat:cs.CL+OR+cat:cs.SE"
    items = _rss(f"https://export.arxiv.org/api/query?search_query={q}&sortBy=submittedDate&sortOrder=descending&max_results=15",
                 "arXiv", "ax")
    for it in items:
        it["title"] = re.sub(r"\s+", " ", it["title"]).strip()
        it["url"] = it["url"].replace("http://", "https://")
    return items


def devto_top() -> list[dict]:
    data = json.loads(_get("https://dev.to/api/articles?top=2&per_page=15"))
    return [{"title": a.get("title", ""), "summary": a.get("description", ""), "url": a.get("url", ""), "ts": a.get("published_at"),
             "site": "dev.to", "id": f"devto{a.get('id')}"} for a in data if isinstance(a, dict) and a.get("title")]


def reddit_hot() -> list[dict]:
    return reddit_items(json.loads(_get(f"https://www.reddit.com/r/{REDDIT_SUBS}/hot.json?limit=25")))


def _blog(name: str, site: str, url: str) -> Callable[[], list[dict]]:
    return lambda: _rss(url, site, name[:6])


BROAD: dict[str, tuple[str, Callable[[], list[dict]]]] = {
    "hn_front": ("Tech", hn_front),
    "lobsters": ("Engineering", lobsters),
    "github": ("GitHub trending", github_trending),
    "arxiv": ("AI research", arxiv),
    "devto_top": ("Engineering", devto_top),
    **{n: (topic, _blog(n, site, url)) for n, site, topic, url in BLOGS},
}


# Reddit (reddit, reddit_hot) is kept but off: on the user's PC every Reddit address answered 403/429 (checked 2026-11-29).
SOURCES: dict[str, Callable[[str, int], list[dict]]] = {"hn": hn, "devto": devto, "gnews": gnews}


# ------------------------------------------------------------------ what to look for


def interests(limit: int = MAX_QUERIES) -> list[str]:
    """Search phrases: your Direction path and profile focus first (as you wrote them), then the words you open most."""
    out: list[str] = []
    try:
        from . import direction

        out += direction.search_terms()
    except Exception:
        logger.debug("no direction terms", exc_info=True)
    try:
        from . import user_profile

        p = user_profile.get()
        out += [x for x in p.get("focus", []) + p.get("stack", []) if 2 <= len(x) <= 40]
    except Exception:
        logger.debug("no profile", exc_info=True)
    weights = knowstore.interest_weights()
    learned = [w for w, v in sorted(weights.items(), key=lambda kv: -kv[1]) if v > 0.4 and _WORD.match(w)]
    out += learned[:8]
    disliked = {w for w, v in weights.items() if v < -0.8}
    seen: set[str] = set()
    final = []
    for q in out:
        key = q.lower().strip()
        if not key or key in seen or set(knowstore.words(key)) & disliked:
            continue
        seen.add(key)
        final.append(q.strip())
    for q in DEFAULT_INTERESTS:  # never empty: a new user still gets searches, their own come first
        if len(final) >= min(limit, 4) or q in seen:
            continue
        if not set(knowstore.words(q)) & disliked:
            seen.add(q)
            final.append(q)
    return final[:limit]


# ------------------------------------------------------------------ fetching


def _store(item: dict, query: str, source: str) -> str:
    text = knowstore.clean(item["title"], 300)
    if item.get("summary"):
        text += ". " + knowstore.clean(item["summary"], 280)
    res = knowstore.add_fact(f"discover {source} {item['id']}", text, source=f"discover:{source}", source_name=item.get("site") or source,
                             url=item.get("url", ""), topic=query[:80], kind="discover", observed=_ts(item.get("ts")),
                             origin=f"event:discover:{source}:{item['id']}")
    return res["action"]


def _jobs(queries: list[str], more: bool, sources: list[str] | None, broad: bool) -> list[tuple]:
    """(source, topic, call) for one round. Broad feeds only on a normal refresh; Load more pages the searches."""
    jobs = []
    if broad:
        for name, (topic, fn) in BROAD.items():
            if sources is None or name in sources:
                jobs.append((name, topic, fn))
    for q in queries:
        page = _pages.get(q, 0) + 1 if more else 0
        for name in SOURCES:
            if sources is None or name in sources:
                jobs.append((name, q, lambda fn=SOURCES[name], q=q, page=page: fn(q, page)))
    return jobs


def fetch(queries: list[str] | None = None, more: bool = False, sources: list[str] | None = None, broad: bool | None = None) -> dict:
    """One round: the broad feeds plus each source for each interest, fetched in parallel, stored in order.
    `more` asks for the next page of each search (Load more). Blocking."""
    import concurrent.futures as cf

    queries = queries if queries is not None else interests()
    broad = (not more) if broad is None else broad
    now = time.time()
    jobs = [j for j in _jobs(queries, more, sources, broad) if _paused.get(j[0], 0) <= now]
    added = errors = ok = 0
    per: dict[str, dict] = {}
    with cf.ThreadPoolExecutor(max_workers=WORKERS, thread_name_prefix="feeds") as pool:
        futs = [(name, topic, pool.submit(call)) for name, topic, call in jobs]
        for name, topic, fut in futs:
            st = per.setdefault(name, {"found": 0, "added": 0, "error": ""})
            try:
                items = fut.result(timeout=TIMEOUT * 3)
            except Exception as e:
                errors += 1
                st["error"] = type(e).__name__
                with _lock:
                    _paused[name] = now + FAIL_PAUSE
                logger.info("feeds: %s didn't answer (%s: %s); paused for a while", name, type(e).__name__, str(e)[:120])
                continue
            ok += 1
            st["found"] += len(items)
            for it in items:
                try:
                    if it.get("url", "").startswith(("https://", "http://")) and _store(it, topic, name) in ("added", "updated", "conflict"):
                        added += 1
                        st["added"] += 1
                except Exception:
                    logger.debug("feeds: could not store an item from %s", name, exc_info=True)
    if not more:
        for q in queries:
            _pages.setdefault(q, 0)
    else:
        for q in queries:
            _pages[q] = _pages.get(q, 0) + 1
    # nothing answered at all (offline?): look again soon instead of in half an hour
    knowstore.kv_set("discover_last", str(now if ok or not jobs else now - REFRESH_EVERY + RETRY_SOON))
    _last_round.clear()
    _last_round.update({"at": now, "sources": per, "added": added, "errors": errors})
    if added:
        knowstore._changed("discover")
    logger.info("feeds: %d new posts from %d sources (%d didn't answer)", added, ok, errors)
    return {"added": added, "queries": queries, "errors": errors, "sources": ok}


def status() -> dict:
    last = float(knowstore.kv_get("discover_last", "0") or 0)
    return {"interests": interests(), "last": last, "paused": [k for k, v in _paused.items() if v > time.time()],
            "sources": len(BROAD) + len(SOURCES), "last_round": dict(_last_round)}


async def run(ready: Callable[[], bool] = lambda: True) -> None:
    """Supervised loop (main.py): a first round soon after start, then one every REFRESH_EVERY while the HUD is
    open. An empty store is filled at once, HUD or not, so Feeds is never blank when it opens."""
    await asyncio.sleep(15)
    while True:
        try:
            last = float(knowstore.kv_get("discover_last", "0") or 0)
            empty = not knowstore.counts().get("discover")
            if (empty or ready()) and time.time() - last >= (RETRY_SOON if empty else REFRESH_EVERY):
                await asyncio.to_thread(fetch)
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.warning("feeds refresh failed", exc_info=True)
        await asyncio.sleep(60)
