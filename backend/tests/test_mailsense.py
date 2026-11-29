"""Email sense (mailsense.py) and the new Gmail tools: days, importance, links, personal emails, the send check."""

from __future__ import annotations

import base64
from datetime import datetime, timedelta

import pytest

from app import config, mailsense, recipients


@pytest.fixture(autouse=True)
def _files(tmp_path, monkeypatch):
    monkeypatch.setattr(mailsense, "FILE", tmp_path / "emailed.json")
    monkeypatch.setattr(recipients, "FILE", tmp_path / "contacted.json")
    recipients.set_goal("")


NOW = datetime(2026, 11, 29, 15, 0).astimezone()  # a Sunday


def test_days():
    w = mailsense.window("today", NOW)
    assert w.start.date() == NOW.date() and not w.future and "today" in w.label
    y = mailsense.window("yesterday's emails", NOW)
    assert y.start.date() == (NOW - timedelta(days=1)).date()
    t = mailsense.window("tomorrow", NOW)
    assert t.future and t.start.date() == (NOW + timedelta(days=1)).date()
    assert "after:" in t.gmail_query() and "before:" not in t.gmail_query()
    fri = mailsense.window("friday", NOW)
    assert fri.start.weekday() == 4 and fri.start < NOW
    assert mailsense.window("next monday", NOW).start.date() == (NOW + timedelta(days=1)).date()
    assert mailsense.window("this week", NOW).start.date() == (NOW - timedelta(days=6)).date()
    assert mailsense.window("2026-11-20", NOW).start.day == 20
    assert mailsense.window("kal raat", NOW).start.date() == (NOW - timedelta(days=1)).date()


def test_mentions_day():
    mon = NOW + timedelta(days=1)
    assert mailsense.mentions_day("Interview tomorrow at 3pm", mon, NOW)
    assert mailsense.mentions_day("See you Monday", mon, NOW)
    assert mailsense.mentions_day("Due 30 Nov", mon, NOW)
    assert not mailsense.mentions_day("Weekly newsletter", mon, NOW)


def _m(**kw):
    return mailsense.rate(mailsense.Mail(id="x", **kw))


def test_importance_ranks_people_jobs_over_promos():
    interview = _m(sender="Sara Khan <sara@acme.com>", subject="Interview for the backend role", labels=["IMPORTANT", "UNREAD"])
    promo = _m(sender="Shop <news@shop.com>", subject="50% off this weekend", labels=["CATEGORY_PROMOTIONS"], unsubscribe=True)
    alert = _m(sender="LinkedIn Jobs <jobs-noreply@linkedin.com>", subject="Senior Node.js Engineer at Systems", unsubscribe=True)
    client = _m(sender="Ali <ali@startup.io>", subject="Need a developer for our project, budget $3k")
    assert interview.score > client.score > promo.score
    assert "interview" in interview.kinds and "client" in client.kinds and "job" in alert.kinds
    keep, rest = mailsense.important([promo, interview, client])
    assert keep[0] is interview and promo in rest
    assert "from a person" in interview.why


def test_links_unwrap_sort_and_drop_junk():
    html = (
        '<a href="https://www.google.com/url?q=https://boards.greenhouse.io/acme/jobs/123&sa=D">Apply now</a>'
        '<a href="https://acme.com/unsubscribe?u=1">Unsubscribe</a>'
        '<a href="https://track.example.com/open?id=1"><img src="x.png"></a>'
        '<a href="https://www.upwork.com/jobs/~01abc">View the project</a>'
        '<a href="https://evil.example.net/login">www.linkedin.com/jobs</a>'
        '<a href="https://meet.google.com/abc-defg-hij">Join the meeting</a>'
        '<a href="https://acme.com/about">About us</a>'
    )
    found = mailsense.links(html)
    kinds = [x.kind for x in found]
    assert kinds[0] == "apply" and found[0].url == "https://boards.greenhouse.io/acme/jobs/123"
    assert "client" in kinds and "meeting" in kinds
    assert not any("unsubscribe" in x.url for x in found)
    assert not any("about" in x.url for x in found)
    odd = next(x for x in found if "evil" in x.url)
    assert "linkedin.com" in odd.warning


GOOD = {"to": "sara@acme.com", "name": "Sara Khan", "subject": "Backend help for Acme's payments team",
        "body": "Hi Sara, you lead hiring for Acme's payments team. I've built Node.js payment backends for 6 years. "
                "Are you looking for a senior backend engineer this quarter?"}


def test_personal_email_checks():
    assert mailsense.problems(GOOD) == []
    wrong = {**GOOD, "body": GOOD["body"].replace("Hi Sara", "Hi Usman")}
    assert any("greets Usman" in p for p in mailsense.problems(wrong))
    filler = {**GOOD, "body": "Hi Sara, hope you're doing well. I'd love to connect."}
    assert any("filler" in p for p in mailsense.problems(filler))
    assert any("not one email" in p for p in mailsense.problems({**GOOD, "to": "sara at acme"}))


