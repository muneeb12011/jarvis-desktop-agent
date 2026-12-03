"""Small-business work: bank reconciliation, payroll from attendance, WhatsApp reply checks (no browser)."""

from __future__ import annotations

import pytest

from app import office
from app.office import business
from app.sales import book
from app.smallbiz import bank, payroll, whatsapp


@pytest.fixture(autouse=True)
def _clean(tmp_path, monkeypatch):
    from app import config

    monkeypatch.setattr(config, "DATA_DIR", tmp_path)
    out = tmp_path / "out"
    out.mkdir()

    def _out(raw, ext):
        p = out / (raw or "file")
        return p if p.suffix == ext else p.with_name(p.name + ext)

    monkeypatch.setattr(office, "out_path", _out)
    business.update({"payment_terms": "Net 15", "currency_symbol": "Rs"})


def _invoice(number, customer, total, date="2026-11-01"):
    return book.record_doc({"kind": "Invoice", "number": number, "customer": customer, "total": total, "files": []},
                           customer, date=date)


HBL_CSV = """HABIB BANK LIMITED
Account Statement,,,,,
Account: PK36HABB0000001234567890,,,,,
,,,,,
Transaction Date,Value Date,Description,Cheque No,Debit,Credit,Balance
01/11/2026,01/11/2026,Opening Balance,,,,"100,000.00"
02/11/2026,02/11/2026,IBFT FROM ALI TRADERS INV-0001,,,"50,000.00","150,000.00"
03/11/2026,03/11/2026,K-ELECTRIC BILL PAYMENT,,"12,500.00",,"137,500.00"
04/11/2026,04/11/2026,RAAST TRANSFER FROM SARA BAKERY,,,"8,000.00","145,500.00"
05/11/2026,05/11/2026,IBFT TO USMAN FABRICS,,"30,000.00",,"115,500.00"
06/11/2026,06/11/2026,FED ON SMS ALERTS,,150.00,,"115,350.00"
07/11/2026,07/11/2026,CASH DEPOSIT,,,"7,250.00","122,600.00"
08/11/2026,08/11/2026,PSO FUEL CARD,,"5,000.00",,"118,000.00"
"""


def test_bank_statement_matches_invoices_sorts_spending_and_checks_balance(tmp_path):
    _invoice("INV-0001", "Ali Traders", "50000")
    _invoice("INV-0002", "Sara Bakery", "20000")
    _invoice("INV-0003", "Kamran Store", "7250")
    src = tmp_path / "hbl.csv"
    src.write_text(HBL_CSV, encoding="utf-8")
    run = bank.reconcile(str(src))
    tx = {t["n"]: t for t in run["txns"]}
    assert tx[2]["match"]["invoice"] == "INV-0001" and tx[2]["match"]["sure"]
    assert tx[4]["match"]["customer"] == "Sara Bakery" and not tx[4]["match"]["sure"]  # part payment: check first
    assert tx[7]["match"]["invoice"] == "INV-0003" and not tx[7]["match"]["sure"]       # amount only
    assert tx[3]["category"] == "Electricity" and tx[6]["category"] == "Bank charges" and tx[8]["category"] == "Fuel"
    assert tx[5]["category"] == "Not sorted"
    assert run["money_in"] == "65250.00" and run["money_out"] == "47650.00"
    # 115,350 after the FED row, +7,250 = 122,600; then -5,000 should be 117,600, not 118,000
    assert any("Row 8" in p and "400.00" in p for p in run["problems"])
    assert (tmp_path / "out").glob("*.xlsx")
    text = bank.report(run)
    assert "INV-0001" in text and "Nothing was recorded" in text
    res = bank.apply(run["id"], "sure")
    assert [d["row"] for d in res["done"]] == [2]
    assert book.docs(kind="Invoice", customer="Ali")[0]["status"] == "paid"
    assert book.docs(kind="Invoice", customer="Sara")[0]["status"] == "open"
    assert bank.apply(run["id"], "sure")["done"] == []  # never twice
    res = bank.apply("last", "4")
    assert book.docs(kind="Invoice", customer="Sara")[0]["status"] == "part"


def test_expense_rule_learned_from_a_correction():
    assert bank.categorise("IBFT TO USMAN FABRICS PK12")[0] == "Not sorted"
    bank.learn(bank.key_phrase("IBFT TO USMAN FABRICS PK12"), "Stock purchases")
    assert bank.key_phrase("IBFT TO USMAN FABRICS PK12") == "usman fabrics"
    assert bank.categorise("ibft to usman fabrics 0099") == ("Stock purchases", "your rule 'usman fabrics'")


