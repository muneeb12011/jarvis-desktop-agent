"""Key-based connections: Slack, Notion, GitHub, Telegram, WhatsApp, Discord, HubSpot."""

from __future__ import annotations

import re
from typing import Any

from .base import Action, Connector, Field
from .http import Api, ApiError

S = {"type": "string"}
INT = {"type": "integer"}


def _short(text: str, n: int = 600) -> str:
    text = str(text or "")
    return text if len(text) <= n else text[: n - 1] + "…"


# ====================================================================== Slack


class Slack(Connector):
    id = "slack"
    name = "Slack"
    blurb = "Read channels and post messages in your Slack workspace."
    category = "Chat"
    docs_url = "https://api.slack.com/apps"
    steps = [
        "api.slack.com/apps > Create New App > From scratch, pick your workspace.",
        "OAuth & Permissions > Bot Token Scopes: channels:read, channels:history, groups:read, groups:history, chat:write, im:write.",
        "Install to Workspace, copy the Bot User OAuth Token (xoxb-...) here.",
        "In Slack, /invite the app into each channel you want Zuvo to read.",
    ]
    fields = [
        Field("token", "Bot token", placeholder="xoxb-..."),
        Field("watch_channels", "Channels to watch", secret=False, optional=True, placeholder="general, deploys"),
    ]
    keywords = r"\b(slack|channel|#\w+)\b"

    def sources(self) -> list:
        from . import comms_watch

        return comms_watch.slack_sources(self)

    def make_api(self, creds: dict) -> Api:
        return Api(
            "Slack", "https://slack.com/api", auth=lambda: {"Authorization": f"Bearer {self.creds().get('token', '')}"}
        )

    def _call(self, method: str, http: str = "GET", **params) -> dict:
        res = self.api.get(method, params=params) if http == "GET" else self.api.post(method, params)
        if not res.get("ok"):
            err = res.get("error", "unknown_error")
            if err in ("invalid_auth", "not_authed", "token_revoked", "account_inactive"):
                raise ApiError(
                    "Slack rejected the token. Reconnect Slack in Settings > Connections.", 401, reconnect=True
                )
            if err == "not_in_channel":
                raise ApiError("Zuvo isn't in that channel yet. In Slack type /invite @your-app in the channel.")
            if err == "missing_scope":
                raise ApiError(
                    f"The Slack app needs the '{res.get('needed', '')}' scope. Add it, reinstall, and reconnect."
                )
            raise ApiError(f"Slack: {err}")
        return res

    def check(self, creds: dict) -> str:
        r = self._call("auth.test")
        return f"{r.get('user', 'bot')} in {r.get('team', 'your workspace')}"

    def _channel_id(self, channel: str) -> str:
        c = (channel or "").strip().lstrip("#")
        if re.fullmatch(r"[CGDU][A-Z0-9]{6,}", c):
            return c
        cursor = ""
        for _ in range(10):
            r = self._call(
                "conversations.list",
                types="public_channel,private_channel",
                limit=200,
                exclude_archived="true",
                cursor=cursor,
            )
            for ch in r.get("channels", []):
                if ch.get("name") == c.lower():
                    return ch["id"]
            cursor = r.get("response_metadata", {}).get("next_cursor", "")
            if not cursor:
                break
        raise ApiError(f"I couldn't find a Slack channel called #{c}.")

    def channels(self) -> str:
        r = self._call("conversations.list", types="public_channel,private_channel", limit=200, exclude_archived="true")
        chans = r.get("channels", [])
        if not chans:
            return "No channels visible to the Zuvo app."
        return "\n".join(
            f"- #{c['name']}{'' if c.get('is_member') else ' (Zuvo not invited)'} · {c.get('num_members', '?')} members"
            for c in chans[:80]
        )

    def read(self, channel: str, limit: int = 20) -> str:
        cid = self._channel_id(channel)
        r = self._call("conversations.history", channel=cid, limit=max(1, min(50, int(limit or 20))))
        msgs = list(reversed(r.get("messages", [])))
        if not msgs:
            return "No messages."
        return "\n".join(
            f"- [{m.get('ts', '')}] {m.get('user', m.get('username', 'bot'))}: {_short(m.get('text', ''), 500)}"
            for m in msgs
        )

    def post(self, channel: str, text: str, thread_ts: str = "") -> str:
        cid = self._channel_id(channel)
        params: dict[str, Any] = {"channel": cid, "text": text}
        if thread_ts:
            params["thread_ts"] = thread_ts
        r = self._call("chat.postMessage", http="POST", **params)
        return f"Posted to {channel} (ts {r.get('ts', '')})."

    def actions(self) -> list[Action]:
        return [
            Action("slack_channels", "List the Slack channels the Zuvo app can see.", self.channels),
            Action(
                "slack_read",
                "Read the latest messages in a Slack channel (name like 'general' or an id).",
                self.read,
                {"channel": S, "limit": INT},
                ["channel"],
                external=True,
            ),
            Action(
                "slack_post",
                "Post a message to a Slack channel, or reply in a thread with thread_ts.",
                self.post,
                {"channel": S, "text": S, "thread_ts": S},
                ["channel", "text"],
                approval="always",
                preview=lambda a: (
                    f"Post to Slack #{str(a.get('channel', '')).lstrip('#')}?\n\n{_short(a.get('text', ''))}"
                ),
            ),
        ]


