"""
Read social feed posts (Facebook, LinkedIn, Instagram, X) from the browser as TEXT, without screenshots.

Chrome and Edge expose web pages to UI Automation. Feed posts are marked role="article", so one walk of the
window's tree gives every loaded post: its author, its words, when it was posted, and (when the page puts it in
the link) the post's own address. Nothing here clicks or types; scrolling is done by the caller.
"""

from __future__ import annotations

import logging
import re
import time
from dataclasses import dataclass, field
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse

from .platform_utils import IS_WINDOWS

logger = logging.getLogger(__name__)

# Links that point at one post (not a profile, a group's front page or a search page).
_POST_LINK = re.compile(
    r"/posts/|/permalink/|permalink\.php|story\.php|story_fbid=|/photo/?\?fbid=|/photo\.php|/videos/|/reel/|"
    r"/watch/\?v=|/p/[\w-]+|/feed/update/|/status/\d+|/comments/\w+",
    re.I,
)
_KEEP_QUERY = {"story_fbid", "id", "fbid", "set", "v"}
_MONTHS = "jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec"
_TIME = re.compile(
    r"^(just now|yesterday( at .*)?|\d{1,2}\s*(s|m|h|d|w|y|min|mins|hr|hrs|hours?|days?|weeks?|minutes?|seconds?)( ago)?"
    rf"|({_MONTHS})[a-z]*\.?\s+\d{{1,2}}\b.*|\d{{1,2}}\s+({_MONTHS})[a-z]*\b.*)$",
    re.I,
)
# Buttons and labels that every post has; they are not the post's words.
_CHROME = {
    "like", "comment", "share", "send", "follow", "join", "reply", "see more", "see less", "see translation",
    "most relevant", "all reactions:", "write a comment…", "write a comment...", "·", "…", "...", "hide post",
    "actions for this post", "comment as", "view more comments", "view more answers", "shared with public",
    "sponsored", "repost", "react", "celebrate", "support", "love", "insightful", "funny", "save", "more",
    "public", "edited", "author", "top contributor", "rising contributor", "new member", "admin", "moderator",
}
_CHROME_START = ("comment as ", "write a comment", "like:", "reactions:", "see who reacted", "view ", "write a public")
_COMMENT_ARTICLE = re.compile(r"^(comment|reply) (by|from) ", re.I)


@dataclass
class Post:
    author: str = ""
    posted: str = ""
    url: str = ""
    parts: list[str] = field(default_factory=list)
    rect: tuple[int, int, int, int] = (0, 0, 0, 0)

    @property
    def text(self) -> str:
        return " ".join(self.parts)[:1500]

    @property
    def key(self) -> str:
        return (self.author.lower() + "|" + " ".join(self.text.lower().split())[:120]).strip("|")

    def as_dict(self) -> dict:
        return {"author": self.author, "posted": self.posted, "url": self.url, "text": self.text}


def clean_post_url(url: str) -> str:
    """The post's own address without tracking junk, or '' if the link is not a post link."""
    url = (url or "").strip()
    if not url.lower().startswith("http") or not _POST_LINK.search(url):
        return ""
    p = urlparse(url)
    query = urlencode([(k, v) for k, v in parse_qsl(p.query) if k in _KEEP_QUERY])
    return urlunparse((p.scheme, p.netloc, p.path, "", query, ""))


def is_time(text: str) -> bool:
    return bool(_TIME.match((text or "").strip()))


def is_chrome(text: str) -> bool:
    low = (text or "").strip().lower()
    if len(low) < 2 or low in _CHROME or low.startswith(_CHROME_START):
        return True
    return bool(re.fullmatch(r"[\d.,]+[km]?( (comments?|shares?|reactions?|likes?|views?|replies))?", low))


def _contains(outer: tuple, inner: tuple) -> bool:
    return outer[0] <= inner[0] + 2 and outer[1] <= inner[1] + 2 and outer[2] >= inner[2] - 2 and outer[3] >= inner[3] - 2


def _rect(info) -> tuple[int, int, int, int]:
    try:
        r = info.rectangle
        return (int(r.left), int(r.top), int(r.right), int(r.bottom))
    except Exception:
        return (0, 0, 0, 0)


def _aria_role(info) -> str:
    try:
        return str(info.element.CurrentAriaRole or "").lower()
    except Exception:
        return ""


def _value(info) -> str:
    try:
        from pywinauto.uia_defines import get_elem_interface

        iface = get_elem_interface(info.element, "Value")
        return str(iface.CurrentValue or "") if iface else ""
    except Exception:
        return ""


def add_part(post: Post, text: str) -> None:
    """Add one piece of text to a post: the author and time go to their fields, buttons are dropped."""
    text = " ".join((text or "").split())
    if not text or is_chrome(text):
        return
    if not post.posted and is_time(text):
        post.posted = text
        return
    if not post.author and len(text) <= 80 and not post.parts:
        post.author = text
        return
    if text == post.author or (post.parts and post.parts[-1] == text):
        return
    if post.parts and text in post.parts[-1]:
        return  # a link's name repeating the text inside it
    post.parts.append(text)


def read_posts(hwnd: int, budget: float = 3.0, max_posts: int = 40) -> tuple[list[Post], str]:
    """Every feed post the browser has loaded in this window, plus the page's address (from the address bar)."""
    if not IS_WINDOWS or not hwnd:
        return [], ""
    try:
        from pywinauto.uia_element_info import UIAElementInfo
    except Exception:
        return [], ""
    deadline = time.monotonic() + budget
    posts: list[Post] = []
    page_url = ""
    current: Post | None = None
    skip_rect: tuple | None = None  # a comment inside a post: its own text is not the post's words
    try:
        root = UIAElementInfo(hwnd)
        walker = getattr(root, "iter_descendants", None)
        nodes = walker() if walker else root.descendants()
        for info in nodes:
            if time.monotonic() > deadline or len(posts) > max_posts:
                break
            try:
                ctype = info.control_type
                name = (info.name or "").strip()
            except Exception:
                continue
            if not page_url and ctype == "Edit" and "address" in name.lower():
                page_url = _value(info).strip()
                if page_url and not page_url.lower().startswith("http"):
                    page_url = "https://" + page_url
                continue
            if ctype in ("Group", "Custom", "ListItem") and _aria_role(info) == "article":
                rect = _rect(info)
                if _COMMENT_ARTICLE.match(name) or (current and _contains(current.rect, rect)):
                    skip_rect = rect
                    continue
                current = Post(rect=rect)
                posts.append(current)
                skip_rect = None
                if name and not _COMMENT_ARTICLE.match(name) and len(name) <= 80:
                    current.author = name
                continue
            if current is None:
                continue
            rect = _rect(info)
            if not _contains(current.rect, rect):
                continue
            if skip_rect and _contains(skip_rect, rect):
                continue
            if ctype == "Hyperlink":
                link = clean_post_url(_value(info))
                if link and not current.url:
                    current.url = link
                add_part(current, name)
            elif ctype in ("Text", "Heading") or (ctype == "Group" and name and len(name) > 30):
                add_part(current, name)
    except Exception:
        logger.debug("feed read failed", exc_info=True)
    good = [p for p in posts if len(p.text) >= 15]
    return good, page_url


def matches(post: Post, keywords: list[str]) -> bool:
    if not keywords:
        return True
    low = post.text.lower()
    return any(k in low for k in keywords)


def parse_keywords(text: str) -> list[str]:
    return [k.strip().lower() for k in re.split(r"[,;|\n]", text or "") if len(k.strip()) >= 3]