def test_bank_single_amount_column_with_dr_cr_and_pasted_text():
    txt = "Date\tNarration\tAmount\tDr/Cr\tBalance\n01-Nov-2026\tSALARY NOV\t45,000.00\tDR\t55,000.00\n" \
          "02-Nov-2026\tONLINE TRANSFER RECEIVED\t10,000.00\tCR\t65,000.00"
    txns, _ = bank.read(txt)
    assert txns[0]["debit"] == "45000.00" and txns[1]["credit"] == "10000.00"
    assert bank.categorise(txns[0]["desc"])[0] == "Salaries"


def test_bank_text_pdf_lines():
    text = ("Opening Balance 20,000.00\n03/11/2026 ATM CASH WITHDRAWAL 5,000.00 15,000.00\n"
            "04/11/2026 IBFT INWARD AHMED 2,500.00 17,500.00\n")
    txns = bank._from_text(text)
    assert txns[0]["debit"] == "5000.00" and txns[1]["credit"] == "2500.00"


PUNCHES = """AC-No.,Name,Date/Time
1,Ali Raza,01/11/2026 10:00
1,Ali Raza,01/11/2026 14:00
1,Ali Raza,02/11/2026 08:55
1,Ali Raza,02/11/2026 18:40
1,Ali Raza,03/11/2026 09:20
1,Ali Raza,03/11/2026 18:00
1,Ali Raza,04/11/2026 09:31
1,Ali Raza,04/11/2026 18:05
1,Ali Raza,05/11/2026 09:40
1,Ali Raza,05/11/2026 18:00
1,Ali Raza,30/11/2026 09:00
1,Ali Raza,30/11/2026 18:00
2,Sana Khan,02/11/2026 09:00
2,Sana Khan,02/11/2026 12:30
3,Bilal,02/11/2026 09:00
"""


def test_payroll_from_biometric_punches(tmp_path):
    payroll.upsert({"name": "Ali Raza", "code": "1", "salary": "60000", "iban": "PK00MEZN0001", "bank": "Meezan",
                    "advance": "10000", "installment": "4000"})
    payroll.upsert({"name": "Sana Khan", "code": "2", "salary": "45,000"})
    payroll.set_rules({"weekly_off": ["Sun"], "lates_per_day": 3})
    src = tmp_path / "att.csv"
    src.write_text(PUNCHES, encoding="utf-8")
    res = payroll.run(str(src), "2026-11")
    ali = next(r for r in res["rows"] if r[1] == "Ali Raza")
    # November 2026: 30 days, 5 Sundays -> 25 working days; Ali present 5 (lates on 3rd, 4th, 5th = 1 day cut);
    # Sunday the 1st worked 4 h = overtime on an off day
    assert ali[2] == 25 and ali[3] == 5 and ali[4] == 20 and ali[6] == 3 and ali[7] == 1
    assert ali[9] == 4.5                       # 18:40 -> 30 min, plus 4 h on Sunday
    assert ali[14] == 4000.0                   # advance installment
    per_day = 60000 / 30
    assert ali[13] == pytest.approx(per_day * 21)
    assert ali[17] == pytest.approx(60000 + ali[12] - per_day * 21 - 4000, abs=0.01)
    sana = next(r for r in res["rows"] if r[1] == "Sana Khan")
    assert sana[8] == 1                        # 3.5 hours = half day
    assert any("Bilal" in p and "not in the staff list" in p for p in res["problems"])
    assert any("Sana Khan has no IBAN" in p for p in res["problems"])
    assert {"workbook", "bank_csv", "payslips"} <= set(res["files"])
    assert not any("only covers" in p for p in res["problems"])
    assert "PK00MEZN0001" in open(res["files"]["bank_csv"], encoding="utf-8-sig").read()
    assert payroll.close(res["id"])["changed"] == {"Ali Raza": "6000.00"}
    assert payroll.close(res["id"])["already"]


def test_payroll_from_monthly_grid_and_tax(tmp_path):
    payroll.upsert({"name": "Usman", "salary": "150000"})
    payroll.set_rules({"tax": "slabs", "weekly_off": [], "divisor": "month"})
    head = "Name," + ",".join(str(d) for d in range(1, 31))
    marks = ["P"] * 30
    marks[4], marks[9], marks[14] = "A", "L", "HD"
    src = tmp_path / "grid.csv"
    src.write_text(head + "\nUsman," + ",".join(marks) + "\n", encoding="utf-8")
    res = payroll.run(str(src), "November 2026", slips=False)
    r = res["rows"][0]
    assert (r[3], r[4], r[5], r[8]) == (27.5, 1, 1, 1)
    # 1.8M a year: 6,000 + 11% of 600,000 = 72,000 -> 6,000 a month
    assert r[15] == 6000.0
    assert payroll.annual_tax(payroll._d(5000000), payroll.rules()) == payroll._d(616000 + 0.35 * 900000)