# ====================================================================== Notion


def _notion_id(value: str) -> str:
    v = (value or "").strip()
    m = re.search(r"([0-9a-f]{32})(?:\?|$)", v.replace("-", "")) if v else None
    if m:
        h = m.group(1)
        return f"{h[:8]}-{h[8:12]}-{h[12:16]}-{h[16:20]}-{h[20:]}"
    return v


def _rich(rt: list) -> str:
    return "".join(t.get("plain_text", "") for t in rt or [])


def _title_of(obj: dict) -> str:
    if obj.get("object") == "database":
        return _rich(obj.get("title", [])) or "(untitled database)"
    for p in (obj.get("properties") or {}).values():
        if p.get("type") == "title":
            return _rich(p.get("title", [])) or "(untitled)"
    return "(untitled)"


def _paragraphs(text: str) -> list[dict]:
    blocks = []
    for line in (text or "").splitlines():
        line = line.rstrip()
        if not line:
            continue
        kind, content = "paragraph", line
        if line.startswith(("- ", "* ")):
            kind, content = "bulleted_list_item", line[2:]
        elif line.startswith("## "):
            kind, content = "heading_2", line[3:]
        elif line.startswith("# "):
            kind, content = "heading_1", line[2:]
        elif line.startswith("[ ] ") or line.startswith("[x] "):
            blocks.append(
                {
                    "type": "to_do",
                    "to_do": {"rich_text": [{"text": {"content": line[4:][:1900]}}], "checked": line[1] == "x"},
                }
            )
            continue
        blocks.append({"type": kind, kind: {"rich_text": [{"text": {"content": content[:1900]}}]}})
    return blocks[:100]


