"""
Google: Gmail, Calendar and Sheets with one sign-in.

Sign-in is Google's "desktop app" OAuth flow with PKCE: Zuvo opens Google's consent page in your browser,
a one-shot listener on 127.0.0.1 catches the reply, and only the refresh token is kept (encrypted, in the
vault). Access tokens live in memory for their hour and are refreshed on demand. Your password never passes
through Zuvo.

You bring your own OAuth client (Google Cloud Console > Credentials > Desktop app), so no third party sits
between you and your mail.
"""

from __future__ import annotations

import base64
import hashlib
import html
import http.server
import re
import secrets
import threading
import time
import urllib.parse
import webbrowser
from datetime import datetime, timedelta
from email.message import EmailMessage
from typing import Any

from .. import mailsense
from .base import Action, Connector, Field
from .http import Api, ApiError

AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"
REVOKE_URL = "https://oauth2.googleapis.com/revoke"
SCOPES = [
    "https://www.googleapis.com/auth/gmail.readonly",
    "https://www.googleapis.com/auth/gmail.compose",
    "https://www.googleapis.com/auth/calendar.events",
    "https://www.googleapis.com/auth/spreadsheets",
    "https://www.googleapis.com/auth/drive.metadata.readonly",
    "openid",
    "email",
]
GMAIL = "https://gmail.googleapis.com/gmail/v1/users/me"
CAL = "https://www.googleapis.com/calendar/v3"
SHEETS = "https://sheets.googleapis.com/v4/spreadsheets"
DRIVE = "https://www.googleapis.com/drive/v3/files"

_EMAIL_RE = re.compile(r"^[^@\s,;<>]+@[^@\s,;<>]+\.[A-Za-z]{2,}$")


def _addresses(value: str) -> list[str]:
    out = [a.strip() for a in re.split(r"[,;\s]+", value or "") if a.strip()]
    bad = [a for a in out if not _EMAIL_RE.match(a)]
    if bad:
        raise ApiError(f"That doesn't look like an email address: {bad[0]}")
    return out


def _b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode("ascii").rstrip("=")


def _strip_html(text: str) -> str:
    text = re.sub(r"(?is)<(script|style).*?</\1>", " ", text)
    text = re.sub(r"(?i)<br\s*/?>|</p>|</div>|</tr>", "\n", text)
    text = re.sub(r"<[^>]+>", " ", text)
    return re.sub(r"[ \t]+", " ", html.unescape(text)).strip()


def _link_lines(found: list, indent: str = "") -> str:
    return "\n".join(
        f"{indent}  [{x.kind}] {x.label[:70]}: {x.url[:200]}" + (f"  (CAREFUL: {x.warning})" if x.warning else "") for x in found
    )


def _local_tz():
    return datetime.now().astimezone().tzinfo


def parse_when(value: str) -> datetime:
    """'2026-11-27 15:00', '2026-11-27T15:00', '2026-11-27' -> aware local datetime."""
    v = (value or "").strip().replace("T", " ")
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%d"):
        try:
            return datetime.strptime(v, fmt).replace(tzinfo=_local_tz())
        except ValueError:
            continue
    try:
        d = datetime.fromisoformat((value or "").strip().replace("Z", "+00:00"))
        return d if d.tzinfo else d.replace(tzinfo=_local_tz())
    except ValueError:
        raise ApiError(f"I couldn't read the time '{value}'. Use a form like 2026-11-27 15:00.") from None


def sheet_id(value: str) -> str:
    m = re.search(r"/spreadsheets/d/([a-zA-Z0-9_-]{20,})", value or "")
    return m.group(1) if m else (value or "").strip()


# ---------------------------------------------------------------- OAuth


class _OneShot(http.server.BaseHTTPRequestHandler):
    result: dict[str, str] = {}

    def do_GET(self):  # noqa: N802
        q = dict(urllib.parse.parse_qsl(urllib.parse.urlparse(self.path).query))
        if "code" not in q and "error" not in q:
            self.send_response(404)
            self.end_headers()
            return
        type(self).result = q
        ok = "code" in q
        page = (
            "<h2>Zuvo is connected to Google.</h2><p>You can close this tab.</p>"
            if ok
            else f"<h2>Google sign-in didn't finish</h2><p>{html.escape(q.get('error', ''))}</p>"
        )
        body = f"<!doctype html><meta charset=utf-8><body style='font-family:sans-serif;padding:40px'>{page}".encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *_a):  # keep codes out of the logs
        pass


