"""Tools for commenting on many posts at once. See outreach.py for how the phases fit together."""

from __future__ import annotations

from .. import config, outreach
from ..autonomy import HardConfirm
from . import ToolResult, tool

_RULES = (
    "Write ONE comment per post, all in one go. Each must: be about what THAT post actually says (name a detail "
    "from it), add something useful or ask a real question, read like a person wrote it (no template, no "
    "'Great post!'), be different in wording and opening from every other comment, and follow the user's own "
    "instructions exactly (language, tone, length, emojis). No links, no self-promotion."
)


def _short(text: str, n: int = 70) -> str:
    text = " ".join((text or "").split())
    return text if len(text) <= n else text[: n - 1] + "…"


@tool(
    "plan_comments",
    "Step 1 of commenting on many posts. Picks the best, freshest saved posts that have a link and have not been "
    "commented on yet, and returns them so you can write all the comments in one go. Use find_leads first if "
    "there are no saved posts (for Facebook, Instagram or any feed on screen, use save_screen_leads instead). "
    "Then call save_comments once with every comment.",
    {
        "count": {"type": "integer", "description": "How many posts (the user's number, up to 25)"},
        "platform": {"type": "string", "description": "Optional: hn, reddit, linkedin, x, facebook or instagram"},
        "max_age_days": {"type": "integer", "description": "Only posts newer than this (default 14)"},
        "ids": {
            "type": "array",
            "items": {"type": "integer"},
            "description": "Exactly these saved posts (the ids read_feed or save_screen_leads gave). Use this "
            "after reading a feed so old leads from other sites don't get mixed in.",
        },
    },
    category="leads",
)
def plan_comments(count: int = 10, platform: str = "", max_age_days: int = 14, ids: list | None = None) -> ToolResult:
    chosen = [int(i) for i in ids] if ids else None
    posts = outreach.plan(len(chosen) if chosen else count, platform, max_age_days, ids=chosen)
    if not posts:
        return ToolResult(
            "No fresh posts with a link are saved. Run find_leads (with refresh) first, or widen max_age_days.",
            ok=False,
        )
    body = "\n\n".join(
        f"[{p['id']}] {p['platform']} | {p['company'] or '?'} | {p['title']}\n{p['url']}\nposted {p['posted'] or '?'}, "
        f"max {p['limit']} characters\n{p['excerpt']}"
        for p in posts
    )
    return ToolResult(
        f"{len(posts)} posts to comment on.\n{_RULES}\n\n{body}\n\nNow write the comments and call save_comments once."
    )


@tool(
    "save_screen_leads",
    "Save posts you READ ON THE SCREEN (a Facebook group or search feed, Instagram, a LinkedIn feed: sites find_leads "
    "can't search) so plan_comments can use them, or just to keep them as leads. Read the visible posts first "
    "(read_feed does reading, scrolling and saving in one go; use this only if that fails), then save them all in ONE call. Copy each post's own words; "
    "never invent them. If a post's own link isn't shown, leave url empty and pass the page's address as page_url.",
    {
        "items": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "author": {"type": "string", "description": "Who posted it, as shown"},
                    "text": {"type": "string", "description": "The post's own words (at least the first sentences)"},
                    "url": {"type": "string", "description": "The post's own link, if visible"},
                    "posted": {"type": "string", "description": "When, as shown (e.g. '2h', 'Yesterday')"},
                },
                "required": ["author", "text"],
            },
        },
        "page_url": {"type": "string", "description": "Address of the page the posts are on (from the address bar)"},
    },
    ["items"],
    category="leads",
    mutates=True,
)
def save_screen_leads(items: list, page_url: str = "") -> ToolResult:
    out = outreach.save_seen_posts([dict(i) for i in items], page_url)
    lines = [f"Saved {len(out['saved'])} post(s) as leads (ids {', '.join(map(str, out['saved'])) or 'none'})."]
    lines += out["problems"]
    if out["saved"]:
        lines.append(f"To comment on them: plan_comments(ids={out['saved']}) next.")
    return ToolResult("\n".join(lines), ok=bool(out["saved"]))


