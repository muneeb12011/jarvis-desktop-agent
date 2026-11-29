"""
Commenting on many posts in one go: fast, different every time, and never stuck.

The slow, fragile way is to write each comment while clicking through the website. This does it in three phases:

  1. PLAN    pick the best, freshest posts, and let the model write every comment at once (one model call).
             Each comment is checked here: different from the others, about THAT post, within the site's length,
             and following the person's own rules ("no emojis", "under 30 words").
  2. APPROVE one tap for the whole batch (unless review is switched off). Nothing is posted before this.
  3. POST    one post at a time, mechanically: open it, paste the ready comment, confirm it appeared. A
             watchdog gives each post a time limit, retries once, then skips it and moves on, so one bad page
             never freezes the rest. A short random pause between posts on the same site keeps the account safe.

Everything is stored in the leads database. A post is never commented on twice. The module never gets around a
captcha, a login wall or a rate limit: when a site pushes back, the item is skipped and reported.
"""

from __future__ import annotations

import random
import re
import time
from collections.abc import Callable
from contextlib import closing
from dataclasses import dataclass
from urllib.parse import urlparse

from . import config, leads

# status values of leads.comment_status:  "" -> planned -> draft -> approved -> posting -> posted | failed | skipped
PLANNED_STALE_SECONDS = 1800  # a plan that was never written up frees its posts again after this long
MAX_ATTEMPTS = 2  # the first try plus one retry

SITES: dict[str, tuple[str, int]] = {  # domain -> (name, longest comment)
    "news.ycombinator.com": ("hn", 2000),
    "reddit.com": ("reddit", 3000),
    "linkedin.com": ("linkedin", 1200),
    "x.com": ("x", 270),
    "twitter.com": ("x", 270),
    "facebook.com": ("facebook", 1500),
    "fb.com": ("facebook", 1500),
    "instagram.com": ("instagram", 2200),
}

PLAYBOOKS = {
    "hn": "Hacker News: open the link. The comment box is the text area under the post (press End to scroll to it). "
    "Click it, paste the comment, press the 'add comment' button. Needs the user to be logged in.",
    "reddit": "Reddit: open the link. Click 'Add a comment' (or the box under the post), paste the comment, press "
    "'Comment'. Needs the user to be logged in.",
    "linkedin": "LinkedIn: open the link. Click 'Comment' under the post, paste the comment into the box, press the "
    "post/send arrow. Needs the user to be logged in.",
    "x": "X: open the link, click the reply box under the post, paste the comment, press 'Reply'.",
    "facebook": "Facebook: if that page is not already in front, open it in ONE turn: press_keys(['ctrl','l']) + "
    "type_text(link, press_enter=true). Don't add wait calls: the screenshot after that already shows the page. "
    "Click 'Comment' under the post (or the 'Write a comment...' box) and type_text the comment with "
    "press_enter=true in the SAME turn. Enter posts it. If the screenshot after that shows your comment under the "
    "post, call finish_comment(ok=true) straight away. Needs the user to be logged in.",
    "instagram": "Instagram: open the post, click the 'Add a comment...' box, type_text the comment with "
    "press_enter=true (or press 'Post'). Needs the user to be logged in.",
    "web": "Open the link, find the comment box under the post, paste the comment, press the button that submits it.",
}

_STOP = set(
    "the a an and or but if of to in on at for with from by is are was were be been being this that these those it its "
    "as not no so than then too very can could should would will just about into over under out up down you your "
    "i we they he she them our their have has had do does did what which who whom how why when where more most some "
    "any all also like get got really thanks thank great good nice post article".split()
)
_EMOJI = re.compile("[\U0001f300-\U0001faff\u2600-\u27bf\ufe0f]")
_LINK = re.compile(r"https?://|www\.|\b\w+\.(?:com|io|net|org|co)\b", re.I)
_PROMO = re.compile(
    r"\b(dm me|message me|check (?:out )?my|visit my|hire me|link in (?:bio|profile)|follow me|sign up|use code)\b",
    re.I,
)


# ------------------------------------------------------------------ small pure helpers


def platform_of(url: str) -> tuple[str, int]:
    host = (urlparse(url or "").hostname or "").lower().removeprefix("www.")
    for domain, info in SITES.items():
        if host == domain or host.endswith("." + domain):
            return info
    return "web", 1000


