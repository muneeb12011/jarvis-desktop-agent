"""Social accounts by API: Facebook Page + Instagram (Meta Graph API), X, LinkedIn.

An API call is one request that either works or says why, where the screen route is a dozen clicks, screenshots and
model calls. So when one of these is connected Zuvo uses it for the user's OWN accounts: publish a post, read the
comments and messages people left, reply to them, see how posts did.

What the platforms do NOT allow by API, and so still goes through the screen (with the batch comment flow):
commenting on other people's posts in Facebook groups, on Instagram or on LinkedIn, and searching Facebook.
X is the exception: a reply to any public post works by API (x_post with reply_to).

Every action that reaches other people (publish, reply, comment, send a message) always asks first, even in
"work without asking" mode, and the approval card shows the exact text and where it goes.
"""

from __future__ import annotations

import re
from typing import Any

from .base import Action, Connector, Field
from .http import Api, ApiError

S = {"type": "string"}
INT = {"type": "integer"}
GRAPH = "https://graph.facebook.com/v21.0"


def _short(text: str, n: int = 300) -> str:
    text = " ".join(str(text or "").split())
    return text if len(text) <= n else text[: n - 1] + "…"


def _limit(value: Any, default: int = 10, high: int = 50) -> int:
    try:
        return max(1, min(high, int(value or default)))
    except (TypeError, ValueError):
        return default


def _text(value: str, field: str = "text", most: int = 5000) -> str:
    text = str(value or "").strip()
    if not text:
        raise ApiError(f"Nothing to post: {field} is empty.")
    if len(text) > most:
        raise ApiError(f"That's {len(text)} characters; the limit here is {most}. Shorten it.")
    return text


# ====================================================================== Facebook Page + Instagram