@tool(
    "save_comments",
    "Step 2. Save the comments you wrote for the planned posts, all in one call. Each is checked: different from "
    "the others, about that post, the right length, and following the user's rules. Anything that fails comes back "
    "with the reason; rewrite only those and call this again.",
    {
        "items": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {"id": {"type": "integer"}, "comment": {"type": "string"}},
                "required": ["id", "comment"],
            },
        },
        "instruction": {
            "type": "string",
            "description": "The user's own words about the comments (e.g. 'friendly, under 30 words, no emojis'), copied exactly",
        },
    },
    ["items"],
    category="leads",
    mutates=True,
)
def save_comments(items: list, instruction: str = "") -> ToolResult:
    result = outreach.save_drafts([dict(i) for i in items], instruction)
    lines = [f"Saved {len(result['accepted'])} comment(s)."]
    for pid, why in result["problems"].items():
        lines.append(f"[{pid}] rewrite: " + "; ".join(why))
    todo = outreach.drafts()
    if not result["problems"]:
        lines.append(
            "All saved. Show the user the comments (post number, then the text) and ask to post them, or edit any. "
            + (
                "When they agree, call approve_comments."
                if config.COMMENT_REVIEW
                else "Review is off: call approve_comments now."
            )
        )
    return ToolResult("\n".join(lines) + f"\n({len(todo)} drafts waiting.)", ok=not result["problems"])


@tool("show_comment_drafts", "List the saved comment drafts so the user can read them.", category="leads")
def show_comment_drafts() -> str:
    rows = outreach.drafts()
    return (
        "\n".join(f"[{d['id']}] ({d['platform']}) {d['title'][:60]}\n    {d['comment']}" for d in rows)
        or "No drafts saved."
    )


def _confirm_approve(args: dict):
    if not config.COMMENT_REVIEW:
        return None
    rows = outreach.drafts(args.get("ids") or None)
    if not rows:
        return None
    lines = "\n".join(f"#{d['id']} {d['platform']}: {_short(d['comment'])}" for d in rows[:10])
    return HardConfirm(f"Post {len(rows)} comment(s) from your accounts?\n{lines}")


@tool(
    "approve_comments",
    "Step 3. Release the saved drafts for posting. The user is asked to approve the batch (unless they switched "
    "review off). Only call this after the user agreed, or when their original instruction said to post without "
    "asking.",
    {"ids": {"type": "array", "items": {"type": "integer"}, "description": "Omit to approve every draft"}},
    category="leads",
    mutates=True,
    confirm=_confirm_approve,
)
def approve_comments(ids: list | None = None) -> str:
    chosen = outreach.approve([int(i) for i in ids] if ids else None)
    return (
        f"Approved {len(chosen)} comment(s). Now post them one at a time with next_comment."
        if chosen
        else "Nothing to approve."
    )


@tool(
    "next_comment",
    "Step 4, repeated. Gives the next approved post and its ready comment, with the steps for that site. Keeps a "
    "short pause between posts on the same site, so it may take a few seconds to answer. When it says nothing is "
    "left, you are done: call comment_report.",
    category="leads",
    mutates=True,
)
def next_comment() -> ToolResult:
    item = outreach.next_item()
    if item is None:
        return ToolResult("No approved comments are waiting. Call comment_report and tell the user how it went.")
    return ToolResult(
        f"POST THIS ONE (post {item['id']}, attempt {item['attempts']}, {item['time_limit']} seconds allowed):\n"
        f"{item['url']}\n\nComment, paste it exactly, do not change it:\n{item['comment']}\n\n{item['playbook']}\n"
        "Check that the comment appears on the page, then call finish_comment. If the site shows a captcha, a login "
        "page, a rate limit or an error you can't clear in a few actions, call skip_comment and move on. Never try to "
        "get around a captcha or a limit."
    )


@tool(
    "post_approved_comment",
    "Post the comment next_comment just gave you through the connected account's API (only when next_comment says "
    "so, e.g. replies on X). Sends exactly the approved text to exactly that post, and records the result.",
    {"id": {"type": "integer"}},
    ["id"],
    category="leads",
    mutates=True,
)
def post_approved_comment(id: int) -> ToolResult:  # noqa: A002
    ok, text = outreach.post_by_api(int(id))
    return ToolResult(f"{text}\nCall next_comment for the next one." if ok else text, ok=ok)


@tool(
    "finish_comment",
    "Record the result of the comment you just tried to post. ok=true only if you saw it appear on the page.",
    {
        "id": {"type": "integer"},
        "ok": {"type": "boolean"},
        "note": {"type": "string", "description": "What you saw, in a few words"},
    },
    ["id", "ok"],
    category="leads",
    mutates=True,
)
def finish_comment(id: int, ok: bool, note: str = "") -> str:  # noqa: A002
    status = outreach.finish(id, ok, note)
    if status == "approved":
        return "Not posted. It will be offered once more by next_comment. Call next_comment."
    return f"Recorded: {status}. Call next_comment for the next one."