def _tokens(text: str) -> set[str]:
    return {w for w in re.findall(r"[a-z0-9]{3,}", (text or "").lower()) if w not in _STOP}


def similarity(a: str, b: str) -> float:
    """0..1 overlap of the meaningful words in two comments (Jaccard)."""
    ta, tb = _tokens(a), _tokens(b)
    return len(ta & tb) / len(ta | tb) if ta and tb else 0.0


@dataclass
class Rules:
    """The person's own instructions about the comments, read from their words."""

    max_words: int | None = None
    no_emoji: bool = False
    no_hashtags: bool = False
    allow_links: bool = False


def parse_instruction(text: str) -> Rules:
    t = (text or "").lower()
    m = re.search(r"(?:under|max(?:imum)?|at most|less than|within|up to)\s+(\d{1,3})\s+words", t)
    return Rules(
        max_words=int(m.group(1)) if m else None,
        no_emoji=bool(re.search(r"\bno\s+emoji|without\s+emoji|don'?t use emoji", t)),
        no_hashtags=bool(re.search(r"\bno\s+hashtags?|without\s+hashtags?", t)),
        allow_links=bool(re.search(r"\b(include|add|with)\s+(?:a\s+|my\s+)?link", t)),
    )


def gap_seconds(rng: random.Random | None = None) -> float:
    try:
        lo, hi = (float(x) for x in config.COMMENT_GAP.split(","))
    except ValueError:
        lo, hi = 20.0, 45.0
    return max(0.0, (rng or random).uniform(min(lo, hi), max(lo, hi)))


# ------------------------------------------------------------------ storage


def _conn():
    conn = leads._conn()
    have = {r["name"] for r in conn.execute("PRAGMA table_info(leads)")}
    for col, ddl in (
        ("comment", "TEXT"),
        ("comment_status", "TEXT DEFAULT ''"),
        ("attempts", "INTEGER DEFAULT 0"),
        ("started", "REAL"),
        ("finished", "REAL"),
        ("comment_note", "TEXT"),
        ("batch", "INTEGER"),
    ):
        if col not in have:
            conn.execute(f"ALTER TABLE leads ADD COLUMN {col} {ddl}")
    conn.commit()
    return conn


def save_seen_posts(items: list[dict], page_url: str = "") -> dict:
    """Store posts read off the screen (Facebook groups, a search results feed...) so the batch flow can use them.

    Many feeds don't show each post's own link. Then the post is stored with the page it was found on, plus its author
    and opening words, and next_comment tells the agent to find it on that page.
    """
    saved: list[int] = []
    problems: list[str] = []
    now = time.time()
    with closing(_conn()) as c:
        for n, it in enumerate(items, 1):
            author = " ".join(str(it.get("author") or "").split())[:120]
            text = " ".join(str(it.get("text") or "").split())
            url = str(it.get("url") or "").strip()
            if not url.lower().startswith("http"):
                url = page_url.strip()
            if not url.lower().startswith("http"):
                problems.append(f"post {n}: no link and no page_url; pass the page's address as page_url")
                continue
            if len(text) < 15:
                problems.append(f"post {n}: copy more of the post's own words (at least a sentence)")
                continue
            site = platform_of(url)[0]
            fp = f"post:{site}:{author.lower()}|{text.lower()[:120]}"
            title = text[:120]
            summary = (f"By {author}. " if author else "") + text
            row = c.execute("SELECT id FROM leads WHERE fingerprint=?", (fp,)).fetchone()
            if row:
                saved.append(int(row["id"]))
                continue
            cur = c.execute(
                "INSERT INTO leads(fingerprint,source,title,company,url,location,posted,summary,email,score,why,created)"
                " VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                (fp, "screen", title, author, url, "", str(it.get("posted") or ""), summary[:1500], "",
                 int(it.get("score") or 60), str(it.get("why") or "read from the screen")[:300], now),
            )
            saved.append(int(cur.lastrowid))
        c.commit()
    return {"saved": saved, "problems": problems}


def in_place(row) -> bool:
    """A post read off a feed without a link of its own: it can only be commented on where it was found."""
    from .feedread import clean_post_url

    return (row["source"] or "") == "screen" and not clean_post_url(row["url"] or "")