class Notion(Connector):
    id = "notion"
    name = "Notion"
    blurb = "Search, read and write pages and databases in your Notion workspace."
    category = "Work"
    docs_url = "https://www.notion.so/profile/integrations"
    steps = [
        "notion.so/profile/integrations > New integration (Internal). Copy the secret here.",
        "In Notion, open each page or database Zuvo should see: ••• > Connections > add your integration.",
    ]
    fields = [Field("token", "Integration secret", placeholder="ntn_... or secret_...")]
    keywords = r"\b(notion|wiki|my notes page|database|kanban|roadmap page)\b"

    def make_api(self, creds: dict) -> Api:
        return Api(
            "Notion",
            "https://api.notion.com/v1",
            auth=lambda: {"Authorization": f"Bearer {self.creds().get('token', '')}", "Notion-Version": "2022-06-28"},
        )

    def check(self, creds: dict) -> str:
        me = self.api.get("users/me")
        return me.get("name") or "your Notion integration"

    def _find(self, query: str, kind: str = "") -> list[dict]:
        body: dict[str, Any] = {"query": query or "", "page_size": 10}
        if kind:
            body["filter"] = {"property": "object", "value": kind}
        return self.api.post("search", body).get("results", [])

    def _resolve(self, ref: str) -> dict:
        nid = _notion_id(ref)
        if re.fullmatch(r"[0-9a-f-]{36}", nid):
            for path in (f"pages/{nid}", f"databases/{nid}"):
                try:
                    return self.api.get(path)
                except ApiError as e:
                    if e.status not in (400, 404):
                        raise
        hits = self._find(ref)
        if not hits:
            raise ApiError(
                f"Notion has nothing called '{ref}' shared with Zuvo. Share the page with your integration first."
            )
        return hits[0]

    def search(self, query: str = "") -> str:
        hits = self._find(query)
        if not hits:
            return "Nothing found. Pages must be shared with the Zuvo integration (••• > Connections)."
        return "\n".join(f"- {h['object']}: {_title_of(h)} (id {h['id']}) {h.get('url', '')}" for h in hits)

    def read(self, page: str) -> str:
        obj = self._resolve(page)
        if obj.get("object") == "database":
            rows = self.api.post(f"databases/{obj['id']}/query", {"page_size": 50}).get("results", [])
            return f"Database {_title_of(obj)}, {len(rows)} rows:\n" + "\n".join(
                f"- {_title_of(r)} (id {r['id']})" for r in rows
            )
        lines, cursor = [], None
        for _ in range(5):
            params = {"page_size": 100, **({"start_cursor": cursor} if cursor else {})}
            res = self.api.get(f"blocks/{obj['id']}/children", params=params)
            for b in res.get("results", []):
                t = b.get("type", "")
                txt = _rich((b.get(t) or {}).get("rich_text", []))
                if txt:
                    prefix = {
                        "bulleted_list_item": "- ",
                        "numbered_list_item": "1. ",
                        "to_do": "[ ] ",
                        "heading_1": "# ",
                        "heading_2": "## ",
                        "heading_3": "### ",
                    }.get(t, "")
                    lines.append(prefix + txt)
            cursor = res.get("next_cursor")
            if not res.get("has_more"):
                break
        return f"{_title_of(obj)}\n{obj.get('url', '')}\n\n" + ("\n".join(lines)[:8000] or "(empty page)")

    def create_page(self, parent: str, title: str, content: str = "") -> str:
        p = self._resolve(parent)
        if p.get("object") == "database":
            title_prop = next((k for k, v in p.get("properties", {}).items() if v.get("type") == "title"), "Name")
            body: dict[str, Any] = {
                "parent": {"database_id": p["id"]},
                "properties": {title_prop: {"title": [{"text": {"content": title}}]}},
            }
        else:
            body = {"parent": {"page_id": p["id"]}, "properties": {"title": {"title": [{"text": {"content": title}}]}}}
        if content:
            body["children"] = _paragraphs(content)
        page = self.api.post("pages", body)
        return f"Created '{title}' in {_title_of(p)}: {page.get('url', '')}"

    def append(self, page: str, content: str) -> str:
        p = self._resolve(page)
        blocks = _paragraphs(content)
        if not blocks:
            raise ApiError("Nothing to add.")
        self.api.patch(f"blocks/{p['id']}/children", {"children": blocks})
        return f"Added {len(blocks)} block(s) to {_title_of(p)}."

    def actions(self) -> list[Action]:
        return [
            Action(
                "notion_search", "Search the user's Notion pages and databases by title.", self.search, {"query": S}
            ),
            Action(
                "notion_read",
                "Read a Notion page (text) or a database (its rows). Give a name, link or id.",
                self.read,
                {"page": S},
                ["page"],
                external=True,
            ),
            Action(
                "notion_create_page",
                "Create a Notion page under a parent page or as a row in a database. Content is plain text: lines "
                "starting '- ' become bullets, '# ' headings, '[ ] ' to-dos.",
                self.create_page,
                {"parent": S, "title": S, "content": S},
                ["parent", "title"],
                approval="ask",
                preview=lambda a: f"Create the Notion page '{a.get('title', '')}' in {a.get('parent', '')}?",
            ),
            Action(
                "notion_append",
                "Add text to the end of a Notion page.",
                self.append,
                {"page": S, "content": S},
                ["page", "content"],
                approval="ask",
                preview=lambda a: f"Add to the Notion page {a.get('page', '')}?\n\n{_short(a.get('content', ''))}",
            ),
        ]


# ====================================================================== GitHub


def _repo(value: str) -> str:
    v = (value or "").strip()
    m = re.search(r"github\.com/([\w.-]+/[\w.-]+)", v)
    v = m.group(1) if m else v
    v = v.removesuffix(".git")
    if not re.fullmatch(r"[\w.-]+/[\w.-]+", v):
        raise ApiError("Give the repository as owner/name, e.g. muneeb/jarvis.")
    return v