@tool(
    "skip_comment",
    "Give up on one post (captcha, login wall, rate limit, page error) and move on. Say why.",
    {"id": {"type": "integer"}, "reason": {"type": "string"}},
    ["id", "reason"],
    category="leads",
    mutates=True,
)
def skip_comment(id: int, reason: str) -> str:  # noqa: A002
    outreach.skip(id, reason)
    return "Skipped. Call next_comment for the next one."


@tool("comment_report", "The final numbers for the comments: posted, failed, skipped, still waiting.", category="leads")
def comment_report() -> str:
    rep = outreach.report()
    head = ", ".join(f"{n} {k}" for k, n in sorted(rep["counts"].items())) or "nothing yet"
    rows = "\n".join(
        f"[{i['id']}] {i['status']}: {i['url']}" + (f" ({i['note']})" if i["note"] else "") for i in rep["items"]
    )
    return f"{head}\n{rows}"


def _post_line(pid, p) -> str:
    where = p.url or "(no own link: comment on it in place on the feed page)"
    return f"[{pid}] {p.author or '?'} · {p.posted or '?'} · {where}\n{_short(p.text, 420)}"


def _memory_hints() -> list[str]:
    """What the user told Zuvo before about clients/jobs/work, from long-term memory (best effort)."""
    try:
        from .. import memories

        rows = memories.search(
            "clients jobs work remote onsite location want avoid prefer", limit=3, kinds=("preference", "fact")
        )
        return [r["text"][:160] for r in rows]
    except Exception:
        return []