def _locate_hint(row) -> str:
    """For a post stored with the feed page's link: how to find it there fast."""
    if not in_place(row):
        return ""
    words = (row["title"] or "").split()
    phrase = " ".join(words[:6])
    who = f"by {row['company']} " if row["company"] else ""
    return (
        f"This post has no link of its own; it is on the feed page above. The post is the one {who}that starts "
        f"“{' '.join(words[:12])}”. If that feed is already in front, do NOT reopen or reload it (that loses the "
        "posts). Jump straight to the post in ONE turn: press_keys(['ctrl','f']) + type_text("
        f"'{phrase}', press_enter=true) + press_keys(['escape']). Then click 'Comment' under THAT post (or its "
        "'Write a comment' box) and type_text the comment with press_enter=true. If ctrl+f finds nothing, the feed was "
        "reloaded: open the page, then try ctrl+f again once; still nothing -> skip_comment.\n"
    )


def _item(r) -> dict:
    site, limit = platform_of(r["url"])
    return {
        "id": r["id"],
        "title": r["title"],
        "company": r["company"],
        "url": r["url"],
        "platform": site,
        "limit": limit,
        "posted": r["posted"],
        "score": r["score"],
        "excerpt": (r["summary"] or "")[:700],
        "comment": r["comment"],
        "status": r["comment_status"] or "",
        "attempts": r["attempts"] or 0,
        "note": r["comment_note"] or "",
    }


# ------------------------------------------------------------------ 1. plan


def plan(
    count: int = 10, platform: str = "", max_age_days: float = 14, now: float | None = None, ids: list[int] | None = None
) -> list[dict]:
    """The best fresh posts that have a link and have not been commented on. Marks them as planned."""
    now = time.time() if now is None else now
    count = max(1, min(25, count))
    with closing(_conn()) as c:
        rows = c.execute(
            "SELECT * FROM leads WHERE url LIKE 'http%' AND status != 'skip' AND "
            "(comment_status IS NULL OR comment_status IN ('', 'failed_retry') OR "
            " (comment_status = 'planned' AND started < ?)) ORDER BY score DESC, posted DESC",
            (now - PLANNED_STALE_SECONDS,),
        ).fetchall()
        if ids:
            wanted = {int(i) for i in ids}
            rows = [r for r in rows if int(r["id"]) in wanted]
            max_age_days = max(max_age_days, 3650)  # the agent just read these on screen; trust its pick
        picked = []
        for r in rows:
            age = leads._days_old(r["posted"])
            if age is not None and age > max_age_days:
                continue
            if platform and platform_of(r["url"])[0] != platform.lower():
                continue
            picked.append(r)
            if len(picked) == count:
                break
        batch = int(now)
        for r in picked:
            c.execute("UPDATE leads SET comment_status='planned', started=?, batch=? WHERE id=?", (now, batch, r["id"]))
        c.commit()
    return [_item(r) | {"status": "planned"} for r in picked]


# ------------------------------------------------------------------ validation


def _problems(item: dict, post: dict, others: list[str], rules: Rules) -> list[str]:
    text = (item.get("comment") or "").strip()
    out: list[str] = []
    if len(text) < 40:
        out.append("too short to say anything real (at least a full sentence)")
    if len(text) > post["limit"]:
        out.append(f"too long for {post['platform']} (max {post['limit']} characters, this is {len(text)})")
    if rules.max_words and len(text.split()) > rules.max_words:
        out.append(f"over the {rules.max_words}-word limit you asked for ({len(text.split())} words)")
    if rules.no_emoji and _EMOJI.search(text):
        out.append("contains an emoji, and you asked for none")
    if rules.no_hashtags and re.search(r"(?<!\w)#\w+", text):
        out.append("contains a hashtag, and you asked for none")
    if not rules.allow_links and _LINK.search(text):
        out.append("contains a link; comments with links look like spam and are often removed")
    from .msgcheck import FALSE_SENT

    sent = FALSE_SENT.search(text)
    if sent:
        out.append(f'says "{sent.group(0)}" but nothing was sent or attached; offer to send it instead')
    if _PROMO.search(text):
        out.append("sounds like self-promotion ('DM me', 'check out my...'); say something useful instead")
    source = _tokens(f"{post['title']} {post['excerpt']}")
    mine = _tokens(text)
    long_shared = {w for w in mine & source if len(w) >= 5} | {
        w for w in re.findall(r"\d+", text) if w in post["excerpt"]
    }
    if source and not long_shared:
        out.append("doesn't mention anything specific from this post; refer to what it actually says")
    for other in others:
        if similarity(text, other) >= 0.55:
            out.append("too similar to another comment; every comment must be different")
            break
    return out