def test_whatsapp_reply_checks():
    assert whatsapp.generic("Thank you for your message", ["rate of 50kg cement?"], "Ali")
    assert whatsapp.generic("Thanks!", ["kab tak delivery?"], "Ali")
    long_canned = "We appreciate you reaching out to us and our team will be in touch with you very soon about everything."
    assert whatsapp.generic(long_canned, ["what is the price of the blue carpet 6x9?"], "Ali")
    good = "Ali bhai, the 6x9 blue carpet is Rs 18,500 and we can deliver it to Gulberg on Thursday."
    assert whatsapp.generic(good, ["what is the price of the blue carpet 6x9?"], "Ali") == ""
    whatsapp._remember("Ali", good)
    assert "already sent" in whatsapp.duplicate("Ali", good)
    assert "already went to Ali" in whatsapp.duplicate("Sara", good)
    assert whatsapp.duplicate("Sara", "Ok") == ""


def test_whatsapp_customer_context_from_sales_book():
    _invoice("INV-0009", "Ali Traders", "12000", date="2026-11-20")
    ctx = whatsapp.customer_context("Ali Traders")
    assert "INV-0009" in ctx and "owes" in ctx
    assert whatsapp.customer_context("+92 300 1234567") == ""


def test_payroll_partial_export_does_not_mark_missing_days_absent(tmp_path):
    payroll.upsert({"name": "Ali Raza", "code": "1", "salary": "30000", "iban": "PK1"})
    src = tmp_path / "att.csv"
    src.write_text("AC-No.,Name,Date/Time\n1,Ali Raza,02/11/2026 09:00\n1,Ali Raza,02/11/2026 18:00\n"
                   "1,Ali Raza,04/11/2026 09:00\n1,Ali Raza,04/11/2026 18:00\n", encoding="utf-8")
    res = payroll.run(str(src))
    r = res["rows"][0]
    assert (r[2], r[3], r[4]) == (3, 2, 1)
    assert any("only covers 2026-11-02 to 2026-11-04" in p for p in res["problems"])


# ------------------------------------------------------------------ autopilot, continuation, work packs

def test_autopilot_handles_a_new_statement_and_alerts_only_on_problems(tmp_path, monkeypatch):
    import os
    import time as _t

    from app.smallbiz import autopilot

    sent = []
    monkeypatch.setattr(autopilot, "alert", lambda kind, title, content, urgent=False: sent.append((kind, title, content, urgent)))
    dl = tmp_path / "dl"
    dl.mkdir()
    autopilot.configure({"folders": [str(dl)]})
    assert autopilot.tick() == []                     # first look only remembers what's there
    _invoice("INV-0001", "Ali Traders", "50000")
    f = dl / "HBL Statement Nov.csv"
    f.write_text(HBL_CSV, encoding="utf-8")
    old = _t.time() - 30
    os.utime(f, (old, old))
    (dl / "notes.txt").write_text("hello", encoding="utf-8")
    os.utime(dl / "notes.txt", (old, old))
    got = autopilot.tick()
    assert len(got) == 1 and "reconciled" in got[0] and "1 payment(s) recorded" in got[0]
    assert book.docs(kind="Invoice", customer="Ali")[0]["status"] == "paid"   # sure match, auto-applied
    assert sent and sent[0][0] == "bank.check" and sent[0][3]                  # balance gap -> urgent
    assert autopilot.tick() == []                     # never twice


def test_autopilot_attendance_becomes_draft_payroll(tmp_path, monkeypatch):
    import os
    import time as _t

    from app.smallbiz import autopilot

    sent = []
    monkeypatch.setattr(autopilot, "alert", lambda kind, title, content, urgent=False: sent.append(kind))
    dl = tmp_path / "dl"
    dl.mkdir()
    autopilot.configure({"folders": [str(dl)]})
    autopilot.tick()
    payroll.upsert({"name": "Ali Raza", "code": "1", "salary": "60000", "iban": "PK1"})
    f = dl / "attendance_log.csv"
    f.write_text(PUNCHES, encoding="utf-8")
    old = _t.time() - 30
    os.utime(f, (old, old))
    got = autopilot.tick()
    assert got and "Draft payroll November 2026" in got[0]
    assert sent == ["payroll.check"]


