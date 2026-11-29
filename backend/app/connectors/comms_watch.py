"""
Communication and calendar watching (Intelligence Phase 6): what the monitor checks for Gmail, Google Calendar,
Slack and Discord. Every poll only READS, and the first check of each source only takes a baseline (nothing old is
reported).

    google:gmail                 new mail in your inbox (Gmail history, so an unchanged inbox costs one small call)
    google:calendar              a meeting starting within the next 15 minutes (one event per meeting)
    slack:channel/<name>         new messages in each channel listed under "Channels to watch"
    discord:channel/<id>         new messages in each channel listed under "Channels to watch" (needs a bot token)

Priorities: Gmail's IMPORTANT/STARRED and anything that mentions you (Slack @you/@here/@channel, Discord @you or
@everyone) are High; promotions/social/updates and ordinary chatter are Low.

Every event's text was written by other people: it is stored as untrusted data and never acted on by itself.
"""

from __future__ import annotations

import re
import time
from datetime import UTC, datetime, timedelta
from email.utils import parseaddr
from typing import Any

from .. import events
from .base import EventSource, PollResult
from .http import Api, ApiError

GMAIL = "https://gmail.googleapis.com/gmail/v1/users/me"
CAL = "https://www.googleapis.com/calendar/v3"
DISCORD = "https://discord.com/api/v10"
MAX_MAIL = 20  # metadata fetches per check; more than that and the rest wait for the next check
MEETING_LEAD = 15 * 60
_LOW_LABELS = {"CATEGORY_PROMOTIONS", "CATEGORY_SOCIAL", "CATEGORY_UPDATES", "CATEGORY_FORUMS", "SPAM"}


def _short(text: Any, n: int = 600) -> str:
    text = str(text or "")
    return text if len(text) <= n else text[: n - 1] + "…"


def parse_channels(text: str, kind: str = "slack") -> list[str]:
    """'#general, dev-ops' -> ['general', 'dev-ops'] (Slack names or ids); Discord wants numeric channel ids."""
    out: list[str] = []
    for part in re.split(r"[,\s]+", text or ""):
        part = part.strip().lstrip("#")
        if kind == "discord":
            m = re.search(r"(\d{15,25})/?$", part)  # an id, or a channel link ending in one
            part = m.group(1) if m else ""
        elif not re.fullmatch(r"[CG][A-Z0-9]{6,}", part):  # a channel id stays as it is; names are lower case
            part = part.lower() if re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,79}", part) else ""
        if part and part not in out:
            out.append(part)
    return out[:20]


# ====================================================================== Gmail


def poll_gmail(conn, cursor: dict) -> PollResult:
    cursor = dict(cursor)
    api = conn.api
    if not cursor.get("history_id"):
        prof = api.get(f"{GMAIL}/profile")
        return PollResult(cursor={"history_id": str(prof.get("historyId", "")), "baseline": time.time()})
    ids: list[str] = []
    latest = cursor["history_id"]
    page = ""
    for _ in range(3):
        params: dict[str, Any] = {"startHistoryId": cursor["history_id"], "historyTypes": "messageAdded",
                                  "labelId": "INBOX", "maxResults": 100}
        if page:
            params["pageToken"] = page
        try:
            res = api.get(f"{GMAIL}/history", params=params)
        except ApiError as e:
            if e.status == 404:  # the history id is too old (Gmail keeps about a week): start a fresh baseline
                prof = api.get(f"{GMAIL}/profile")
                return PollResult(cursor={"history_id": str(prof.get("historyId", "")), "baseline": time.time()})
            raise
        for h in res.get("history", []) or []:
            for added in h.get("messagesAdded", []) or []:
                msg = added.get("message") or {}
                labels = set(msg.get("labelIds") or [])
                if msg.get("id") and "INBOX" in labels and not labels & {"SENT", "DRAFT"} and msg["id"] not in ids:
                    ids.append(msg["id"])
        latest = str(res.get("historyId") or latest)
        page = res.get("nextPageToken", "")
        if not page:
            break
    me = str(conn.creds().get("_account", "")).lower()
    out = []
    for mid in ids[-MAX_MAIL:]:
        try:
            m = api.get(f"{GMAIL}/messages/{mid}", params=[("format", "metadata"), ("metadataHeaders", "From"),
                                                          ("metadataHeaders", "Subject")])
        except ApiError as e:
            if e.status == 404:  # deleted between the history and now
                continue
            raise
        ev = mail_event(m, me)
        if ev:
            out.append(ev)
    cursor["history_id"] = latest
    return PollResult(events=out, cursor=cursor)