class Meta(Connector):
    id = "meta"
    name = "Facebook & Instagram"
    blurb = (
        "Post on your Facebook Page and Instagram business account, read and reply to comments and Page messages, "
        "and see how posts did."
    )
    category = "Social"
    docs_url = "https://developers.facebook.com/tools/explorer/"
    steps = [
        "developers.facebook.com > My Apps > Create app (type Business).",
        "Open Tools > Graph API Explorer, pick your app, then 'Get Page Access Token' and choose your Page.",
        "Tick: pages_show_list, pages_read_engagement, pages_manage_posts, pages_read_user_content, "
        "pages_manage_engagement, pages_messaging, instagram_basic, instagram_content_publish, "
        "instagram_manage_comments.",
        "For a token that doesn't expire in an hour, exchange it in the Access Token Debugger ('Extend'), then "
        "fetch the Page token again. Paste the PAGE token here.",
        "Instagram works when your Instagram is a business or creator account linked to that Page.",
    ]
    fields = [
        Field("token", "Page access token", placeholder="EAAG..."),
        Field("page_id", "Page ID", secret=False, optional=True, placeholder="found automatically"),
        Field("ig_id", "Instagram account ID", secret=False, optional=True, placeholder="found automatically"),
    ]
    keywords = r"\b(facebook|fb|instagram|insta|ig|my page|page (posts?|inbox|messages)|reels?)\b"

    def make_api(self, creds: dict) -> Api:
        return Api("Facebook", GRAPH, auth=lambda: {"Authorization": f"Bearer {self.creds().get('token', '')}"})

    def _get(self, path: str, token: str = "", **params) -> Any:
        if token:  # while connecting: the key being tried, not the saved one
            return self.api.get(path, params=params, auth=False, headers={"Authorization": f"Bearer {token}"})
        return self.api.get(path, params=params)

    def check(self, creds: dict) -> str:
        me = self._get("me", token=creds.get("token", ""), fields="id,name")
        return me.get("name") or "your Page"

    def prepare(self, creds: dict) -> dict:
        tok = creds.get("token", "")
        if not creds.get("page_id"):
            me = self._get("me", token=tok, fields="id")
            creds = {**creds, "page_id": str(me.get("id", ""))}
        if not creds.get("ig_id") and creds.get("page_id"):
            try:
                page = self._get(creds["page_id"], token=tok, fields="instagram_business_account")
                ig = (page.get("instagram_business_account") or {}).get("id")
                if ig:
                    creds = {**creds, "ig_id": str(ig)}
            except ApiError:
                pass  # Facebook still works without Instagram
        return creds

    def _page(self) -> str:
        pid = self.creds().get("page_id", "")
        if not pid:
            raise ApiError("I don't know your Page yet. Press Test in Settings > Connections.", reconnect=True)
        return pid

    def _ig(self) -> str:
        ig = self.creds().get("ig_id", "")
        if not ig:
            raise ApiError(
                "No Instagram business account is linked to this Page. Link it in Instagram (Settings > Account "
                "type > Business, then connect the Page) and press Test again."
            )
        return ig

    # -- Facebook
    def page_posts(self, limit: int = 10) -> str:
        res = self._get(
            f"{self._page()}/posts",
            fields="id,message,created_time,permalink_url,comments.summary(true).limit(0),reactions.summary(true).limit(0)",
            limit=_limit(limit),
        )
        rows = res.get("data") or []
        if not rows:
            return "No posts on the Page yet."
        return "\n".join(
            f"- [{p['id']}] {p.get('created_time', '')[:10]} | {(p.get('comments') or {}).get('summary', {}).get('total_count', 0)} "
            f"comments, {(p.get('reactions') or {}).get('summary', {}).get('total_count', 0)} reactions | "
            f"{_short(p.get('message') or '(no text)', 160)} | {p.get('permalink_url', '')}"
            for p in rows
        )

    def comments(self, post_id: str, limit: int = 25) -> str:
        res = self._get(
            f"{post_id}/comments", fields="id,from,message,created_time", limit=_limit(limit, 25, 100), order="reverse_chronological"
        )
        rows = res.get("data") or []
        if not rows:
            return "No comments on that post."
        return "\n".join(
            f"- [{c['id']}] {(c.get('from') or {}).get('name', 'someone')} ({c.get('created_time', '')[:16]}): "
            f"{_short(c.get('message'), 400)}"
            for c in rows
        )

    def reply_comment(self, comment_id: str, text: str) -> str:
        res = self.api.post(f"{comment_id}/comments", {"message": _text(text, most=8000)})
        return f"Replied on Facebook (comment {res.get('id', '?')})."

    def publish(self, message: str, link: str = "") -> str:
        body = {"message": _text(message, "message", 60000)}
        if link:
            if not re.match(r"https?://", link):
                raise ApiError("The link must start with http:// or https://.")
            body["link"] = link
        res = self.api.post(f"{self._page()}/feed", body)
        return f"Posted on your Facebook Page (post {res.get('id', '?')})."

    def inbox(self, limit: int = 10) -> str:
        res = self._get(
            f"{self._page()}/conversations",
            fields="participants,updated_time,messages.limit(1){message,from,created_time}",
            limit=_limit(limit, 10, 25),
        )
        rows = res.get("data") or []
        if not rows:
            return "No Page messages."
        out = []
        page = self._page()
        for conv in rows:
            people = [p for p in (conv.get("participants") or {}).get("data", []) if p.get("id") != page]
            last = ((conv.get("messages") or {}).get("data") or [{}])[0]
            who = people[0] if people else {}
            out.append(
                f"- {who.get('name', '?')} (psid {who.get('id', '?')}, {conv.get('updated_time', '')[:16]}): "
                f"{_short(last.get('message'), 300)}"
            )
        return "\n".join(out)

    def send_message(self, psid: str, text: str) -> str:
        body = {"recipient": {"id": psid}, "messaging_type": "RESPONSE", "message": {"text": _text(text, most=2000)}}
        try:
            self.api.post(f"{self._page()}/messages", body)
        except ApiError as e:
            if "24" in str(e) or "outside" in str(e).lower():
                raise ApiError(
                    "Facebook only lets a Page message someone within 24 hours of their last message to you."
                ) from None
            raise
        return "Message sent from your Page."

    # -- Instagram
    def ig_media(self, limit: int = 10) -> str:
        res = self._get(
            f"{self._ig()}/media", fields="id,caption,permalink,timestamp,comments_count,like_count", limit=_limit(limit)
        )
        rows = res.get("data") or []
        if not rows:
            return "No Instagram posts yet."
        return "\n".join(
            f"- [{m['id']}] {m.get('timestamp', '')[:10]} | {m.get('like_count', 0)} likes, {m.get('comments_count', 0)} "
            f"comments | {_short(m.get('caption') or '(no caption)', 160)} | {m.get('permalink', '')}"
            for m in rows
        )

    def ig_comments(self, media_id: str, limit: int = 25) -> str:
        res = self._get(f"{media_id}/comments", fields="id,text,username,timestamp", limit=_limit(limit, 25, 100))
        rows = res.get("data") or []
        if not rows:
            return "No comments on that Instagram post."
        return "\n".join(
            f"- [{c['id']}] @{c.get('username', '?')} ({c.get('timestamp', '')[:16]}): {_short(c.get('text'), 400)}"
            for c in rows
        )

    def ig_reply(self, comment_id: str, text: str) -> str:
        res = self.api.post(f"{comment_id}/replies", {"message": _text(text, most=2200)})
        return f"Replied on Instagram (comment {res.get('id', '?')})."

    def ig_publish(self, image_url: str, caption: str = "") -> str:
        if not re.match(r"https://", image_url or ""):
            raise ApiError("Instagram needs the picture at a public https:// address (it fetches it from there).")
        ig = self._ig()
        made = self.api.post(f"{ig}/media", {"image_url": image_url, "caption": str(caption or "")[:2200]})
        cid = made.get("id")
        if not cid:
            raise ApiError("Instagram didn't accept the picture.")
        res = self.api.post(f"{ig}/media_publish", {"creation_id": cid})
        return f"Posted on Instagram (post {res.get('id', '?')})."

    def actions(self) -> list[Action]:
        acts = [
            Action("fb_page_posts", "The Facebook Page's recent posts with comment and reaction counts.", self.page_posts, {"limit": INT}),
            Action(
                "fb_comments",
                "Comments people left on one of the Page's posts (post id from fb_page_posts).",
                self.comments,
                {"post_id": S, "limit": INT},
                ["post_id"],
                external=True,
            ),
            Action(
                "fb_reply_comment",
                "Reply to a comment on the Page's post, as the Page.",
                self.reply_comment,
                {"comment_id": S, "text": S},
                ["comment_id", "text"],
                approval="always",
                preview=lambda a: f"Reply on Facebook as your Page?\n\n{_short(a.get('text'), 600)}",
            ),
            Action(
                "fb_publish_post",
                "Publish a post on the user's Facebook Page (optionally with a link).",
                self.publish,
                {"message": S, "link": S},
                ["message"],
                approval="always",
                preview=lambda a: f"Post on your Facebook Page?\n\n{_short(a.get('message'), 800)}"
                + (f"\nLink: {a['link']}" if a.get("link") else ""),
            ),
            Action(
                "fb_page_inbox",
                "Recent Messenger conversations with the Page: who wrote and their last message.",
                self.inbox,
                {"limit": INT},
                external=True,
            ),
            Action(
                "fb_send_message",
                "Reply to someone who messaged the Page (psid from fb_page_inbox). Only within 24 hours of their message.",
                self.send_message,
                {"psid": S, "text": S},
                ["psid", "text"],
                approval="always",
                preview=lambda a: f"Send this from your Page on Messenger?\n\n{_short(a.get('text'), 600)}",
            ),
        ]
        if self.creds().get("ig_id"):
            acts += [
                Action("ig_media", "The Instagram account's recent posts with like and comment counts.", self.ig_media, {"limit": INT}),
                Action(
                    "ig_comments",
                    "Comments on one Instagram post (id from ig_media).",
                    self.ig_comments,
                    {"media_id": S, "limit": INT},
                    ["media_id"],
                    external=True,
                ),
                Action(
                    "ig_reply_comment",
                    "Reply to a comment on the user's own Instagram post.",
                    self.ig_reply,
                    {"comment_id": S, "text": S},
                    ["comment_id", "text"],
                    approval="always",
                    preview=lambda a: f"Reply on Instagram?\n\n{_short(a.get('text'), 600)}",
                ),
                Action(
                    "ig_publish_photo",
                    "Publish a photo post on Instagram. The picture must be at a public https:// address.",
                    self.ig_publish,
                    {"image_url": S, "caption": S},
                    ["image_url"],
                    approval="always",
                    preview=lambda a: f"Post this on Instagram?\nPicture: {a.get('image_url', '')}\n\n{_short(a.get('caption'), 800)}",
                ),
            ]
        return acts