def test_batch_refuses_repeats_and_already_emailed():
    other = {**GOOD, "to": "omar@beta.io", "name": "Omar", "body": GOOD["body"].replace("Hi Sara", "Hi Omar")}
    notes = mailsense.check_batch([GOOD, other])
    assert any("say the same thing" in n for n in notes)
    assert mailsense.check_batch([GOOD]) == []
    mailsense.remember("sara@acme.com", "Sara Khan", "x", "y")
    assert any("already emailed" in n for n in mailsense.check_batch([GOOD]))
    recipients.set_goal("email Sara again about the role")
    assert mailsense.check_batch([GOOD]) == []
    assert any("too many" in n for n in mailsense.check_batch([GOOD] * (mailsense.MAX_EACH + 1)))


def test_policy_engine_denies_a_bad_batch_before_the_card():
    from app import policy_engine

    assert mailsense.refusal("gmail_send_each", {"emails": [GOOD]}) == ""
    bad = mailsense.refusal("gmail_send_each", {"emails": [{**GOOD, "body": "Hi Usman, let's connect."}]})
    assert bad.startswith("Not sent, checked in code")
    assert mailsense.refusal("gmail_send", {"to": "a@b.co", "body": "x"}) == ""
    assert "mailsense.py" in policy_engine.SAFETY_FILES and "typofix.py" in policy_engine.SAFETY_FILES


# --- the connector methods, against a fake Gmail


def _b64(s: str) -> str:
    return base64.urlsafe_b64encode(s.encode()).decode().rstrip("=")


class FakeGmail:
    def __init__(self, msgs):
        self.msgs = msgs  # id -> dict(from, subject, snippet, labels, html)
        self.sent = []
        self.queries = []

    def get(self, url, params=None):
        if url.endswith("/messages"):
            q = dict(params)["q"]
            self.queries.append(q)
            if "in:sent" in q:
                return {"messages": []}
            return {"messages": [{"id": i} for i in self.msgs]}
        mid = url.rsplit("/", 1)[-1]
        m = self.msgs[mid]
        headers = [{"name": "From", "value": m["from"]}, {"name": "Subject", "value": m["subject"]},
                   {"name": "Date", "value": "Sun, 29 Nov 2026 10:00"}, {"name": "To", "value": "me@x.com"}]
        if m.get("unsub"):
            headers.append({"name": "List-Unsubscribe", "value": "<mailto:u@x>"})
        payload = {"headers": headers, "mimeType": "text/html", "body": {"data": _b64(m.get("html", "<p>hi</p>"))}}
        return {"id": mid, "snippet": m.get("snippet", ""), "labelIds": m.get("labels", []), "payload": payload, "threadId": "t"}

    def post(self, url, body):
        self.sent.append(body)
        return {"id": f"s{len(self.sent)}"}


def _google(fake):
    from app.connectors.google import Google

    g = Google.__new__(Google)
    g._api = fake
    return g


MSGS = {
    "a": {"from": "Sara <sara@acme.com>", "subject": "Interview tomorrow for the backend role", "labels": ["IMPORTANT"],
          "snippet": "Can you do 3pm tomorrow?", "html": '<a href="https://boards.greenhouse.io/acme/jobs/1">Apply</a>'},
    "b": {"from": "Deals <news@shop.com>", "subject": "Black Friday 70% off", "labels": ["CATEGORY_PROMOTIONS"], "unsub": True},
}


def test_gmail_day_and_opportunities():
    fake = FakeGmail(MSGS)
    g = _google(fake)
    out = g.gmail_day("today")
    assert "Interview tomorrow" in out and "Black Friday" not in out and "1 less important" in out
    assert "tomorrow" in g.gmail_day("tomorrow")
    opp = g.email_opportunities(days=7)
    assert "[interview]" in opp and "greenhouse.io/acme/jobs/1" in opp and "Black Friday" not in opp
    assert "Links in this email" in g.gmail_read("a")


def test_send_each_sends_one_per_person_and_remembers():
    fake = FakeGmail({})
    g = _google(fake)
    other = {"to": "omar@beta.io", "name": "Omar", "subject": "Your hiring at Beta",
             "body": "Hi Omar, Beta just raised its seed round and is growing the mobile team. I ship React Native apps. "
                     "Do you need a contract mobile developer in December?"}
    out = g.gmail_send_each([GOOD, other])
    assert len(fake.sent) == 2 and "1. Sara Khan" in out and "2. Omar" in out
    assert mailsense.emailed("omar@beta.io")
    again = g.gmail_send_each([GOOD])
    assert again.startswith("Not sent") and len(fake.sent) == 2


def test_tool_registration_and_approval():
    from app.autonomy import HardConfirm
    from app.connectors.google import Google

    acts = {a.name: a for a in Google.actions(Google.__new__(Google))}
    for n in ("gmail_day", "email_opportunities", "email_find_address", "gmail_send_each"):
        assert n in acts
    assert acts["gmail_send_each"].approval == "always" and acts["gmail_day"].approval == "none"
    card = acts["gmail_send_each"].preview({"emails": [GOOD]})
    assert "Sara Khan <sara@acme.com>" in card
    assert HardConfirm  # the "always" level becomes a HardConfirm in connectors._confirm_rule