def test_autopilot_whatsapp_drafts_flag_urgent_and_skip_canned(monkeypatch):
    from app.smallbiz import autopilot

    sent = []
    monkeypatch.setattr(autopilot, "alert", lambda kind, title, content, urgent=False: sent.append((kind, urgent)))
    chats = [
        {"name": "Ali Traders", "context": "owes INV-0009 Rs 12,000.00", "messages": [
            {"me": False, "meta": "[10:01] Ali:", "text": "order abhi tak nahi mila, 3 din ho gaye"}]},
        {"name": "Sara", "context": "", "messages": [{"me": False, "meta": "[10:05] Sara:", "text": "6x9 carpet ka rate?"}]},
    ]
    monkeypatch.setattr(whatsapp, "inbox", lambda limit=10, per_chat=10: chats)
    replies = {"Ali Traders": "Ali bhai maazrat, aapka order kal subah tak pohanch jaye ga, main abhi courier se confirm karta hoon.",
               "Sara": "Thank you for your message"}
    monkeypatch.setattr(autopilot, "draft_reply", lambda chat, msgs, ctx: replies[chat])
    autopilot.whatsapp_round(autopilot.settings())
    d = {x["chat"]: x for x in autopilot.drafts().values()}
    assert d["Ali Traders"]["urgent"] and d["Ali Traders"]["text"]
    assert d["Sara"]["text"] == "" and "canned" in d["Sara"]["problem"]
    assert ("whatsapp.urgent", True) in sent
    autopilot.whatsapp_round(autopilot.settings())
    assert len(autopilot.drafts()) == 2                # same messages: not drafted again


def test_task_survives_a_shutdown_and_resumes_with_what_was_done():
    from app import continuity, skills

    assert continuity.install() and continuity.install()

    class T:
        def __init__(self, name, mutates=False):
            self.name, self.mutates = name, mutates

    skills.trace_begin(7, "enter today's 40 orders into Tally")
    for n in range(3):
        skills.trace_step(7, T("enter_batch", True), {"batch": "b3f2", "row": n + 1})
        skills.trace_done(7, None, True)
    continuity.note("entered rows 1-12 of batch b3f2; next: row 13")
    # Zuvo closes here: trace_end never runs. Next start, a new process:
    hit = continuity.mark_interrupted(pid=-1)
    assert hit and hit[0]["status"] == "interrupted"
    t = continuity.get("last")
    brief = continuity.resume_brief(t)
    assert "Tally" in brief and "do NOT repeat" in brief and "b3f2" in brief and "row 13" in brief
    # a quick question is not kept
    skills.trace_begin(8, "what time is it")
    skills.trace_end(8, "completed")
    assert all("time is it" not in x["goal"] for x in continuity.unfinished())


def test_workpack_round_trip_without_personal_data(tmp_path, monkeypatch):
    from app import skills, workpack
    from app.sales import playbooks

    if hasattr(skills, "DB_PATH"):
        monkeypatch.setattr(skills, "DB_PATH", tmp_path / "skills.db")  # never the user's real skills
    skills.save("weekly report", [{"kind": "open", "app": "excel"}, {"kind": "secret"}], "makes the report")
    playbooks.save("daily orders", {"source": "outlook:orders", "email_to": "boss@x.pk", "report": True})
    res = workpack.export(tmp_path / "pack", ["skills", "playbooks"], title="Shop workflows")
    assert res["path"].endswith(".zuvopack") and res["count"] == {"skills": 1, "playbooks": 1}
    man, parts = workpack.read(res["path"])
    assert parts["playbooks"][0]["spec"]["email_to"] == ""
    assert "weekly report" in workpack.describe(man, parts)
    skills.delete("weekly report")
    playbooks.delete("daily orders")
    out = workpack.install(res["path"])
    assert "skill 'weekly report'" in out["added"] and "playbook 'daily orders'" in out["added"]
    assert not (playbooks.public()[0]["preapproved"])
    assert workpack.install(res["path"])["skipped"]
    import zipfile

    bad = tmp_path / "bad.zuvopack"
    with zipfile.ZipFile(res["path"]) as z, zipfile.ZipFile(bad, "w") as w:
        for n in z.namelist():
            w.writestr(n, z.read(n) if n != "skills.json" else b"[]")
    with pytest.raises(ValueError, match="checksum"):
        workpack.read(bad)