class GitHub(Connector):
    id = "github"
    name = "GitHub"
    blurb = "Your PRs, issues, reviews and notifications; open issues and comment."
    category = "Code"
    docs_url = "https://github.com/settings/personal-access-tokens/new"
    steps = [
        "github.com > Settings > Developer settings > Fine-grained tokens > Generate new token.",
        "Pick the repositories, give Issues and Pull requests read and write, Metadata read, then copy the token here.",
        "To watch CI and deployments, also give Actions read and Deployments read.",
        "Optional: list repos to watch (owner/name, comma separated). Notifications need a classic token with the "
        "notifications scope; fine-grained tokens can't read them.",
    ]
    fields = [
        Field("token", "Personal access token", placeholder="github_pat_... or ghp_..."),
        Field("watch_repos", "Repos to watch", secret=False, optional=True, placeholder="owner/app, owner/api"),
    ]
    scopes = [
        "Read issues, pull requests, comments and notifications",
        "Read Actions runs, job logs and deployments of the repos you picked",
        "Open issues and comment, only after you approve each one",
    ]
    keywords = r"\b(github|repo|repository|pull requests?|prs?|issues?|code review|reviews?|ci|actions|commits?)\b"

    def make_api(self, creds: dict) -> Api:
        return Api(
            "GitHub",
            "https://api.github.com",
            auth=lambda: {
                "Authorization": f"Bearer {self.creds().get('token', '')}",
                "Accept": "application/vnd.github+json",
                "X-GitHub-Api-Version": "2022-11-28",
            },
        )

    def check(self, creds: dict) -> str:
        return "@" + self.api.get("user").get("login", "?")

    def _login(self) -> str:
        c = self.creds()
        if c.get("_account", "").startswith("@"):
            return c["_account"][1:]
        return self.api.get("user")["login"]

    def my_work(self) -> str:
        me = self._login()
        out = []
        for label, q in (
            ("Waiting for your review", f"is:open is:pr review-requested:{me} archived:false"),
            ("Your open PRs", f"is:open is:pr author:{me} archived:false"),
            ("Issues assigned to you", f"is:open is:issue assignee:{me} archived:false"),
        ):
            items = self.api.get("search/issues", params={"q": q, "per_page": 10, "sort": "updated"}).get("items", [])
            out.append(f"{label} ({len(items)}):")
            for i in items:
                repo = i["repository_url"].split("/repos/")[-1]
                out.append(f"- {repo}#{i['number']} {i['title']} (updated {i['updated_at'][:10]})")
        return "\n".join(out)

    def issues(self, repo: str, state: str = "open", kind: str = "all", limit: int = 15) -> str:
        r = _repo(repo)
        q = f"repo:{r} state:{state if state in ('open', 'closed') else 'open'}"
        if kind in ("issue", "pr"):
            q += f" is:{kind}"
        items = self.api.get(
            "search/issues", params={"q": q, "per_page": max(1, min(50, int(limit or 15))), "sort": "updated"}
        ).get("items", [])
        if not items:
            return f"No {state} {kind if kind != 'all' else 'issues or PRs'} in {r}."
        return "\n".join(
            f"- #{i['number']} {'PR' if 'pull_request' in i else 'issue'}: {i['title']} by {i['user']['login']} · {i.get('comments', 0)} comments"
            for i in items
        )

    def read(self, repo: str, number: int) -> str:
        r = _repo(repo)
        n = int(number)
        i = self.api.get(f"repos/{r}/issues/{n}")
        comments = self.api.get(f"repos/{r}/issues/{n}/comments", params={"per_page": 20})
        head = f"{r}#{n} {'PR' if 'pull_request' in i else 'issue'} [{i['state']}] {i['title']}\nby {i['user']['login']} · {i['html_url']}\n\n"
        extra = ""
        if "pull_request" in i:
            pr = self.api.get(f"repos/{r}/pulls/{n}")
            extra = (
                f"Branch {pr['head']['ref']} -> {pr['base']['ref']} · +{pr.get('additions', 0)} -{pr.get('deletions', 0)} "
                f"in {pr.get('changed_files', 0)} files · mergeable: {pr.get('mergeable_state', '?')}\n\n"
            )
        body = _short(i.get("body") or "(no description)", 4000)
        cs = "\n".join(f"- {c['user']['login']}: {_short(c['body'], 600)}" for c in comments)
        return head + extra + body + (f"\n\nComments:\n{cs}" if cs else "")

    def create_issue(self, repo: str, title: str, body: str = "", labels: str = "") -> str:
        r = _repo(repo)
        payload: dict[str, Any] = {"title": title, "body": body}
        if labels:
            payload["labels"] = [x.strip() for x in labels.split(",") if x.strip()]
        i = self.api.post(f"repos/{r}/issues", payload)
        return f"Opened {r}#{i['number']}: {i['html_url']}"

    def comment(self, repo: str, number: int, body: str) -> str:
        r = _repo(repo)
        c = self.api.post(f"repos/{r}/issues/{int(number)}/comments", {"body": body})
        return f"Commented on {r}#{number}: {c.get('html_url', '')}"

    def notifications(self) -> str:
        items = self.api.get("notifications", params={"per_page": 20})
        if not items:
            return "No unread GitHub notifications."
        return "\n".join(
            f"- {n['repository']['full_name']}: {n['subject']['type']} '{n['subject']['title']}' ({n['reason']})"
            for n in items
        )

    def sources(self) -> list:
        from . import github_watch

        return github_watch.sources(self)

    def runs(self, repo: str, branch: str = "", status: str = "", limit: int = 10) -> str:
        from . import github_watch

        return github_watch.runs(self, _repo(repo), branch, status, limit)

    def run_failure(self, repo: str, run_id: int) -> str:
        from . import github_watch

        return github_watch.run_failure(self, _repo(repo), run_id)

    def actions(self) -> list[Action]:
        return [
            Action(
                "github_runs",
                "Recent GitHub Actions workflow runs (CI) of a repo. status: failure | success | in_progress | completed.",
                self.runs,
                {"repo": S, "branch": S, "status": S, "limit": INT},
                ["repo"],
            ),
            Action(
                "github_run_failure",
                "Why a GitHub Actions run failed: the failed jobs and steps and the error lines from their logs. "
                "Read-only. Use it to explain a failed build or deployment and suggest a fix; ask before changing code.",
                self.run_failure,
                {"repo": S, "run_id": INT},
                ["repo", "run_id"],
                external=True,
            ),
            Action(
                "github_my_work",
                "The user's GitHub to-do: PRs waiting for their review, their open PRs, issues assigned to them.",
                self.my_work,
            ),
            Action("github_notifications", "Unread GitHub notifications.", self.notifications, external=True),
            Action(
                "github_issues",
                "List issues and/or PRs in a repo (owner/name). kind: all | issue | pr.",
                self.issues,
                {"repo": S, "state": S, "kind": S, "limit": INT},
                ["repo"],
                external=True,
            ),
            Action(
                "github_read",
                "Read one issue or PR with its comments (and PR size/branch).",
                self.read,
                {"repo": S, "number": INT},
                ["repo", "number"],
                external=True,
            ),
            Action(
                "github_create_issue",
                "Open a new issue in a repo.",
                self.create_issue,
                {"repo": S, "title": S, "body": S, "labels": {**S, "description": "comma separated"}},
                ["repo", "title"],
                approval="always",
                preview=lambda a: (
                    f"Open an issue in {a.get('repo', '')}?\n\n{a.get('title', '')}\n{_short(a.get('body', ''), 400)}"
                ),
            ),
            Action(
                "github_comment",
                "Comment on an issue or PR.",
                self.comment,
                {"repo": S, "number": INT, "body": S},
                ["repo", "number", "body"],
                approval="always",
                preview=lambda a: (
                    f"Comment on {a.get('repo', '')}#{a.get('number', '')}?\n\n{_short(a.get('body', ''))}"
                ),
            ),
        ]