def mail_event(m: dict, me: str = "") -> dict | None:
    labels = set(m.get("labelIds") or [])
    if labels & {"SENT", "DRAFT"}:
        return None
    h = {x.get("name", "").lower(): x.get("value", "") for x in (m.get("payload") or {}).get("headers", [])}
    name, addr = parseaddr(h.get("from", ""))
    if me and addr.lower() == me:
        return None
    subject = h.get("subject", "") or "(no subject)"
    if labels & {"IMPORTANT", "STARRED"}:
        prio = events.HIGH
    elif labels & _LOW_LABELS:
        prio = events.LOW
    else:
        prio = events.NORMAL
    try:
        ts = int(m.get("internalDate") or 0) / 1000 or None
    except (TypeError, ValueError):
        ts = None
    return {
        "type": "email.received",
        "title": f"{_short(name or addr or 'Someone', 60)}: {_short(subject, 200)}",
        "content": _short(m.get("snippet", ""), 1000),
        "url": f"https://mail.google.com/mail/u/0/#inbox/{m.get('id', '')}",
        "ref": str(m.get("id", "")),
        "external_id": f"gmail:{m.get('id', '')}",
        "ts": ts,
        "priority": prio,
        "meta": {"message_id": m.get("id", ""), "thread_id": m.get("threadId", ""), "from": addr,
                 "from_name": _short(name, 80), "subject": _short(subject, 200), "labels": sorted(labels)[:12]},
    }


# ====================================================================== Google Calendar


def poll_calendar(conn, cursor: dict, now: float | None = None) -> PollResult:
    now = time.time() if now is None else now
    start = datetime.fromtimestamp(now, UTC)
    res = conn.api.get(f"{CAL}/calendars/primary/events", params={
        "timeMin": start.isoformat(), "timeMax": (start + timedelta(seconds=MEETING_LEAD)).isoformat(),
        "singleEvents": "true", "orderBy": "startTime", "maxResults": 10})
    out = []
    for e in res.get("items", []) or []:
        ev = meeting_event(e, now)
        if ev:
            out.append(ev)
    return PollResult(events=out, cursor={"baseline": cursor.get("baseline") or now})


def meeting_event(e: dict, now: float) -> dict | None:
    s = (e.get("start") or {}).get("dateTime")
    if not s or e.get("status") == "cancelled":
        return None  # all-day events have only a date: nothing to be late for
    me = next((a for a in e.get("attendees") or [] if a.get("self")), None)
    if me and me.get("responseStatus") == "declined":
        return None
    try:
        when = datetime.fromisoformat(s.replace("Z", "+00:00"))
        end = datetime.fromisoformat(((e.get("end") or {}).get("dateTime") or s).replace("Z", "+00:00"))
    except ValueError:
        return None
    mins = max(0, round((when.timestamp() - now) / 60))
    title = _short(e.get("summary") or "(no title)", 200)
    link = e.get("hangoutLink") or ""
    where = _short(e.get("location", ""), 200)
    return {
        "type": "calendar.meeting_soon",
        "title": f"In {mins} min: {title}" if mins else f"Starting now: {title}",
        "content": " · ".join(x for x in (f"{when.astimezone():%H:%M}-{end.astimezone():%H:%M}", where, link) if x),
        "url": e.get("htmlLink", ""),
        "ref": str(e.get("id", "")),
        "external_id": f"cal:{e.get('id', '')}:{s}",
        "ts": now,
        "ttl": max(60.0, end.timestamp() - now),
        "priority": events.HIGH,
        "meta": {"event_id": e.get("id", ""), "start": s, "end": (e.get("end") or {}).get("dateTime", ""),
                 "location": where, "meet": link, "attendees": len(e.get("attendees") or [])},
    }


def google_sources(conn) -> list[EventSource]:
    return [
        EventSource("gmail", "Gmail inbox", lambda c: poll_gmail(conn, c), interval=120, min_interval=60),
        EventSource("calendar", "Calendar: meetings starting soon", lambda c: poll_calendar(conn, c),
                    interval=300, min_interval=120),
    ]


# ====================================================================== Slack

_SLACK_LINK = re.compile(r"<(https?://[^|>]+)\|([^>]+)>")
_SLACK_USER = re.compile(r"<@([UW][A-Z0-9]+)(\|[^>]*)?>")


def slack_text(text: str, me: str = "") -> str:
    text = _SLACK_LINK.sub(r"\2 (\1)", text or "")
    text = _SLACK_USER.sub(lambda m: "@you" if m.group(1) == me else "@someone", text)
    text = re.sub(r"<!(here|channel|everyone)(\|[^>]*)?>", r"@\1", text)
    return re.sub(r"<(https?://[^>]+)>", r"\1", text).replace("&lt;", "<").replace("&gt;", ">").replace("&amp;", "&")


