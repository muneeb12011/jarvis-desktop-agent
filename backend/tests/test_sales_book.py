"""The sales book: small sales (ledger, payments, overdue), big sales (pipeline, follow-ups), briefing, schedules."""

from __future__ import annotations

import datetime as dt

import pytest

from app import autonomy
from app.office import business, sales_docs
from app.sales import book, playbooks


@pytest.fixture(autouse=True)
def _clean(tmp_path, monkeypatch):
    from app import config

    monkeypatch.setattr(config, "DATA_DIR", tmp_path)
    business.update({"payment_terms": "Net 15", "currency_symbol": "Rs", "tax_rate": "0"})


def _sale(kind, customer, qty, price, **kw):
    return sales_docs.make(kind, customer, [{"description": "Tape", "qty": qty, "unit_price": price}], **kw)


def test_invoice_goes_into_the_book_with_due_date_and_payments():
    inv = _sale("invoice", {"name": "Ali Traders", "email": "ali@x.pk"}, 10, 500, date="2026-11-01")
    e = book.docs(kind="Invoice")[0]
    assert e["number"] == inv["number"] and e["total"] == "5000.00" and e["due"] == "2026-11-16" and e["email"] == "ali@x.pk"
    assert e["status"] == "open"
    od = book.overdue(dt.date(2026, 12, 2))
    assert od[0]["days_late"] == 16 and od[0]["owed"] == "5000.00"
    res = book.payment("Ali", 2000)
    assert res["applied"][0][2] == "part"
    book.payment(inv["number"])
    assert book.docs(kind="Invoice")[0]["status"] == "paid" and not book.overdue(dt.date(2026, 12, 2))
    with pytest.raises(ValueError):
        book.payment("Nobody")


def test_receipt_is_a_paid_sale_and_summary_counts_it():
    today = dt.date.today()
    _sale("receipt", "Walk-in customer", 2, 250)
    _sale("invoice", "Sara Bakery", 1, 1000)
    s = book.summary("today", today)
    assert s["sales"] == 2 and s["total"] == "1500.00" and s["paid"] == "500.00" and s["owed_all"] == "1000.00"
    assert s["top"][0] == ("Sara Bakery", "1000.00")


def test_quotation_opens_a_deal_and_invoice_wins_it():
    q = _sale("quotation", "Zed Corp", 100, 50, date=dt.date.today().isoformat())
    d = book.deal_get("Zed Corp")
    assert d["stage"] == "quoted" and d["value"] == "5000.00" and d["quote"] == q["number"]
    assert d["next_date"] == (dt.date.today() + dt.timedelta(days=book.QUOTE_NUDGE_DAYS)).isoformat()
    assert book.due_followups(dt.date.today() + dt.timedelta(days=6))[0]["customer"] == "Zed Corp"
    _sale("invoice", "Zed Corp", 100, 50)
    assert book.deal_get(d["id"])["stage"] == "won"
    assert book.summary("month")["quotes_won"] == 1


def test_pipeline_stages_followups_and_weighted_value():
    book.deal_add("Mega Mart", "Shelving 2027", 200000, "meeting", next_date="2026-11-30", next_step="send the proposal")
    with pytest.raises(ValueError, match="already has an open deal"):
        book.deal_add("Mega Mart")
    book.deal_add("Tiny Shop", value=10000, stage="lead")
    book.deal_update("Mega Mart", stage="negotiating", note="wants 5% off", next_date="2026-12-05")
    d = book.deal_get("Mega Mart")
    assert d["stage"] == "negotiating" and d["notes"][-1]["text"] == "wants 5% off" and "meeting -> negotiating" in d["history"][-1]["what"]
    assert [x["customer"] for x in book.due_followups(dt.date(2026, 12, 5))] == ["Mega Mart"]
    p = book.pipeline()
    assert p["open_value"] == "210000.00" and p["weighted"] == "141000.00" and p["win_rate"] is None
    book.deal_update("Tiny Shop", stage="lost")
    assert book.pipeline()["win_rate"] == 0
    with pytest.raises(ValueError):
        book.deal_update("Mega Mart", stage="sleeping")


