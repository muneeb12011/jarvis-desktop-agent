"""Outlook in one step (no clicking through compose), the address-is-not-a-send fix, and the CRM step."""

from __future__ import annotations

import urllib.parse

import pytest

from app import autonomy, contracts
from app.sales import batches, crm
from app.tools import outlook_tools


def test_web_compose_link_fills_everything():
    link = outlook_tools.compose_link("rita@raidsai.ai; ali@x.com", "Quote for 50 boxes", "Hi Rita,\nHere it is & more", "boss@x.com")
    q = urllib.parse.parse_qs(urllib.parse.urlparse(link).query)
    assert link.startswith("https://outlook.office.com/mail/deeplink/compose?")
    assert q["to"] == ["rita@raidsai.ai;ali@x.com"] and q["cc"] == ["boss@x.com"]
    assert q["body"] == ["Hi Rita,\nHere it is & more"] and q["subject"] == ["Quote for 50 boxes"]
    assert outlook_tools.compose_link("a@b.co", "s", "b", account="personal").startswith("https://outlook.live.com/")


def test_outlook_email_checks_before_anything(monkeypatch):
    opened = []
    monkeypatch.setattr(outlook_tools, "_desktop", lambda: False)
    monkeypatch.setattr("app.tools.web.open_url", lambda url: opened.append(url) or f"Opened {url[:30]}")
    bad = outlook_tools.outlook_email("rita at raidsai", "Hi", "text")
    assert not bad.ok and "not an email address" in bad.text and not opened
    assert not outlook_tools.outlook_email("rita@raidsai.ai", "", "text").ok
    res = outlook_tools.outlook_email("rita@raidsai.ai", "Quote", "Hi Rita,\nthe quote.")
    assert res.ok and "already filled" in res.text and "deeplink/compose" in opened[0]
    sent = outlook_tools.outlook_email("rita@raidsai.ai", "Quote", "Hi", action="send")
    assert not sent.ok and len(opened) == 1  # the web can't send directly: one click on Send, with approval


def test_desktop_outlook_goes_through_outlook_itself(monkeypatch):
    calls = []
    monkeypatch.setattr(outlook_tools, "_desktop", lambda: True)
    monkeypatch.setattr("app.office.com.outlook_compose", lambda *a: calls.append(a) or "")
    res = outlook_tools.outlook_email("rita@raidsai.ai", "Quote", "Hi Rita", action="draft")
    assert res.ok and "Drafts" in res.text and calls[0][0] == ["rita@raidsai.ai"] and calls[0][5] == "draft"
    card = outlook_tools._send_confirm({"to": "rita@raidsai.ai", "subject": "Quote", "body": "Hi Rita,\nprice", "action": "send"})
    assert isinstance(card, autonomy.HardConfirm) and "rita@raidsai.ai" in str(card)
    assert outlook_tools._send_confirm({"to": "x@y.co", "action": "show"}) is None


def test_typing_an_address_and_enter_is_not_a_send(monkeypatch):
    from app import outbox

    monkeypatch.setattr(outbox, "is_messaging", lambda w: True)
    ctx = contracts.Context.__new__(contracts.Context)
    ctx.tool, ctx.args, ctx.window, ctx.goal = "type_text", {"text": "rita@raidsai.ai", "press_enter": True}, "Mail - Outlook", ""
    ctx.pending_text, ctx.element_name = "", ""
    assert contracts._is_send(ctx) is None
    assert contracts._send_pre(ctx) is None
    ctx.args = {"text": "Hi Rita, here is the quote", "press_enter": True}
    assert contracts._is_send(ctx) == "Hi Rita, here is the quote"


class FakeHub:
    def __init__(self):
        self.calls = []

    def post(self, path, body=None, **kw):
        self.calls.append((path, body))
        if path.endswith("contacts/batch/upsert"):
            return {"results": [{"id": str(100 + i), "properties": {"email": x["id"]}} for i, x in enumerate(body["inputs"])]}
        return {"id": "900"}


def test_crm_push_hubspot_upserts_by_email_and_never_twice():
    b = batches.create("leads", ["Business name", "Contact name", "Email", "Phone", "Website", "Amount", "Product"], [
        {"Business name": "Ali Traders", "Contact name": "Ali Khan", "Email": "Ali@AliTraders.pk; info@x.pk", "Phone": "0300 1234567, 042 111",
         "Website": "https://alitraders.pk", "Amount": "Rs 12,500", "Product": "Tape"},
        {"Business name": "Sara Bakery", "Contact name": "", "Email": "", "Phone": "042 222", "Website": "sarabakery.pk/home"},
        {"Business name": "", "Contact name": "", "Email": "", "Phone": ""},
    ])
    hub = FakeHub()
    res = crm.push_hubspot(b["id"], deals=True, api=hub)
    assert res["added"] == 1 and res["companies"] == 1 and res["deals"] == 1 and res["failed"] == 0
    up = hub.calls[0][1]["inputs"][0]
    assert up["id"] == "ali@alitraders.pk" and up["properties"]["firstname"] == "Ali" and up["properties"]["lastname"] == "Khan"
    assert up["properties"]["company"] == "Ali Traders" and up["properties"]["phone"] == "0300 1234567"
    deal = hub.calls[1][1]
    assert deal["properties"]["amount"] == "12500.0" and deal["associations"][0]["to"]["id"] == "100"
    assert hub.calls[2][1]["properties"]["domain"] == "sarabakery.pk"
    rows = batches.get(b["id"])["rows"]
    assert rows[0]["CRM"].startswith("hubspot contact 100") and rows[2]["CRM"].startswith("skipped")
    again = crm.push_hubspot(b["id"], api=FakeHub())
    assert again["added"] == 0 and again["companies"] == 0  # already in: nothing sent twice


def test_crm_export_for_other_crms(tmp_path):
    b = batches.create("leads", ["Name", "E-mail", "Company"], [{"Name": "Sara Ahmed", "E-mail": "sara@y.com", "Company": "Y"}])
    res = crm.export(b["id"], "pipedrive", str(tmp_path / "pd.csv"))
    text = (tmp_path / "pd.csv").read_text(encoding="utf-8-sig").splitlines()
    assert res["rows"] == 1 and text[0].startswith("Person - Name,Person - Email,Organization - Name")
    assert text[1] == "Sara Ahmed,sara@y.com,Y"
    with pytest.raises(ValueError):
        crm.export(b["id"], "mystery")


def test_crm_tool_asks_first_and_job_includes_crm():
    from app.sales import playbooks
    from app.tools import sales_tools

    b = batches.create("leads", ["Email"], [{"Email": "a@b.co"}])
    card = sales_tools._crm_confirm({"batch": b["id"], "crm": "hubspot"})
    assert isinstance(card, autonomy.HardConfirm) and "1 record" in str(card)
    assert sales_tools._crm_confirm({"batch": b["id"], "crm": "zoho"}) is None
    assert "HubSpot" in playbooks.needs_approval({"crm": "hubspot"})


def test_hubspot_not_connected_says_how():
    b = batches.create("leads", ["Email"], [{"Email": "a@b.co"}])
    with pytest.raises(ValueError, match="Settings > Connections"):
        crm.push_hubspot(b["id"])