def poll_slack(conn, channel: str, cursor: dict) -> PollResult:
    cursor = dict(cursor)
    if not cursor.get("uid"):
        cursor["uid"] = str(conn._call("auth.test").get("user_id", ""))
    if not cursor.get("cid"):
        cursor["cid"] = conn._channel_id(channel)
    cid, uid = cursor["cid"], cursor["uid"]
    if not cursor.get("oldest"):
        r = conn._call("conversations.history", channel=cid, limit=1)
        msgs = r.get("messages") or []
        cursor["oldest"] = msgs[0].get("ts") if msgs else f"{time.time():.6f}"
        return PollResult(cursor=cursor)
    r = conn._call("conversations.history", channel=cid, oldest=cursor["oldest"], limit=50, inclusive="false")
    msgs = sorted(r.get("messages") or [], key=lambda m: float(m.get("ts") or 0))
    out = []
    for m in msgs:
        cursor["oldest"] = max(cursor["oldest"], str(m.get("ts") or ""), key=lambda v: float(v or 0))
        if m.get("subtype") not in (None, "thread_broadcast", "file_share") or m.get("user") == uid:
            continue  # joins, edits, bot echoes and your own messages
        raw = str(m.get("text") or "")
        mention = f"<@{uid}>" in raw or bool(re.search(r"<!(here|channel|everyone)", raw))
        text = slack_text(raw, uid)
        out.append({
            "type": "message.mention" if mention else "message.new",
            "title": f"#{channel}: {_short(text.splitlines()[0] if text else '(attachment)', 140)}",
            "content": _short(text, 2000),
            "url": f"https://slack.com/app_redirect?channel={cid}",
            "ref": str(m.get("ts", "")),
            "external_id": f"slack:{cid}:{m.get('ts')}",
            "ts": float(m.get("ts") or 0) or None,
            "priority": events.HIGH if mention else events.LOW,
            "meta": {"channel": channel, "channel_id": cid, "user": m.get("user", ""), "ts": m.get("ts", ""),
                     "thread_ts": m.get("thread_ts", "")},
        })
    return PollResult(events=out, cursor=cursor)


def slack_sources(conn) -> list[EventSource]:
    return [EventSource(f"channel/{ch}", f"Slack #{ch}", lambda c, ch=ch: poll_slack(conn, ch, c), interval=180,
                        min_interval=60) for ch in parse_channels(conn.creds().get("watch_channels", ""))]


# ====================================================================== Discord


def discord_api(conn) -> Api:
    api = getattr(conn, "_bot_api", None)
    if api is None:
        api = Api("Discord", DISCORD, auth=lambda: {"Authorization": f"Bot {conn.creds().get('bot_token', '')}"})
        conn._bot_api = api
    return api


def poll_discord(conn, channel_id: str, cursor: dict) -> PollResult:
    cursor = dict(cursor)
    api = discord_api(conn)
    if not cursor.get("me"):
        cursor["me"] = str(api.get("users/@me").get("id", ""))
    if "guild" not in cursor:
        cursor["guild"] = str(api.get(f"channels/{channel_id}").get("guild_id") or "@me")
    if not cursor.get("after"):
        msgs = api.get(f"channels/{channel_id}/messages", params={"limit": 1})
        cursor["after"] = str(msgs[0]["id"]) if isinstance(msgs, list) and msgs else "0"
        cursor["baseline"] = time.time()
        if cursor["after"] != "0":
            return PollResult(cursor=cursor)
    msgs = api.get(f"channels/{channel_id}/messages", params={"after": cursor["after"], "limit": 50})
    msgs = sorted([m for m in msgs if isinstance(m, dict)] if isinstance(msgs, list) else [], key=lambda m: int(m.get("id") or 0))
    out = []
    for m in msgs:
        cursor["after"] = str(max(int(cursor["after"]), int(m.get("id") or 0)))
        author = m.get("author") or {}
        if str(author.get("id")) == cursor["me"] or m.get("type") not in (0, 19, None):
            continue  # your bot's own posts, joins, pins...
        mention = bool(m.get("mention_everyone")) or any(str(u.get("id")) == cursor["me"] for u in m.get("mentions") or [])
        text = str(m.get("content") or "")
        if not text:
            text = "(attachment)" if m.get("attachments") or m.get("embeds") else \
                "(text hidden: switch on the Message Content intent for the bot in the Discord developer portal)"
        who = _short(author.get("global_name") or author.get("username") or "someone", 40)
        out.append({
            "type": "message.mention" if mention else "message.new",
            "title": f"Discord {who}: {_short(text.splitlines()[0], 140)}",
            "content": _short(text, 2000),
            "url": f"https://discord.com/channels/{cursor['guild']}/{channel_id}/{m.get('id')}",
            "ref": str(m.get("id", "")),
            "external_id": f"discord:{channel_id}:{m.get('id')}",
            "ts": m.get("timestamp"),
            "priority": events.HIGH if mention else events.LOW,
            "meta": {"channel_id": channel_id, "author": who, "bot": bool(author.get("bot"))},
        })
    return PollResult(events=out, cursor=cursor)


def discord_sources(conn) -> list[EventSource]:
    c = conn.creds()
    if not c.get("bot_token"):
        return []
    return [EventSource(f"channel/{ch}", f"Discord channel {ch}", lambda cur, ch=ch: poll_discord(conn, ch, cur),
                        interval=180, min_interval=60) for ch in parse_channels(c.get("watch_channels", ""), "discord")]