# ====================================================================== Telegram


class Telegram(Connector):
    id = "telegram"
    name = "Telegram"
    blurb = "Message yourself or a chat from a Telegram bot: phone pings, sending notes and links, reading replies."
    category = "Chat"
    docs_url = "https://t.me/BotFather"
    steps = [
        "In Telegram open @BotFather, send /newbot and follow it. Copy the token here.",
        "Open your new bot and press Start (send it any message), so Zuvo can find your chat.",
        "Leave Chat ID empty: Zuvo fills it in from that message.",
    ]
    fields = [
        Field("token", "Bot token", placeholder="123456:ABC-..."),
        Field("chat_id", "Your chat ID", secret=False, optional=True, placeholder="found automatically"),
    ]
    keywords = r"\b(telegram|tg|my phone|ping me|text me)\b"

    def make_api(self, creds: dict) -> Api:
        # The token is part of the URL path, so it is resolved per call and never stored on the Api object.
        return Api("Telegram", "https://api.telegram.org")

    def _call(self, method: str, token: str = "", **params) -> Any:
        tok = token or self.creds().get("token", "")
        if not re.fullmatch(r"\d+:[\w-]{20,}", tok or ""):
            raise ApiError("That isn't a Telegram bot token (it looks like 123456:ABC...).", 401, reconnect=True)
        try:
            res = self.api.post(f"https://api.telegram.org/bot{tok}/{method}", params)
        except ApiError as e:
            raise ApiError(str(e).replace(tok, "•••"), e.status, e.reconnect) from None
        if not res.get("ok"):
            raise ApiError(f"Telegram: {res.get('description', 'error')}")
        return res["result"]

    def check(self, creds: dict) -> str:
        me = self._call("getMe", token=creds.get("token", ""))
        return "@" + me.get("username", "bot")

    def prepare(self, creds: dict) -> dict:
        if not creds.get("chat_id"):
            ups = self._call("getUpdates", token=creds.get("token", ""), limit=20)
            for u in reversed(ups):
                chat = (u.get("message") or u.get("edited_message") or {}).get("chat") or {}
                if chat.get("type") == "private":
                    creds = {**creds, "chat_id": str(chat["id"])}
                    break
        return creds

    def send(self, text: str, chat_id: str = "") -> str:
        chat = chat_id or self.creds().get("chat_id", "")
        if not chat:
            raise ApiError(
                "I don't know your Telegram chat yet. Send your bot any message, then press Test in Settings > Connections."
            )
        self._call("sendMessage", chat_id=chat, text=text[:4000], disable_web_page_preview=False)
        return "Sent on Telegram."

    def messages(self, limit: int = 10) -> str:
        ups = self._call("getUpdates", limit=max(1, min(50, int(limit or 10))))
        msgs = [(u.get("message") or u.get("channel_post") or {}) for u in ups]
        msgs = [m for m in msgs if m.get("text")]
        if not msgs:
            return "No recent messages to the bot."
        return "\n".join(
            f"- {(m.get('from') or m.get('chat') or {}).get('first_name', '?')} (chat {m['chat']['id']}): {_short(m['text'], 400)}"
            for m in msgs
        )

    def actions(self) -> list[Action]:
        own = lambda a: not a.get("chat_id") or str(a.get("chat_id")) == self.creds().get("chat_id")  # noqa: E731
        return [
            Action(
                "telegram_send",
                "Send a Telegram message. With no chat_id it goes to the user's own chat (good for 'send this to my phone').",
                self.send,
                {"text": S, "chat_id": S},
                ["text"],
                approval="dynamic",
                preview=lambda a: (
                    "ask" if own(a) else "always",
                    f"Send on Telegram{' to ' + str(a['chat_id']) if a.get('chat_id') else ' to yourself'}?\n\n{_short(a.get('text', ''))}",
                ),
            ),
            Action(
                "telegram_messages",
                "Recent messages people sent to the user's Telegram bot.",
                self.messages,
                {"limit": INT},
                external=True,
            ),
        ]