def save_drafts(items: list[dict], instruction: str = "") -> dict:
    """Check and store comments written for planned posts. Returns what was accepted and exactly what to fix."""
    rules = parse_instruction(instruction)
    accepted: list[int] = []
    problems: dict[int, list[str]] = {}
    with closing(_conn()) as c:
        posts = {
            r["id"]: _item(r) for r in c.execute("SELECT * FROM leads WHERE comment_status IN ('planned','draft')")
        }
        history = [
            r["comment"]
            for r in c.execute(
                "SELECT comment FROM leads WHERE comment_status='posted' ORDER BY finished DESC LIMIT 200"
            )
        ]
        batch_texts: dict[int, str] = {}
        for it in items:
            pid = int(it.get("id", 0))
            post = posts.get(pid)
            if post is None:
                problems[pid] = ["not one of the planned posts (or already posted)"]
                continue
            text = (it.get("comment") or "").strip()
            others = history + [t for k, t in batch_texts.items() if k != pid]
            found = _problems({"comment": text}, post, others, rules)
            if found:
                problems[pid] = found
                continue
            batch_texts[pid] = text
            c.execute("UPDATE leads SET comment=?, comment_status='draft' WHERE id=?", (text, pid))
            accepted.append(pid)
        # same opening words on several comments reads like a bot, even when the rest differs
        openers: dict[str, list[int]] = {}
        for pid, text in batch_texts.items():
            openers.setdefault(" ".join(text.lower().split()[:2]), []).append(pid)
        for opener, ids in openers.items():
            if len(ids) >= 3:
                for pid in ids[1:]:
                    problems.setdefault(pid, []).append(
                        f"starts with “{opener}” like {len(ids) - 1} other comments; vary the opening"
                    )
                    accepted.remove(pid)
                    c.execute("UPDATE leads SET comment_status='planned' WHERE id=?", (pid,))
        c.commit()
    return {"accepted": accepted, "problems": problems}


def drafts(ids: list[int] | None = None) -> list[dict]:
    with closing(_conn()) as c:
        rows = c.execute("SELECT * FROM leads WHERE comment_status='draft' ORDER BY score DESC").fetchall()
    out = [_item(r) for r in rows]
    return [d for d in out if not ids or d["id"] in ids]


# ------------------------------------------------------------------ 2. approve


def approve(ids: list[int] | None = None) -> list[int]:
    chosen = [d["id"] for d in drafts(ids)]
    with closing(_conn()) as c:
        for pid in chosen:
            c.execute("UPDATE leads SET comment_status='approved' WHERE id=?", (pid,))
        c.commit()
    return chosen


# ------------------------------------------------------------------ 3. post


def _expire_stuck(c, now: float, timeout: float | None = None) -> list[int]:
    """Anything still 'posting' past its time limit is retried once, then given up on."""
    limit = config.COMMENT_ITEM_TIMEOUT if timeout is None else timeout
    gone = []
    for r in c.execute(
        "SELECT id, attempts FROM leads WHERE comment_status='posting' AND started < ?", (now - limit,)
    ).fetchall():
        new = "approved" if (r["attempts"] or 0) < MAX_ATTEMPTS else "failed"
        c.execute(
            "UPDATE leads SET comment_status=?, comment_note='timed out', finished=? WHERE id=?", (new, now, r["id"])
        )
        gone.append(r["id"])
    return gone