def sign_in(client_id: str, client_secret: str, timeout: float = 180.0, open_browser=webbrowser.open) -> dict:
    """Run the browser consent flow. Returns {"refresh_token", "access_token", "expires_at"}."""
    if not client_id or not client_secret:
        raise ApiError("Paste your Google OAuth client ID and secret first.")
    handler = type("_Handler", (_OneShot,), {"result": {}})
    server = http.server.HTTPServer(("127.0.0.1", 0), handler)
    server.timeout = 1.0
    port = server.server_address[1]
    redirect = f"http://127.0.0.1:{port}/"
    verifier = _b64url(secrets.token_bytes(48))
    state = secrets.token_urlsafe(24)
    url = (
        AUTH_URL
        + "?"
        + urllib.parse.urlencode(
            {
                "client_id": client_id,
                "redirect_uri": redirect,
                "response_type": "code",
                "scope": " ".join(SCOPES),
                "access_type": "offline",
                "prompt": "consent",
                "state": state,
                "code_challenge": _b64url(hashlib.sha256(verifier.encode()).digest()),
                "code_challenge_method": "S256",
            }
        )
    )
    try:
        open_browser(url)
        deadline = time.monotonic() + timeout
        while not handler.result and time.monotonic() < deadline:
            server.handle_request()
    finally:
        server.server_close()
    q = handler.result
    if not q:
        raise ApiError("Google sign-in timed out. Press Sign in with Google again when you're ready.")
    if q.get("state") != state:
        raise ApiError("Google sign-in reply didn't match (state check failed), so I ignored it. Try again.")
    if "error" in q:
        raise ApiError(f"Google sign-in was cancelled ({q['error']}).")
    api = Api("Google", auth=None)
    try:
        tok = api.request(
            "POST",
            TOKEN_URL,
            data={
                "code": q["code"],
                "client_id": client_id,
                "client_secret": client_secret,
                "redirect_uri": redirect,
                "grant_type": "authorization_code",
                "code_verifier": verifier,
            },
            auth=False,
        )
    finally:
        api.close()
    if not tok.get("refresh_token"):
        raise ApiError(
            "Google didn't give a long-lived token. Remove Zuvo at myaccount.google.com/permissions and try again."
        )
    return {
        "refresh_token": tok["refresh_token"],
        "access_token": tok.get("access_token", ""),
        "expires_at": time.time() + float(tok.get("expires_in", 3600)) - 60,
    }


# ---------------------------------------------------------------- connector