# ====================================================================== WhatsApp


class WhatsApp(Connector):
    id = "whatsapp"
    name = "WhatsApp Business"
    blurb = "Send WhatsApp messages from your WhatsApp Business number (Meta Cloud API)."
    category = "Chat"
    docs_url = "https://developers.facebook.com/apps"
    steps = [
        "developers.facebook.com > Create app > Business > add the WhatsApp product.",
        "WhatsApp > API Setup: copy the Phone number ID here.",
        "Create a permanent token (Business settings > System users > Generate token with whatsapp_business_messaging) and paste it.",
        "WhatsApp only allows free-form messages within 24 hours of the person writing to you; otherwise use an approved template.",
    ]
    fields = [
        Field("token", "Access token", placeholder="EAAG..."),
        Field("phone_number_id", "Phone number ID", secret=False, placeholder="1234567890"),
    ]
    keywords = r"\b(whats ?app|wa message)\b"
    GRAPH = "https://graph.facebook.com/v21.0"

    def make_api(self, creds: dict) -> Api:
        return Api("WhatsApp", self.GRAPH, auth=lambda: {"Authorization": f"Bearer {self.creds().get('token', '')}"})

    def check(self, creds: dict) -> str:
        pid = re.sub(r"\D", "", creds.get("phone_number_id", ""))
        if not pid:
            raise ApiError("Paste the Phone number ID from WhatsApp > API Setup.")
        info = self.api.get(pid, params={"fields": "display_phone_number,verified_name"})
        return f"{info.get('verified_name', '')} {info.get('display_phone_number', '')}".strip()

    @staticmethod
    def _number(to: str) -> str:
        n = re.sub(r"[^\d]", "", to or "")
        if len(n) < 8:
            raise ApiError("Give the number with its country code, like +92 300 1234567.")
        return n

    def _send(self, payload: dict) -> str:
        pid = re.sub(r"\D", "", self.creds().get("phone_number_id", ""))
        res = self.api.post(f"{pid}/messages", {"messaging_product": "whatsapp", **payload})
        mid = (res.get("messages") or [{}])[0].get("id", "")
        return f"Sent on WhatsApp (id {mid[:24]})."

    def send(self, to: str, text: str) -> str:
        try:
            return self._send(
                {"to": self._number(to), "type": "text", "text": {"body": text[:4000], "preview_url": True}}
            )
        except ApiError as e:
            if "24" in str(e) or "re-engagement" in str(e).lower():
                raise ApiError(
                    "WhatsApp blocked it: that person hasn't written to you in the last 24 hours. Use whatsapp_send_template."
                ) from None
            raise

    def send_template(self, to: str, template: str, language: str = "en_US", variables: str = "") -> str:
        tpl: dict[str, Any] = {"name": template, "language": {"code": language or "en_US"}}
        vals = [v.strip() for v in (variables or "").split("|") if v.strip()]
        if vals:
            tpl["components"] = [{"type": "body", "parameters": [{"type": "text", "text": v} for v in vals]}]
        return self._send({"to": self._number(to), "type": "template", "template": tpl})

    def actions(self) -> list[Action]:
        return [
            Action(
                "whatsapp_send",
                "Send a WhatsApp text from the user's business number. `to` includes the country code.",
                self.send,
                {"to": S, "text": S},
                ["to", "text"],
                approval="always",
                preview=lambda a: f"Send on WhatsApp to {a.get('to', '')}?\n\n{_short(a.get('text', ''))}",
            ),
            Action(
                "whatsapp_send_template",
                "Send an approved WhatsApp template (for people who haven't messaged in 24h). "
                "variables: values for {{1}}, {{2}}..., separated by |.",
                self.send_template,
                {"to": S, "template": S, "language": S, "variables": S},
                ["to", "template"],
                approval="always",
                preview=lambda a: f"Send the WhatsApp template '{a.get('template', '')}' to {a.get('to', '')}?",
            ),
        ]