def next_item(
    now: float | None = None,
    rng: random.Random | None = None,
    sleep: Callable[[float], None] = time.sleep,
    max_wait: float = 90.0,
) -> dict | None:
    """The next approved comment to post. Frees stuck ones first and keeps a short pause between posts on a site."""
    with closing(_conn()) as c:
        t = time.time() if now is None else now
        _expire_stuck(c, t)
        c.commit()
        waiting = c.execute("SELECT * FROM leads WHERE comment_status='approved' ORDER BY score DESC, id").fetchall()
        if not waiting:
            return None
        # Posts that only live on the feed go first, while that feed is still open and scrolled to them; posts with
        # their own link can be opened any time after.
        row = sorted(waiting, key=lambda r: 0 if in_place(r) else 1)[0]
        site = platform_of(row["url"])[0]
        last = max(
            (
                r["finished"] or 0
                for r in c.execute(
                    "SELECT finished, url FROM leads WHERE comment_status IN ('posted','failed','skipped')"
                )
                if platform_of(r["url"])[0] == site
            ),
            default=0,
        )
        wait = max(0.0, min(max_wait, last + gap_seconds(rng) - t)) if last else 0.0
        if wait > 0:
            sleep(wait)
            t = t + wait
        c.execute(
            "UPDATE leads SET comment_status='posting', started=?, attempts=attempts+1 WHERE id=?", (t, row["id"])
        )
        c.commit()
        item = _item(row) | {"status": "posting", "attempts": (row["attempts"] or 0) + 1, "waited": round(wait)}
    if api_route(item["platform"], item["url"]):
        item["playbook"] = (
            "X is connected: post it with post_approved_comment(id) in ONE call. No browser or screen needed; it "
            "records the result itself, so don't call finish_comment."
        )
    else:
        item["playbook"] = _locate_hint(row) + PLAYBOOKS.get(item["platform"], PLAYBOOKS["web"])
    item["time_limit"] = config.COMMENT_ITEM_TIMEOUT
    return item


def api_route(platform: str, url: str) -> bool:
    """True when this approved comment can be posted by API instead of the screen (today: replies on X)."""
    if platform != "x":
        return False
    try:
        from .connectors import CONNECTORS
        from .connectors.social import tweet_id

        return bool(tweet_id(url)) and CONNECTORS["x"].connected()
    except Exception:
        return False


def post_by_api(post_id: int) -> tuple[bool, str]:
    """Post the approved text of a comment that next_comment handed out, through the connected account.

    Only the exact text the user approved goes out, only to the post it was approved for, and only while that item is
    being posted, so the batch approval is what allows it (no second approval per comment)."""
    with closing(_conn()) as c:
        row = c.execute("SELECT * FROM leads WHERE id=? AND comment_status='posting'", (post_id,)).fetchone()
    if row is None:
        return False, "That comment isn't the one being posted. Call next_comment first."
    item = _item(row)
    if not api_route(item["platform"], item["url"]):
        return False, "This one can't be posted by API; post it on the screen, then call finish_comment."
    from .connectors import CONNECTORS
    from .connectors.http import ApiError

    try:
        out = CONNECTORS["x"].post(item["comment"], reply_to=item["url"])
    except ApiError as e:
        finish(post_id, False, str(e)[:200])
        return False, str(e)
    finish(post_id, True, out[:200])
    return True, out


def finish(post_id: int, ok: bool, note: str = "", now: float | None = None) -> str:
    t = time.time() if now is None else now
    with closing(_conn()) as c:
        row = c.execute("SELECT attempts FROM leads WHERE id=? AND comment_status='posting'", (post_id,)).fetchone()
        if row is None:
            return "not being posted"
        if ok:
            status = "posted"
        else:
            status = "approved" if (row["attempts"] or 0) < MAX_ATTEMPTS else "failed"
        c.execute(
            "UPDATE leads SET comment_status=?, comment_note=?, finished=? WHERE id=?", (status, note[:300], t, post_id)
        )
        if ok:
            c.execute("UPDATE leads SET status='contacted' WHERE id=?", (post_id,))
        c.commit()
    return status


def skip(post_id: int, reason: str = "", now: float | None = None) -> None:
    with closing(_conn()) as c:
        c.execute(
            "UPDATE leads SET comment_status='skipped', comment_note=?, finished=? WHERE id=?",
            (reason[:300], time.time() if now is None else now, post_id),
        )
        c.commit()


def report() -> dict:
    with closing(_conn()) as c:
        rows = [
            _item(r)
            for r in c.execute(
                "SELECT * FROM leads WHERE comment_status IN ('draft','approved','posting','posted','failed','skipped') ORDER BY batch DESC, id"
            )
        ]
    counts: dict[str, int] = {}
    for r in rows:
        counts[r["status"]] = counts.get(r["status"], 0) + 1
    return {"counts": counts, "items": rows}


def step_allowance() -> int:
    """Extra agent steps a posting run needs: a 10-post batch cannot finish inside the usual 30."""
    with closing(_conn()) as c:
        n = c.execute("SELECT COUNT(*) FROM leads WHERE comment_status IN ('approved','posting')").fetchone()[0]
    return min(300, 25 + 12 * n) if n else 0