# ====================================================================== X


def tweet_id(value: str) -> str:
    """'https://x.com/someone/status/123' or '123' -> '123'; '' if it isn't one."""
    value = str(value or "").strip()
    m = re.search(r"/status(?:es)?/(\d{5,25})", value) or re.fullmatch(r"(\d{5,25})", value)
    return m.group(1) if m else ""


class X(Connector):
    id = "x"
    name = "X (Twitter)"
    blurb = "Post and reply on X, read your mentions and search recent posts."
    category = "Social"
    docs_url = "https://developer.x.com/en/portal/dashboard"
    steps = [
        "developer.x.com > Developer Portal > create a Project and App (posting works on the Free plan; search and "
        "mentions need Basic or higher).",
        "App settings > User authentication: OAuth 2.0, type 'Web App', scopes tweet.read tweet.write users.read "
        "offline.access.",
        "Generate a user access token for your own account (OAuth 2.0) and paste it here.",
    ]
    fields = [Field("token", "User access token (OAuth 2.0)", placeholder="paste the token")]
    keywords = r"\b(x\.com|twitter|tweets?|retweet|on x|my x|x posts?|mentions)\b"

    def make_api(self, creds: dict) -> Api:
        return Api("X", "https://api.x.com/2", auth=lambda: {"Authorization": f"Bearer {self.creds().get('token', '')}"})

    def check(self, creds: dict) -> str:
        me = self.api.get("users/me", auth=False, headers={"Authorization": f"Bearer {creds.get('token', '')}"})
        return "@" + ((me.get("data") or {}).get("username") or "you")

    def _me(self) -> str:
        return str((self.api.get("users/me").get("data") or {}).get("id", ""))

    def post(self, text: str, reply_to: str = "") -> str:
        body: dict[str, Any] = {"text": _text(text, most=280 if not reply_to else 280)}
        if reply_to:
            tid = tweet_id(reply_to)
            if not tid:
                raise ApiError("reply_to must be a post link (x.com/.../status/123) or its number.")
            body["reply"] = {"in_reply_to_tweet_id": tid}
        res = self.api.post("tweets", body)
        pid = (res.get("data") or {}).get("id", "?")
        return f"{'Replied' if reply_to else 'Posted'} on X: https://x.com/i/status/{pid}"

    def _list(self, res: dict) -> str:
        users = {u["id"]: u.get("username", "?") for u in (res.get("includes") or {}).get("users", [])}
        rows = res.get("data") or []
        if not rows:
            return "Nothing found."
        return "\n".join(
            f"- [{t['id']}] @{users.get(t.get('author_id'), '?')} ({t.get('created_at', '')[:16]}): {_short(t.get('text'), 280)} "
            f"| https://x.com/i/status/{t['id']}"
            for t in rows
        )

    def search(self, query: str, limit: int = 10) -> str:
        res = self.api.get(
            "tweets/search/recent",
            params={
                "query": query,
                "max_results": max(10, min(100, _limit(limit, 10, 100))),
                "tweet.fields": "author_id,created_at",
                "expansions": "author_id",
                "user.fields": "username",
            },
        )
        return self._list(res)

    def mentions(self, limit: int = 10) -> str:
        res = self.api.get(
            f"users/{self._me()}/mentions",
            params={
                "max_results": max(5, min(100, _limit(limit, 10, 100))),
                "tweet.fields": "author_id,created_at",
                "expansions": "author_id",
                "user.fields": "username",
            },
        )
        return self._list(res)

    def actions(self) -> list[Action]:
        return [
            Action(
                "x_post",
                "Post on X, or reply to a post (reply_to = its link or id). Up to 280 characters.",
                self.post,
                {"text": S, "reply_to": S},
                ["text"],
                approval="always",
                preview=lambda a: (f"Reply on X to {a['reply_to']}?" if a.get("reply_to") else "Post on X?")
                + f"\n\n{_short(a.get('text'), 300)}",
            ),
            Action(
                "x_search",
                "Search public posts on X from the last 7 days (X's search syntax, e.g. 'need a web developer -is:retweet').",
                self.search,
                {"query": S, "limit": INT},
                ["query"],
                external=True,
            ),
            Action("x_mentions", "Recent posts that mention the user on X.", self.mentions, {"limit": INT}, external=True),
        ]