# ====================================================================== Discord


class Discord(Connector):
    id = "discord"
    name = "Discord"
    blurb = "Post updates into a Discord channel through a webhook."
    category = "Chat"
    docs_url = "https://support.discord.com/hc/en-us/articles/228383668"
    steps = [
        "In Discord: channel settings > Integrations > Webhooks > New Webhook > Copy Webhook URL, and paste it here.",
        "Optional, to be told about new messages: discord.com/developers > New Application > Bot > Reset Token, copy it "
        "here, switch on Message Content Intent, invite the bot with Read Message History, and list the channel ids "
        "(right-click a channel > Copy Channel ID).",
    ]
    fields = [
        Field("webhook_url", "Webhook URL", placeholder="https://discord.com/api/webhooks/..."),
        Field("bot_token", "Bot token (only to watch channels)", optional=True, placeholder="from the Developer Portal > Bot"),
        Field("watch_channels", "Channel ids to watch", secret=False, optional=True, placeholder="123456789012345678"),
    ]
    keywords = r"\b(discord)\b"

    def sources(self) -> list:
        from . import comms_watch

        return comms_watch.discord_sources(self)

    def make_api(self, creds: dict) -> Api:
        return Api("Discord")

    def _url(self, creds: dict | None = None) -> str:
        u = (creds or self.creds()).get("webhook_url", "").strip()
        if not re.fullmatch(r"https://(ptb\.|canary\.)?discord(app)?\.com/api/webhooks/\d+/[\w-]+", u):
            raise ApiError(
                "That isn't a Discord webhook URL (https://discord.com/api/webhooks/...).", 401, reconnect=True
            )
        return u

    def check(self, creds: dict) -> str:
        info = self.api.get(self._url(creds))
        return f"#{info.get('name', 'webhook')}"

    def post(self, text: str) -> str:
        self.api.post(self._url(), {"content": text[:2000], "allowed_mentions": {"parse": []}})
        return "Posted to Discord."

    def actions(self) -> list[Action]:
        return [
            Action(
                "discord_post",
                "Post a message to the user's Discord channel (via its webhook).",
                self.post,
                {"text": S},
                ["text"],
                approval="always",
                preview=lambda a: f"Post to Discord?\n\n{_short(a.get('text', ''))}",
            ),
        ]