class Google(Connector):
    id = "google"
    name = "Google"
    blurb = "Gmail, Google Calendar and Google Sheets: read and draft email, check and book your calendar, read and fill sheets."
    category = "Email & calendar"
    docs_url = "https://console.cloud.google.com/apis/credentials"
    steps = [
        "In Google Cloud Console create a project, then enable the Gmail, Google Calendar, Google Sheets and Google Drive APIs.",
        "OAuth consent screen: External, add yourself as a test user.",
        "Credentials > Create credentials > OAuth client ID > Desktop app. Copy the client ID and secret here.",
        "Press Sign in with Google and allow access in the browser tab that opens.",
    ]
    fields = [
        Field("client_id", "OAuth client ID", secret=False, placeholder="1234-abc.apps.googleusercontent.com"),
        Field("client_secret", "OAuth client secret", placeholder="GOCSPX-..."),
    ]
    oauth = True
    scopes = [
        "Read your Gmail",
        "Write Gmail drafts, and send mail only after you approve it",
        "Read your calendar and add events",
        "Read and edit Google Sheets",
        "See Drive file names (not their contents)",
    ]
    keywords = (
        r"\b(e-?mails?|inbox|gmail|mail|unread|reply to|calendar|agenda|meetings?|schedule|book (a|an)|invite|"
        r"free (time|slot)|availability|sheets?|spreadsheet|google)\b"
    )

    def __init__(self) -> None:
        super().__init__()
        self._token: tuple[str, float] = ("", 0.0)
        self._tok_lock = threading.Lock()

    def connected(self) -> bool:
        c = self.creds()
        return bool(c.get("client_id") and c.get("client_secret") and c.get("refresh_token"))

    def _access_token(self, force: bool = False) -> str:
        with self._tok_lock:
            tok, exp = self._token
            if tok and not force and time.time() < exp:
                return tok
            c = self.creds()
            if not c.get("refresh_token"):
                raise ApiError("Google isn't signed in. Open Settings > Connections > Google.", reconnect=True)
            try:
                res = Api("Google").request(
                    "POST",
                    TOKEN_URL,
                    data={
                        "client_id": c.get("client_id", ""),
                        "client_secret": c.get("client_secret", ""),
                        "refresh_token": c["refresh_token"],
                        "grant_type": "refresh_token",
                    },
                    auth=False,
                )
            except ApiError as e:
                if e.status in (400, 401):
                    raise ApiError(
                        "Google sign-in has expired or was revoked. Sign in again in Settings > Connections.",
                        e.status,
                        reconnect=True,
                    ) from None
                raise
            self._token = (res["access_token"], time.time() + float(res.get("expires_in", 3600)) - 60)
            return self._token[0]

    def make_api(self, creds: dict) -> Api:
        def refresh() -> bool:
            self._access_token(force=True)
            return True

        return Api("Google", auth=lambda: {"Authorization": f"Bearer {self._access_token()}"}, on_unauthorized=refresh)

    def close(self) -> None:
        super().close()
        with self._tok_lock:
            self._token = ("", 0.0)

    def revoke(self, creds: dict) -> bool:
        """Google lets an app cancel its own refresh token (RFC 7009). Revoking it also ends the access tokens."""
        token = creds.get("refresh_token", "")
        if not token:
            return False
        Api("Google").request("POST", REVOKE_URL, data={"token": token}, auth=False)
        return True

    def sources(self) -> list:
        from . import comms_watch

        return comms_watch.google_sources(self)

    def check(self, creds: dict) -> str:
        prof = self.api.get(f"{GMAIL}/profile")
        return prof.get("emailAddress", "your Google account")

    # ------------------------------------------------------------ Gmail

    def gmail_search(self, query: str = "is:unread in:inbox", max_results: int = 10) -> str:
        n = max(1, min(20, int(max_results or 10)))
        res = self.api.get(f"{GMAIL}/messages", params={"q": query or "in:inbox", "maxResults": n})
        ids = [m["id"] for m in res.get("messages", [])]
        if not ids:
            return f"No emails match '{query}'."
        lines = []
        for mid in ids:
            m = self.api.get(
                f"{GMAIL}/messages/{mid}",
                params=[
                    ("format", "metadata"),
                    ("metadataHeaders", "From"),
                    ("metadataHeaders", "Subject"),
                    ("metadataHeaders", "Date"),
                ],
            )
            h = {x["name"].lower(): x["value"] for x in m.get("payload", {}).get("headers", [])}
            unread = " (unread)" if "UNREAD" in m.get("labelIds", []) else ""
            lines.append(
                f"- id {mid}{unread} | {h.get('date', '')[:22]} | from {h.get('from', '?')} | {h.get('subject', '(no subject)')}\n"
                f"  {m.get('snippet', '')[:160]}"
            )
        return f"{len(lines)} email(s) for '{query}':\n" + "\n".join(lines)

    @staticmethod
    def _body(payload: dict) -> str:
        plain, htm = [], []

        def walk(p: dict) -> None:
            mime = p.get("mimeType", "")
            data = (p.get("body") or {}).get("data")
            if data and mime in ("text/plain", "text/html"):
                text = base64.urlsafe_b64decode(data + "=" * (-len(data) % 4)).decode("utf-8", "replace")
                (plain if mime == "text/plain" else htm).append(text)
            for part in p.get("parts", []) or []:
                walk(part)

        walk(payload)
        return "\n".join(plain) if plain else _strip_html("\n".join(htm))

    def gmail_read(self, message_id: str) -> str:
        m = self.api.get(f"{GMAIL}/messages/{message_id}", params={"format": "full"})
        h = {x["name"].lower(): x["value"] for x in m.get("payload", {}).get("headers", [])}
        body = self._body(m.get("payload", {})).strip()
        out = (
            f"From: {h.get('from', '')}\nTo: {h.get('to', '')}\nDate: {h.get('date', '')}\n"
            f"Subject: {h.get('subject', '')}\nThread: {m.get('threadId', '')}\n\n{body[:8000]}"
        )
        found = self._links(m.get("payload", {}))
        if found:
            out += "\n\nLinks in this email (open one with open_url only if the user wants it):\n" + _link_lines(found)
        return out

    @staticmethod
    def _parts(payload: dict) -> tuple[str, str]:
        """(plain text, raw html) of a message, for links."""
        plain, htm = [], []

        def walk(p: dict) -> None:
            mime = p.get("mimeType", "")
            data = (p.get("body") or {}).get("data")
            if data and mime in ("text/plain", "text/html"):
                text = base64.urlsafe_b64decode(data + "=" * (-len(data) % 4)).decode("utf-8", "replace")
                (plain if mime == "text/plain" else htm).append(text)
            for part in p.get("parts", []) or []:
                walk(part)

        walk(payload)
        return "\n".join(plain), "\n".join(htm)

    def _links(self, payload: dict) -> list:
        plain, htm = self._parts(payload)
        return mailsense.links(htm, plain if not htm else "")

    # ------------------------------------------------------------ email sense (mailsense.py, EMAIL.md)

    def _meta(self, mid: str) -> mailsense.Mail:
        m = self.api.get(
            f"{GMAIL}/messages/{mid}",
            params=[("format", "metadata"), ("metadataHeaders", "From"), ("metadataHeaders", "Subject"),
                    ("metadataHeaders", "Date"), ("metadataHeaders", "List-Unsubscribe")],
        )
        h = {x["name"].lower(): x["value"] for x in m.get("payload", {}).get("headers", [])}
        return mailsense.Mail(
            id=mid, sender=h.get("from", ""), subject=h.get("subject", "(no subject)"), snippet=m.get("snippet", ""),
            date=h.get("date", ""), labels=list(m.get("labelIds", [])), unsubscribe=bool(h.get("list-unsubscribe")),
        )

    def _ids(self, query: str, n: int) -> list[str]:
        res = self.api.get(f"{GMAIL}/messages", params={"q": query, "maxResults": max(1, min(50, n))})
        return [m["id"] for m in res.get("messages", [])]

    def _people_i_write_to(self) -> set[str]:
        """Addresses the user wrote to lately (cached 6 h): mail from them counts as from someone who matters."""
        cached = getattr(self, "_mine_cache", None)
        if cached and time.time() - cached[1] < 6 * 3600:
            return cached[0]
        mine: set[str] = set()
        try:
            for mid in self._ids("in:sent newer_than:90d", 25):
                m = self.api.get(f"{GMAIL}/messages/{mid}", params=[("format", "metadata"), ("metadataHeaders", "To")])
                for x in m.get("payload", {}).get("headers", []):
                    if x["name"].lower() == "to":
                        mine |= {a.lower() for a in re.findall(r"[^@\s,;<>\"]+@[^@\s,;<>\"]+\.[A-Za-z]{2,}", x["value"])}
        except ApiError:
            pass
        self._mine_cache = (mine, time.time())
        return mine

    def gmail_day(self, day: str = "today", important_only: bool = True, max_results: int = 12) -> str:
        w = mailsense.window(day)
        n = max(1, min(25, int(max_results or 12)))
        mine = self._people_i_write_to()
        mails = [mailsense.rate(self._meta(i), mine) for i in self._ids(w.gmail_query(), 40)]
        if w.future:
            mails = [m for m in mails if mailsense.mentions_day(f"{m.subject} {m.snippet}", w.start)]
        if not mails:
            what = f"about {w.label}" if w.future else f"for {w.label}"
            return f"No emails {what}."
        keep, rest = mailsense.important(mails)
        shown = (keep if important_only else keep + rest)[:n]
        head = (f"Emails that mention {w.label} (from the last 7 days)" if w.future else f"Emails for {w.label}")
        if not shown:
            return f"{head}: {len(mails)} email(s), none look important (newsletters, promotions, automatic mail)."
        lines = [
            f"- id {m.id}{' (unread)' if 'UNREAD' in m.labels else ''} | {m.score}/100 | from {m.sender} | {m.subject}\n"
            f"  why: {'; '.join(m.why) or 'ordinary'} | {m.snippet[:150]}"
            for m in shown
        ]
        skipped = len(mails) - len(shown)
        tail = f"\n({skipped} less important email(s) not shown: newsletters, promotions, automatic mail.)" if skipped else ""
        return f"{head}, most important first:\n" + "\n".join(lines) + tail + (
            "\nRead one in full with gmail_read(id); it lists its apply / job / client links.")

    _WANT = {
        "jobs": "(job OR jobs OR hiring OR role OR position OR apply OR application OR interview OR opportunity OR vacancy OR recruiter)",
        "clients": "(project OR proposal OR freelance OR quote OR quotation OR contract OR budget OR brief OR upwork OR fiverr "
                   "OR \"looking for\" OR inquiry OR enquiry)",
    }

    def email_opportunities(self, days: int = 7, want: str = "both", save_as_leads: bool = False, max_results: int = 8) -> str:
        d = max(1, min(60, int(days or 7)))
        w = (want or "both").lower()
        terms = self._WANT["jobs"] if w.startswith("job") else self._WANT["clients"] if w.startswith("client") else (
            f"({self._WANT['jobs']} OR {self._WANT['clients']})")
        mails = [mailsense.rate(self._meta(i), self._people_i_write_to()) for i in self._ids(f"newer_than:{d}d in:inbox {terms}", 30)]
        good = [m for m in mails if set(m.kinds) & {"job", "client", "interview"} and m.score >= 35]
        good.sort(key=lambda m: -m.score)
        good = good[: max(1, min(15, int(max_results or 8)))]
        if not good:
            return f"No job or client emails in the last {d} days."
        blocks, saved = [], 0
        for m in good:
            full = self.api.get(f"{GMAIL}/messages/{m.id}", params={"format": "full"})
            found = self._links(full.get("payload", {}))
            kind = "interview" if "interview" in m.kinds else "client" if "client" in m.kinds else "job"
            blocks.append(
                f"- [{kind}] id {m.id} | {m.score}/100 | from {m.sender} | {m.subject}\n  {m.snippet[:160]}\n"
                + (_link_lines(found, indent="  ") if found else "  (no apply/job/client link in it)")
            )
            if save_as_leads:
                try:
                    from .. import leads

                    url = next((x.url for x in found if x.kind in ("apply", "job", "client") and not x.warning), "") or (
                        f"https://mail.google.com/mail/u/0/#all/{m.id}")
                    leads.add_manual(m.subject, mailsense.sender_name(m.sender), url, m.snippet, source="email")
                    saved += 1
                except Exception:
                    pass
        note = f"\nSaved {saved} as leads." if save_as_leads else ""
        return (f"{len(good)} job/client email(s) from the last {d} days, best first:\n" + "\n".join(blocks) + note +
                "\nOpen an apply link with open_url when the user picks one. Never fill in or submit an application "
                "without the user's go-ahead.")

    def email_find_address(self, name: str) -> str:
        who = " ".join((name or "").split())
        if not who:
            return "Say whose address to look for."
        q = f'from:"{who}" OR to:"{who}" OR cc:"{who}"'
        found: dict[str, int] = {}
        for mid in self._ids(q, 15):
            m = self.api.get(f"{GMAIL}/messages/{mid}",
                             params=[("format", "metadata"), ("metadataHeaders", "From"), ("metadataHeaders", "To"), ("metadataHeaders", "Cc")])
            for x in m.get("payload", {}).get("headers", []):
                for part in re.split(r",(?![^<]*>)", x.get("value", "")):
                    addr, label = mailsense.sender_email(part), mailsense.sender_name(part)
                    if "@" in addr and (mailsense.recipients.same_person(label, who) or who.lower().replace(" ", "") in addr):
                        found[addr] = found.get(addr, 0) + 1
        if not found:
            return (f"No address for {who} in your Gmail. Ask the user for it; never guess an address "
                    "(firstname@company.com guesses bounce or reach the wrong person).")
        best = sorted(found.items(), key=lambda kv: -kv[1])
        return f"Addresses for {who} found in your Gmail: " + ", ".join(f"{a} (in {c} email(s))" for a, c in best)

    def gmail_send_each(self, emails: list) -> str:
        notes = mailsense.check_batch(emails, mailsense.recipients.STATE.goal)
        if notes:
            return "Not sent, checked in code: " + "; ".join(notes[:8])
        out = []
        for n, it in enumerate(emails, 1):
            try:
                if n > 1:
                    time.sleep(0.8)  # a burst of identical-looking sends is what spam filters watch for
                res = self.gmail_send(it["to"], it.get("subject", ""), it["body"], it.get("cc", ""))
                mailsense.remember(it["to"], it.get("name", ""), it.get("subject", ""), it["body"])
                if it.get("name"):
                    mailsense.recipients.remember(it["name"], it["body"], site="email")
                out.append(f"{n}. {it.get('name') or it['to']}: {res}")
            except Exception as e:  # one failure doesn't stop the rest, and is said plainly
                out.append(f"{n}. {it.get('name') or it['to']}: NOT sent ({e})")
        return "\n".join(out)

    def _mime(self, to: str, subject: str, body: str, cc: str = "", reply_to_id: str = "") -> dict:
        msg = EmailMessage()
        msg["To"] = ", ".join(_addresses(to))
        if cc:
            msg["Cc"] = ", ".join(_addresses(cc))
        out: dict[str, Any] = {}
        if reply_to_id:
            orig = self.api.get(
                f"{GMAIL}/messages/{reply_to_id}",
                params=[("format", "metadata"), ("metadataHeaders", "Message-ID"), ("metadataHeaders", "Subject")],
            )
            h = {x["name"].lower(): x["value"] for x in orig.get("payload", {}).get("headers", [])}
            if h.get("message-id"):
                msg["In-Reply-To"] = h["message-id"]
                msg["References"] = h["message-id"]
            if not subject:
                s = h.get("subject", "")
                subject = s if s.lower().startswith("re:") else f"Re: {s}"
            out["threadId"] = orig.get("threadId")
        msg["Subject"] = subject or "(no subject)"
        msg.set_content(body or "")
        out["raw"] = _b64url(msg.as_bytes())
        return out

    def gmail_draft(self, to: str, subject: str = "", body: str = "", cc: str = "", reply_to_id: str = "") -> str:
        d = self.api.post(f"{GMAIL}/drafts", {"message": self._mime(to, subject, body, cc, reply_to_id)})
        return f"Draft saved in Gmail (draft id {d.get('id', '?')}). It is not sent; open Gmail > Drafts to review."

    def gmail_send(self, to: str, subject: str = "", body: str = "", cc: str = "", reply_to_id: str = "") -> str:
        m = self.api.post(f"{GMAIL}/messages/send", self._mime(to, subject, body, cc, reply_to_id))
        return f"Sent to {to} (message id {m.get('id', '?')})."

    # ------------------------------------------------------------ Calendar

    def calendar_agenda(self, days: int = 1, start_date: str = "") -> str:
        start = (
            parse_when(start_date)
            if start_date
            else datetime.now().astimezone().replace(hour=0, minute=0, second=0, microsecond=0)
        )
        end = start + timedelta(days=max(1, min(31, int(days or 1))))
        res = self.api.get(
            f"{CAL}/calendars/primary/events",
            params={
                "timeMin": start.isoformat(),
                "timeMax": end.isoformat(),
                "singleEvents": "true",
                "orderBy": "startTime",
                "maxResults": 50,
            },
        )
        items = res.get("items", [])
        if not items:
            return f"Nothing on your calendar from {start:%a %d %b} to {end:%a %d %b}."
        lines = []
        for e in items:
            s = e.get("start", {})
            when = s.get("dateTime", s.get("date", ""))
            try:
                when = (
                    datetime.fromisoformat(when).astimezone().strftime("%a %d %b %H:%M")
                    if "T" in when
                    else when + " (all day)"
                )
            except ValueError:
                pass
            who = len(e.get("attendees", []))
            extra = f" · {who} people" if who else ""
            link = f" · {e['hangoutLink']}" if e.get("hangoutLink") else ""
            lines.append(f"- {when}: {e.get('summary', '(no title)')}{extra}{link} [id {e.get('id', '')}]")
        return "\n".join(lines)

    def calendar_create_event(
        self,
        title: str,
        start: str,
        end: str = "",
        duration_minutes: int = 30,
        attendees: str = "",
        description: str = "",
        location: str = "",
        video_call: bool = False,
    ) -> str:
        s = parse_when(start)
        e = parse_when(end) if end else s + timedelta(minutes=max(5, int(duration_minutes or 30)))
        if e <= s:
            raise ApiError("The event has to end after it starts.")
        body: dict[str, Any] = {
            "summary": title,
            "start": {"dateTime": s.isoformat()},
            "end": {"dateTime": e.isoformat()},
        }
        if description:
            body["description"] = description
        if location:
            body["location"] = location
        people = _addresses(attendees) if attendees else []
        if people:
            body["attendees"] = [{"email": a} for a in people]
        params: dict[str, Any] = {"sendUpdates": "all" if people else "none"}
        if video_call:
            body["conferenceData"] = {"createRequest": {"requestId": secrets.token_hex(8)}}
            params["conferenceDataVersion"] = 1
        ev = self.api.post(f"{CAL}/calendars/primary/events", body, params=params)
        meet = f" Meet link: {ev['hangoutLink']}." if ev.get("hangoutLink") else ""
        invited = f" Invites sent to {', '.join(people)}." if people else ""
        return f"Booked '{title}' on {s:%a %d %b %H:%M}-{e:%H:%M}.{invited}{meet}"

    def calendar_free_slots(
        self, date: str = "", duration_minutes: int = 30, day_start: int = 9, day_end: int = 18
    ) -> str:
        day = parse_when(date) if date else datetime.now().astimezone()
        lo = day.replace(hour=max(0, min(23, int(day_start))), minute=0, second=0, microsecond=0)
        hi = day.replace(hour=max(1, min(23, int(day_end))), minute=0, second=0, microsecond=0)
        if not date:
            lo = max(lo, datetime.now().astimezone())
        res = self.api.post(
            f"{CAL}/freeBusy", {"timeMin": lo.isoformat(), "timeMax": hi.isoformat(), "items": [{"id": "primary"}]}
        )
        busy = [
            (
                datetime.fromisoformat(b["start"].replace("Z", "+00:00")),
                datetime.fromisoformat(b["end"].replace("Z", "+00:00")),
            )
            for b in res.get("calendars", {}).get("primary", {}).get("busy", [])
        ]
        need = timedelta(minutes=max(5, int(duration_minutes or 30)))
        free, cur = [], lo
        for b0, b1 in sorted(busy):
            if b0 - cur >= need:
                free.append((cur, b0))
            cur = max(cur, b1)
        if hi - cur >= need:
            free.append((cur, hi))
        if not free:
            return f"No free {need.seconds // 60}-minute slot on {lo:%a %d %b} between {day_start}:00 and {day_end}:00."
        return f"Free on {lo:%a %d %b}: " + ", ".join(f"{a.astimezone():%H:%M}-{b.astimezone():%H:%M}" for a, b in free)

    # ------------------------------------------------------------ Sheets

    def _resolve_sheet(self, spreadsheet: str) -> str:
        sid = sheet_id(spreadsheet)
        if re.fullmatch(r"[a-zA-Z0-9_-]{25,}", sid):
            return sid
        safe = sid.replace("\\", "\\\\").replace("'", "\\'")
        res = self.api.get(
            DRIVE,
            params={
                "q": f"mimeType='application/vnd.google-apps.spreadsheet' and trashed=false and name contains '{safe}'",
                "fields": "files(id,name)",
                "pageSize": 5,
                "orderBy": "modifiedTime desc",
            },
        )
        files = res.get("files", [])
        if not files:
            raise ApiError(f"I couldn't find a Google Sheet called '{spreadsheet}'.")
        return files[0]["id"]

    def sheets_find(self, name: str = "") -> str:
        q = "mimeType='application/vnd.google-apps.spreadsheet' and trashed=false"
        if name:
            q += " and name contains '" + name.replace("\\", "\\\\").replace("'", "\\'") + "'"
        res = self.api.get(
            DRIVE,
            params={"q": q, "fields": "files(id,name,modifiedTime)", "pageSize": 15, "orderBy": "modifiedTime desc"},
        )
        files = res.get("files", [])
        if not files:
            return "No matching Google Sheets."
        return "\n".join(f"- {f['name']} (id {f['id']}, edited {f.get('modifiedTime', '')[:10]})" for f in files)

    def sheets_read(self, spreadsheet: str, range: str = "") -> str:  # noqa: A002
        sid = self._resolve_sheet(spreadsheet)
        if not range:
            meta = self.api.get(f"{SHEETS}/{sid}", params={"fields": "properties.title,sheets.properties.title"})
            range = meta["sheets"][0]["properties"]["title"]  # noqa: A001
        res = self.api.get(f"{SHEETS}/{sid}/values/{urllib.parse.quote(range, safe='!:')}")
        rows = res.get("values", [])
        if not rows:
            return f"{range} is empty."
        shown = rows[:200]
        text = "\n".join(" | ".join(str(c) for c in r) for r in shown)
        more = f"\n...and {len(rows) - 200} more rows." if len(rows) > 200 else ""
        return f"{res.get('range', range)} ({len(rows)} rows):\n{text}{more}"

    def sheets_append(self, spreadsheet: str, rows: list, range: str = "") -> str:  # noqa: A002
        sid = self._resolve_sheet(spreadsheet)
        if isinstance(rows, str):
            rows = [[c.strip() for c in line.split("|")] for line in rows.splitlines() if line.strip()]
        rows = [r if isinstance(r, list) else [r] for r in rows][:500]
        if not rows:
            raise ApiError("Nothing to add.")
        if not range:
            meta = self.api.get(f"{SHEETS}/{sid}", params={"fields": "sheets.properties.title"})
            range = meta["sheets"][0]["properties"]["title"]  # noqa: A001
        res = self.api.post(
            f"{SHEETS}/{sid}/values/{urllib.parse.quote(range, safe='!:')}:append",
            {"values": rows},
            params={"valueInputOption": "USER_ENTERED", "insertDataOption": "INSERT_ROWS"},
        )
        upd = res.get("updates", {})
        return f"Added {upd.get('updatedRows', len(rows))} row(s) to {upd.get('updatedRange', range)}."

    def sheets_export_leads(self, spreadsheet: str = "", min_score: int = 0, limit: int = 100) -> str:
        from .. import leads

        rows = leads.list_leads(limit=max(1, min(200, int(limit or 100))), min_score=int(min_score or 0))
        if not rows:
            return "There are no saved leads to export yet."
        header = ["Score", "Title", "Company", "Status", "Email", "Location", "Posted", "Source", "Link", "Why"]
        values = [
            [
                r["score"],
                r["title"],
                r["company"],
                r["status"],
                r["email"],
                r["location"],
                r["posted"],
                r["source"],
                r["url"],
                r["why"],
            ]
            for r in rows
        ]
        if spreadsheet:
            sid = self._resolve_sheet(spreadsheet)
            self.sheets_append(sid, values)
            return f"Added {len(values)} leads to your sheet."
        title = f"Zuvo leads {datetime.now():%Y-%m-%d}"
        sheet = self.api.post(SHEETS, {"properties": {"title": title}})
        sid = sheet["spreadsheetId"]
        self.api.put(
            f"{SHEETS}/{sid}/values/A1",
            {"values": [header, *values]},
            params={"valueInputOption": "USER_ENTERED"},
        )
        return f"Created the sheet '{title}' with {len(values)} leads: {sheet.get('spreadsheetUrl', '')}"

    # ------------------------------------------------------------ tools

    def actions(self) -> list[Action]:
        S = {"type": "string"}

        def mail_preview(verb: str):
            return lambda a: (
                f"{verb} this email?\nTo: {a.get('to', '')}"
                + (f"\nCc: {a['cc']}" if a.get("cc") else "")
                + f"\nSubject: {a.get('subject', '') or '(reply)'}\n\n{str(a.get('body', ''))[:600]}"
            )

        mail_props = {
            "to": {**S, "description": "Recipient email address(es), comma separated"},
            "subject": {**S, "description": "Subject. Leave empty when replying to keep 'Re: ...'"},
            "body": {**S, "description": "Plain-text body"},
            "cc": {**S, "description": "Optional Cc addresses"},
            "reply_to_id": {**S, "description": "Optional: the message id being replied to (from gmail_search)"},
        }
        return [
            Action(
                "gmail_search",
                "Search the user's Gmail with Gmail search syntax (e.g. 'is:unread', 'from:alice newer_than:7d', "
                "'subject:invoice'). Returns ids, senders, subjects and snippets.",
                self.gmail_search,
                {
                    "query": {**S, "description": "Gmail search query; default unread inbox"},
                    "max_results": {"type": "integer"},
                },
                external=True,
            ),
            Action(
                "gmail_read",
                "Read one email in full by its id (from gmail_search).",
                self.gmail_read,
                {"message_id": S},
                ["message_id"],
                external=True,
            ),
            Action(
                "gmail_draft",
                "Write an email (or a reply) into the user's Gmail Drafts without sending it. Prefer this over "
                "gmail_send unless the user clearly said to send.",
                self.gmail_draft,
                mail_props,
                ["to", "body"],
                approval="ask",
                preview=mail_preview("Save as a draft"),
            ),
            Action(
                "gmail_send",
                "Send an email (or a reply) from the user's Gmail. Only when the user asked to send.",
                self.gmail_send,
                mail_props,
                ["to", "body"],
                approval="always",
                preview=mail_preview("Send"),
            ),
            Action(
                "gmail_day",
                "The user's important emails for a day: 'today', 'yesterday', a weekday, 'this week', or YYYY-MM-DD. "
                "'tomorrow' (or any day ahead) = recent emails about that day (meetings, interviews, deadlines). Ranked "
                "in code (important/starred, a real person, jobs, clients, interviews, money, deadlines); newsletters "
                "and promotions are left out unless important_only=false. Use for 'open/read/check today's emails'.",
                self.gmail_day,
                {"day": {**S, "description": "today, yesterday, tomorrow, monday, this week, 2026-12-01"},
                 "important_only": {"type": "boolean"}, "max_results": {"type": "integer"}},
                external=True,
            ),
            Action(
                "email_opportunities",
                "Job and client emails from the last `days` days with the apply / job post / client brief links "
                "inside them (sorted, tracking and unsubscribe links removed, odd links flagged). want = jobs, "
                "clients or both. save_as_leads=true adds them to the saved leads.",
                self.email_opportunities,
                {"days": {"type": "integer"}, "want": S, "save_as_leads": {"type": "boolean"},
                 "max_results": {"type": "integer"}},
                external=True,
            ),
            Action(
                "email_find_address",
                "Find a person's email address in the user's Gmail (people they emailed or got mail from). Never guess "
                "an address; if it isn't found, ask the user.",
                self.email_find_address,
                {"name": S},
                ["name"],
                external=True,
            ),
            Action(
                "gmail_send_each",
                "Send several personal emails at once (founders, recruiters, seniors, clients), one written for EACH "
                "person: emails = [{to, name, subject, body}]. Each body greets that person by name, says something "
                "specific about them or their company, one line on what the user offers, and ends with one question. "
                "Checked in code (right name, no filler, no repeats, nobody emailed twice); one approval card shows "
                f"all of them. At most {mailsense.MAX_EACH} per call. Only when the user asked to send.",
                self.gmail_send_each,
                {"emails": {"type": "array", "items": {"type": "object", "properties": {
                    "to": S, "name": S, "subject": S, "body": S, "cc": S}, "required": ["to", "name", "subject", "body"]}}},
                ["emails"],
                approval="always",
                preview=lambda a: f"Send these {len(a.get('emails') or [])} emails?\n\n" + "\n\n".join(
                    f"{n}. To: {e.get('name', '')} <{e.get('to', '')}>\nSubject: {e.get('subject', '')}\n{str(e.get('body', ''))[:500]}"
                    for n, e in enumerate(a.get("emails") or [], 1) if isinstance(e, dict)),
            ),
            Action(
                "calendar_agenda",
                "What's on the user's Google Calendar: today by default, or `days` days from `start_date` (YYYY-MM-DD).",
                self.calendar_agenda,
                {"days": {"type": "integer"}, "start_date": S},
                external=True,
            ),
            Action(
                "calendar_free_slots",
                "Find free time on a day (YYYY-MM-DD, default today) for a meeting of `duration_minutes`, within working hours.",
                self.calendar_free_slots,
                {
                    "date": S,
                    "duration_minutes": {"type": "integer"},
                    "day_start": {"type": "integer"},
                    "day_end": {"type": "integer"},
                },
            ),
            Action(
                "calendar_create_event",
                "Add an event to the user's Google Calendar. Times are local, like '2026-11-27 15:00'. Attendees get "
                "an invite email. video_call=true adds a Google Meet link.",
                self.calendar_create_event,
                {
                    "title": S,
                    "start": S,
                    "end": S,
                    "duration_minutes": {"type": "integer"},
                    "attendees": {**S, "description": "Comma-separated emails to invite"},
                    "description": S,
                    "location": S,
                    "video_call": {"type": "boolean"},
                },
                ["title", "start"],
                approval="always",
                preview=lambda a: (
                    f"Add '{a.get('title', '')}' at {a.get('start', '')} to your calendar"
                    + (f" and email invites to {a['attendees']}" if a.get("attendees") else "")
                    + "?"
                ),
            ),
            Action(
                "sheets_find",
                "List the user's Google Sheets, optionally filtered by name.",
                self.sheets_find,
                {"name": S},
            ),
            Action(
                "sheets_read",
                "Read cells from a Google Sheet. `spreadsheet` is its name, link or id; `range` like 'Sheet1!A1:F50' (default: first tab).",
                self.sheets_read,
                {"spreadsheet": S, "range": S},
                ["spreadsheet"],
                external=True,
            ),
            Action(
                "sheets_append",
                "Add rows to the end of a Google Sheet. rows = list of rows, each a list of cell values.",
                self.sheets_append,
                {"spreadsheet": S, "rows": {"type": "array", "items": {"type": "array", "items": {}}}, "range": S},
                ["spreadsheet", "rows"],
                approval="ask",
                preview=lambda a: f"Add {len(a.get('rows') or [])} row(s) to the sheet '{a.get('spreadsheet', '')}'?",
            ),
            Action(
                "sheets_export_leads",
                "Put the user's saved leads into Google Sheets: a new sheet, or appended to `spreadsheet` if given.",
                self.sheets_export_leads,
                {"spreadsheet": S, "min_score": {"type": "integer"}, "limit": {"type": "integer"}},
                approval="ask",
                preview=lambda a: "Export your saved leads to Google Sheets?",
            ),
        ]