@tool(
    "read_feed",
    "FASTEST way to collect posts from a feed that is open in the browser (Facebook search or group, LinkedIn, "
    "Instagram, X). Reads the posts as text (no screenshots), keeps scrolling by itself until it has `count` posts "
    "that really FIT what the user wants (a client who needs their work, or a job they'd take; people selling their "
    "own services are dropped), ranks them, and saves the good ones as leads in ONE call. Stops at the end of the "
    "feed. Returns each post's id, fit score and reason, and other searches to try when the feed is thin. "
    "Next: plan_comments(ids=[...]) or draft_outreach; every message still needs the user's review.",
    {
        "count": {"type": "integer", "description": "How many fitting posts to collect (the user's number, up to 25)"},
        "keywords": {
            "type": "string",
            "description": "Comma-separated words a fitting post contains, e.g. 'react, website, shopify'. Empty = "
            "judge every post by fit alone.",
        },
        "looking_for": {
            "type": "string",
            "description": "'clients' (people who need the user's work), 'jobs' (job posts for the user) or 'both'. "
            "Empty = what the user saved.",
        },
        "min_fit": {"type": "integer", "description": "Lowest fit score (0-100) to keep; default 50"},
        "max_scrolls": {"type": "integer", "description": "Most scrolls before giving up (default 15, up to 30)"},
    },
    category="leads",
    ui_thread=True,
    mutates=True,
)
def read_feed(
    count: int = 10, keywords: str = "", max_scrolls: int = 15, looking_for: str = "", min_fit: int | None = None
) -> ToolResult:
    import time as _time

    from .. import actuator, feedread, fit, headsup, winapi

    win = winapi.bring_work_window_forward()
    if not win:
        return ToolResult("No browser window is open. Open the feed first.", ok=False)
    count = max(1, min(25, int(count or 10)))
    max_scrolls = max(0, min(30, int(max_scrolls if max_scrolls is not None else 15)))
    min_fit = max(0, min(100, int(min_fit if min_fit is not None else fit.GOOD)))
    words = feedread.parse_keywords(keywords)
    want = fit.load_want()
    if looking_for:
        want.goal = fit._norm_goal(looking_for)
    learned = fit.learn()
    seen: dict[str, feedread.Post] = {}
    scores: dict[str, fit.Fit] = {}
    page_url, scrolls, stale = "", 0, 0
    left, top, right, bottom = win.rect
    cx, cy = (left + right) // 2, top + (bottom - top) * 2 // 3

    def good() -> list[feedread.Post]:
        return [p for p in seen.values() if feedread.matches(p, words) and scores[p.key].score >= min_fit]

    while True:
        posts, url = feedread.read_posts(win.hwnd, budget=3.0)
        page_url = page_url or url
        fresh = 0
        for p in posts:
            old = seen.get(p.key)
            if old is None:
                seen[p.key] = p
                scores[p.key] = fit.fit(want, p.text, posted=p.posted, learned=learned)
                fresh += 1
            elif p.url and not old.url:
                old.url = p.url
        stale = 0 if fresh else stale + 1
        if len(good()) >= count or scrolls >= max_scrolls:
            break
        if scrolls >= 2 and not seen:
            break  # this page doesn't mark its posts; fall back to plain text below
        if stale >= 3:
            break  # three scrolls with nothing new: the end of the feed, or it stopped loading
        actuator.scroll(-12 * 120, cx, cy)
        scrolls += 1
        _time.sleep(0.8)  # the feed loads the next posts
    if not seen:
        text = headsup.read_window_text(win.hwnd, budget=2.5, max_chars=12000)
        if not text.strip():
            return ToolResult(
                f"'{win.title}' doesn't expose its posts as text. Take one screenshot, read the posts from it and "
                "save them with save_screen_leads.",
                ok=False,
            )
        return ToolResult(
            f"Couldn't split '{win.title}' into posts, so here is its text (page {page_url or '?'}). Pick the posts "
            f"that fit and save them in ONE save_screen_leads call with page_url. Skip people selling their own "
            f"services. You want: {want.summary()}.\n{text[-12000:]}"
        )
    hits = sorted(good(), key=lambda p: -scores[p.key].score)[:count]
    saved: list[tuple[int, feedread.Post]] = []
    problems: list[str] = []
    for p in hits:
        f = scores[p.key]
        res = outreach.save_seen_posts([{**p.as_dict(), "score": max(1, f.score), "why": f.why}], page_url)
        if res["saved"]:
            saved.append((res["saved"][0], p))
        problems += res["problems"][:1]
    rest = [p for p in seen.values() if p not in hits]
    why_not = {
        "selling their own services / looking for work": sum(scores[p.key].intent == "selling" for p in rest),
        "not asking for anything": sum(scores[p.key].intent == "other" for p in rest),
        "missing your keywords": sum(not feedread.matches(p, words) for p in rest),
    }
    skipped = ", ".join(f"{n} {k}" for k, n in why_not.items() if n)
    end = " (reached the end of the feed)" if stale >= 3 else ""
    lines = [
        f"You want: {want.summary()}."
        + ("" if want.known else " I don't know what the user offers yet: ask them, then call set_lead_profile."),
        f"Read {len(seen)} posts in {scrolls} scroll(s){end}; {len(hits)} fit (score {min_fit}+)"
        + (f" and match '{keywords}'" if words else "")
        + f". Saved as leads: ids {', '.join(str(i) for i, _ in saved) or 'none'}. Page: {page_url or '?'}",
    ]
    extra = len(good()) - len(hits)
    if extra > 0:
        lines.append(f"{extra} more fit but you asked for {count}; call read_feed with a bigger count to keep them.")
    if skipped:
        lines.append(f"Left out {len(rest) - max(0, extra)}: {skipped}.")
    hints = _memory_hints()
    if hints:
        lines.append("From what the user told me before (check these still apply): " + " | ".join(hints))
    lines += problems[:3]
    lines += [f"{_post_line(pid, p)}\nfit {scores[p.key].score}: {scores[p.key].why}" for pid, p in saved]
    maybe = sorted((p for p in rest if fit.MAYBE <= scores[p.key].score < min_fit), key=lambda p: -scores[p.key].score)
    if maybe:
        lines.append(
            "Close but not saved: "
            + " | ".join(f"{p.author or '?'}: {_short(p.text, 80)} ({scores[p.key].score}: {scores[p.key].why})" for p in maybe[:3])
        )
    if len(hits) < count:
        tips = fit.suggest_queries(want, tried=words)
        lines.append(
            f"Only {len(hits)} of {count} good ones here. Search the site again with: "
            + "; ".join(f"'{q}'" for q in tips)
            + ", then call read_feed again. Don't pad the list with posts that don't fit."
        )
    lines.append(
        "Next: plan_comments(ids=[...]) or draft_outreach(id). Every message is shown to the user for review before "
        "anything is sent. When the user says a lead is not for them, update_lead(id, 'skip'); kept ones "
        "'interesting'. That teaches the scoring."
    )
    return ToolResult("\n\n".join(lines), ok=bool(saved))