# ====================================================================== LinkedIn


class LinkedIn(Connector):
    id = "linkedin"
    name = "LinkedIn"
    blurb = "Publish posts on your LinkedIn profile."
    category = "Social"
    docs_url = "https://www.linkedin.com/developers/apps"
    steps = [
        "linkedin.com/developers > Create app (any company page works for the app itself).",
        "Products: add 'Share on LinkedIn' and 'Sign In with LinkedIn using OpenID Connect'.",
        "Auth > OAuth 2.0 tools > Create token with scopes openid, profile, w_member_social. Paste it here.",
        "LinkedIn doesn't let apps read your feed or comment on other people's posts; that still goes through the screen.",
    ]
    fields = [Field("token", "Access token", placeholder="AQV...")]
    keywords = r"\b(linkedin|linked in)\b"

    def make_api(self, creds: dict) -> Api:
        return Api(
            "LinkedIn",
            "https://api.linkedin.com/v2",
            auth=lambda: {"Authorization": f"Bearer {self.creds().get('token', '')}", "X-Restli-Protocol-Version": "2.0.0"},
        )

    def check(self, creds: dict) -> str:
        me = self.api.get("userinfo", auth=False, headers={"Authorization": f"Bearer {creds.get('token', '')}"})
        return me.get("name") or "your LinkedIn"

    def prepare(self, creds: dict) -> dict:
        if not creds.get("sub"):
            me = self.api.get("userinfo", auth=False, headers={"Authorization": f"Bearer {creds.get('token', '')}"})
            creds = {**creds, "sub": str(me.get("sub", ""))}
        return creds

    def post(self, text: str) -> str:
        sub = self.creds().get("sub", "")
        if not sub:
            raise ApiError("Press Test on LinkedIn in Settings > Connections first.", reconnect=True)
        body = {
            "author": f"urn:li:person:{sub}",
            "lifecycleState": "PUBLISHED",
            "specificContent": {
                "com.linkedin.ugc.ShareContent": {
                    "shareCommentary": {"text": _text(text, most=3000)},
                    "shareMediaCategory": "NONE",
                }
            },
            "visibility": {"com.linkedin.ugc.MemberNetworkVisibility": "PUBLIC"},
        }
        res = self.api.post("ugcPosts", body)
        return f"Posted on LinkedIn ({res.get('id', 'done')})."

    def actions(self) -> list[Action]:
        return [
            Action(
                "linkedin_post",
                "Publish a text post on the user's LinkedIn profile (public).",
                self.post,
                {"text": S},
                ["text"],
                approval="always",
                preview=lambda a: f"Post publicly on LinkedIn?\n\n{_short(a.get('text'), 800)}",
            )
        ]