# ====================================================================== HubSpot


class HubSpot(Connector):
    id = "hubspot"
    name = "HubSpot CRM"
    blurb = "Keep your leads in a real CRM: find contacts, add contacts and companies, push Zuvo leads across."
    category = "CRM"
    docs_url = "https://app.hubspot.com/private-apps"
    steps = [
        "HubSpot > Settings > Integrations > Private Apps > Create a private app.",
        "Scopes: crm.objects.contacts read/write, crm.objects.companies read/write. Create, then copy the access token here.",
    ]
    fields = [Field("token", "Private app token", placeholder="pat-...")]
    keywords = r"\b(hubspot|crm|contacts?|deals?|pipeline)\b"

    def make_api(self, creds: dict) -> Api:
        return Api(
            "HubSpot",
            "https://api.hubapi.com",
            auth=lambda: {"Authorization": f"Bearer {self.creds().get('token', '')}"},
        )

    def check(self, creds: dict) -> str:
        info = self.api.get("account-info/v3/details")
        return f"portal {info.get('portalId', '?')}"

    def find(self, query: str) -> str:
        props = ["firstname", "lastname", "email", "company", "lifecyclestage", "website"]
        res = self.api.post("crm/v3/objects/contacts/search", {"query": query, "limit": 10, "properties": props})
        rows = res.get("results", [])
        if not rows:
            return f"No HubSpot contacts match '{query}'."
        return "\n".join(
            f"- {p.get('firstname') or ''} {p.get('lastname') or ''} <{p.get('email') or 'no email'}> · {p.get('company') or ''} · {p.get('lifecyclestage') or ''} (id {r['id']})"
            for r in rows
            for p in [r.get("properties", {})]
        )

    def add_contact(
        self,
        email: str = "",
        firstname: str = "",
        lastname: str = "",
        company: str = "",
        website: str = "",
        jobtitle: str = "",
    ) -> str:
        props = {
            k: v
            for k, v in {
                "email": email,
                "firstname": firstname,
                "lastname": lastname,
                "company": company,
                "website": website,
                "jobtitle": jobtitle,
            }.items()
            if v
        }
        if not props.get("email") and not (props.get("firstname") or props.get("company")):
            raise ApiError("Give at least an email, a name or a company.")
        try:
            r = self.api.post("crm/v3/objects/contacts", {"properties": props})
        except ApiError as e:
            if e.status == 409:
                return f"{email} is already in HubSpot."
            raise
        return f"Added to HubSpot (contact id {r.get('id')})."

    def push_lead(self, lead_id: int) -> str:
        from .. import leads

        lead = leads.get_lead(int(lead_id))
        if not lead:
            raise ApiError(f"There's no saved lead #{lead_id}.")
        if lead.get("email"):
            return self.add_contact(
                email=lead["email"],
                company=lead.get("company", ""),
                website=lead.get("url", ""),
                jobtitle=lead.get("title", ""),
            )
        domain = re.sub(r"^https?://(www\.)?", "", lead.get("url", "")).split("/")[0]
        r = self.api.post(
            "crm/v3/objects/companies",
            {
                "properties": {
                    k: v
                    for k, v in {
                        "name": lead.get("company") or lead.get("title", "")[:80],
                        "domain": domain,
                        "description": _short(
                            f"{lead.get('title', '')}\n{lead.get('why', '')}\n{lead.get('url', '')}", 900
                        ),
                    }.items()
                    if v
                }
            },
        )
        return f"Added {lead.get('company') or 'the company'} to HubSpot as a company (id {r.get('id')})."

    def actions(self) -> list[Action]:
        return [
            Action(
                "hubspot_find",
                "Search HubSpot contacts by name, email or company.",
                self.find,
                {"query": S},
                ["query"],
                external=True,
            ),
            Action(
                "hubspot_add_contact",
                "Add a contact to HubSpot.",
                self.add_contact,
                {"email": S, "firstname": S, "lastname": S, "company": S, "website": S, "jobtitle": S},
                approval="ask",
                preview=lambda a: f"Add {a.get('email') or a.get('firstname') or a.get('company')} to HubSpot?",
            ),
            Action(
                "hubspot_push_lead",
                "Copy one of Zuvo's saved leads (by its lead id) into HubSpot.",
                self.push_lead,
                {"lead_id": INT},
                ["lead_id"],
                approval="ask",
                preview=lambda a: f"Copy lead #{a.get('lead_id')} into HubSpot?",
            ),
        ]