def test_briefing_and_excel(tmp_path):
    _sale("invoice", {"name": "Ali Traders"}, 1, 900, date="2026-10-01")
    book.deal_add("Mega Mart", value=50000, stage="quoted", next_date="2026-10-10", next_step="call about the quote")
    text = book.briefing(dt.date(2026, 12, 2))
    assert "Overdue: 1 invoice(s)" in text and "Ali Traders" in text and "Follow-ups due: Mega Mart" in text and "Pipeline:" in text
    res = book.excel(str(tmp_path / "book"))
    assert res["path"].endswith(".xlsx") and res["rows"] == 2


def test_terms_days():
    assert book.terms_days("Net 30") == 30 and book.terms_days("due on receipt") == 0 and book.terms_days("") == 30


def test_schedule_asks_once_then_runs_without_asking(monkeypatch):
    from app import routines
    from app.tools import sales_tools

    made = []
    monkeypatch.setattr(routines, "create", lambda name, trig, params, action, announce: made.append((name, params, action)) or
                        {"name": name, "trigger": trig, "params": params, "action": action})
    playbooks.save("daily orders", {"source": "outlook:order", "enter_into": "SalesPro", "crm": "hubspot"})
    assert playbooks.get("daily orders")["spec"]["crm"] == "hubspot"  # the CRM stage is kept when saved
    card = sales_tools._schedule_confirm({"what": "daily orders", "at": "09:00", "days": "weekdays"})
    assert isinstance(card, autonomy.HardConfirm) and "without asking" in str(card) and "HubSpot" in str(card)
    assert isinstance(sales_tools._playbook_confirm({"name": "daily orders"}), autonomy.HardConfirm)
    res = sales_tools.schedule_sales("daily orders", "09:00", "weekdays")
    assert res.ok and made[0][2] == "run daily orders" and made[0][1] == {"at": "09:00", "days": "weekdays"}
    assert sales_tools._playbook_confirm({"name": "daily orders"}) is None  # approved once
    playbooks.save("daily orders", {"source": "outlook:order", "enter_into": "OtherApp"})
    assert isinstance(sales_tools._playbook_confirm({"name": "daily orders"}), autonomy.HardConfirm)  # changed: asks again
    assert sales_tools.schedule_sales("briefing", "08:30").ok and made[-1][0] == "sales briefing"
    assert not sales_tools.schedule_sales("no such job").ok


def test_sales_tools_answer_in_words():
    from app.tools import sales_tools

    _sale("invoice", {"name": "Ali Traders", "email": "ali@x.pk"}, 1, 900, date="2026-10-01")
    assert "ali@x.pk" in sales_tools.sales_book("overdue").text
    assert "sale(s)" in sales_tools.sales_book("summary", "year").text
    r = sales_tools.record_payment("Ali Traders")
    assert r.ok and "paid" in r.text
    assert sales_tools.deal("add", customer="Mega Mart", value=1000, stage="contacted").ok
    assert "contacted 1" in sales_tools.deal("pipeline").text
    assert not sales_tools.deal("update", customer="Nobody", stage="won").ok


def test_toolset_keywords_pick_the_sales_book():
    from app import toolsets

    assert "sales" in toolsets.keyword_groups("who owes me money", {"sales"})
    assert "sales" in toolsets.keyword_groups("move the mega mart deal to negotiating", {"sales"})


def test_found_leads_go_into_the_pipeline_once():
    from app.sales import batches, crm

    b = batches.create("bakeries", ["Business name", "Email", "Phone"], [
        {"Business name": "Sara Bakery", "Email": "sara@bake.pk", "Phone": "042"},
        {"Business name": "Bun House", "Email": "", "Phone": "042"}])
    res = crm.to_pipeline(b["id"])
    assert res["added"] == 2 and book.deal_get("Sara Bakery")["email"] == "sara@bake.pk"
    assert book.deal_get("Bun House")["next_step"] == "first contact"
    assert crm.to_pipeline(b["id"])["skipped"] == 2
