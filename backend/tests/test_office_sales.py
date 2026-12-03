"""Office and sales automation (OFFICE-SALES.md): native Excel/Word/PDF, sales documents, intake into batches,
entry templates replayed with read-back, reports, playbooks and the background contact finder."""

from __future__ import annotations

import asyncio
import json

import pytest

from app import config


@pytest.fixture(autouse=True)
def _data(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DATA_DIR", tmp_path)
    from app import save_places

    monkeypatch.setattr(save_places, "get", lambda kind: tmp_path / "files")
    (tmp_path / "files").mkdir()
    return tmp_path


ORDERS = [
    {"Date": "01/11/2026", "Customer": "Ali Traders", "Product": "Cartons", "Qty": "20", "Price": "150", "Amount": "3000"},
    {"Date": "02/11/2026", "Customer": "Sara Mart", "Product": "Tape", "Qty": "5", "Price": "80", "Amount": "400"},
    {"Date": "03/11/2026", "Customer": "Ali Traders", "Product": "Tape", "Qty": "10", "Price": "80", "Amount": "800"},
]


def test_excel_build_types_totals_summary_and_chart(tmp_path):
    from openpyxl import load_workbook

    from app.office import excel

    p = tmp_path / "orders.xlsx"
    res = excel.build(p, [{"name": "Orders", "columns": list(ORDERS[0]), "rows": ORDERS, "totals": ["Amount"],
                           "summary": {"by": "Customer", "sum": ["Amount"]}, "chart": {"type": "bar", "title": "By customer"},
                           "highlight": [{"column": "Amount", "over": 1000}]}])
    s = res["sheets"][0]
    assert s["totals"] == {"Amount": 4200.0}
    assert s["summary"][0] == {"Customer": "Ali Traders", "Amount": 3800.0, "count": 2}
    wb = load_workbook(p)
    ws = wb["Orders"]
    assert ws["F2"].value == 3000 and isinstance(ws["A2"].value, type(ws["A2"].value))
    assert ws["A2"].value.year == 2026  # a real date, not text
    assert ws["F5"].value.startswith("=SUBTOTAL(109,")
    summ = wb["By Customer"]
    assert summ["B2"].value.startswith("=SUMIFS(") and summ._charts


def test_word_build_and_template_with_split_runs(tmp_path):
    from docx import Document

    from app.office import business, word

    business.update({"company": "Zuvo Traders", "phone": "0300-1234567"})
    p = tmp_path / "letter.docx"
    word.build(p, "Monthly summary", [{"type": "paragraph", "text": "Hello **there**"},
                                      {"type": "table", "columns": ["A", "Amount"], "rows": [["x", "10"], ["y", "5.5"]], "totals": ["Amount"]},
                                      {"type": "bullets", "items": ["one", "two"]}])
    d = Document(str(p))
    assert "Zuvo Traders" in d.sections[0].header.paragraphs[0].text
    assert d.tables[0].rows[-1].cells[1].text == "15.50"
    # a template whose placeholder Word split over two runs
    t = Document()
    par = t.add_paragraph()
    par.add_run("Dear {{Cust")
    par.add_run("omer}}, total {{Amount}} {{Missing}}")
    tp = tmp_path / "tpl.docx"
    t.save(tp)
    assert word.placeholders(tp) == ["Customer", "Amount", "Missing"]
    res = word.fill_template(tp, tmp_path / "out.docx", {"customer": "Ali", "Amount": "3,000"})
    assert res["replaced"] == 2 and res["missing"] == ["Missing"]
    assert Document(str(tmp_path / "out.docx")).paragraphs[0].text.startswith("Dear Ali, total 3,000")


def test_pdf_build_merge_split_and_form(tmp_path):
    from app.office import pdf

    a = pdf.build(tmp_path / "a.pdf", "Report", [{"type": "table", "columns": ["X", "Y"], "rows": [["1", "2"]] * 80}])
    assert a["pages"] >= 2
    b = pdf.build(tmp_path / "b.pdf", "B", [{"type": "paragraph", "text": "hi"}])
    m = pdf.merge([tmp_path / "a.pdf", tmp_path / "b.pdf"], tmp_path / "m.pdf")
    assert m["pages"] == a["pages"] + b["pages"]
    parts = pdf.split(tmp_path / "m.pdf", tmp_path / "parts", "1-2, 3-end")
    assert len(parts["files"]) == 2
    assert "Report" in pdf.text(tmp_path / "a.pdf")


def test_convert_docx_to_pdf_without_office(tmp_path):
    from app.office import pdf, word

    word.build(tmp_path / "d.docx", "Title here", [{"type": "heading", "text": "Section"}, {"type": "paragraph", "text": "Body"}])
    res = pdf.convert(tmp_path / "d.docx", tmp_path / "d.pdf")
    assert res["pages"] == 1 and "Zuvo" in res["how"]


def test_invoice_totals_numbering_and_files(tmp_path):
    from app.office import business, sales_docs

    business.update({"company": "Zuvo Traders", "tax_rate": "17", "currency_symbol": "Rs"})
    r = sales_docs.make("invoice", {"name": "Ali Traders"}, [
        {"description": "Cartons", "qty": 20, "unit_price": 150},
        {"description": "Tape", "qty": 3, "unit_price": "80.50", "discount": 10, "tax": 0},
    ], formats=["pdf", "docx"], shipping=200)
    assert r["number"] == "INV-0001"
    assert r["subtotal"] == pytest.approx(3000 + 217.35)
    assert r["tax"] == pytest.approx(510.0)
    assert r["total"] == pytest.approx(3000 + 217.35 + 510 + 200)
    assert len(r["files"]) == 2 and all(f.endswith((".pdf", ".docx")) for f in r["files"])
    assert sales_docs.make("quotation", "Sara", [{"item": "x", "price": 1}])["number"] == "QT-0001"
    assert business.next_number("invoice") == "INV-0002"


def test_intake_table_text_shapes_to_wanted_fields():
    from app.sales import batches, intake

    text = "Customer name\tProduct\tQty\tE-mail\nAli\tTape\t5\tali@x.com\nSara\tBox\t2\tsara@y.com"
    res = intake.run(text, ["Customer", "Product", "Quantity", "Email"], "t")
    b = batches.get(res["batch"]["id"])
    assert b["columns"][:4] == ["Customer", "Product", "Quantity", "Email"]
    assert b["rows"][0]["Customer"] == "Ali" and b["rows"][1]["Email"] == "sara@y.com"
    assert batches.get("last")["id"] == b["id"]


def test_intake_free_text_uses_the_fast_model_and_drops_invented_values(monkeypatch):
    from app import router
    from app.providers import AssistantTurn
    from app.sales import intake

    calls = []

    def fake_complete(brain, choice, system, messages, specs):
        calls.append(choice)
        return AssistantTurn(json.dumps([{"Customer": "Ali Traders", "Product": "cartons", "Qty": "20", "Phone": "0300-9999999"}]))

    monkeypatch.setattr(router, "complete", fake_complete)
    intake.set_brain(lambda: type("B", (), {"providers": []})())
    text = "Hi, please send 20 cartons to Ali Traders in Lahore asap. Thanks"
    recs = intake.extract_with_model(text, ["Customer", "Product", "Qty", "Phone"])
    assert recs == [{"Customer": "Ali Traders", "Product": "cartons", "Qty": "20", "Phone": ""}]  # phone wasn't in the text
    intake.set_brain(None)


def test_intake_pdf_and_folder(tmp_path):
    from app.office import pdf
    from app.sales import intake

    pdf.build(tmp_path / "po.pdf", "PO", [{"type": "table", "columns": ["Customer", "Product", "Qty"],
                                           "rows": [["Ali", "Tape", "5"], ["Sara", "Box", "2"]]}], letterhead=False)
    folder = tmp_path / "in"
    folder.mkdir()
    (folder / "a.csv").write_text("Customer,Product,Qty\nZed,Glue,1\n", encoding="utf-8")
    recs, notes = intake.collect(str(folder))
    assert recs[0]["Customer"] == "Zed" and recs[0]["Source file"] == "a.csv"
    pytest.importorskip("pdfplumber")
    recs, notes = intake.collect(str(tmp_path / "po.pdf"))
    assert [r.get("Customer") for r in recs] == ["Ali", "Sara"]


def test_report_builds_excel_and_pdf_with_code_computed_headline(tmp_path):
    from app.sales import batches, report

    b = batches.create("orders", list(ORDERS[0]), ORDERS)
    res = report.build(b["id"], "Customer", ["Amount"], "Orders", "orders report", "orders summary")
    assert len(res["files"]) == 2
    assert "3 rows" in res["headline"] and "4,200.00" in res["headline"] and "Ali Traders" in res["headline"]
    assert res["groups"][0]["Amount"] == 3800.0


class FakeDriver:
    """A pretend sales program: fields keyed by AutomationId; Save stores the record."""

    def __init__(self, broken_field=None, error_on_save=False):
        self.fields = {"txtCustomer": "", "txtProduct": "", "txtQty": ""}
        self.focus = None
        self.saved = []
        self.broken = broken_field
        self.error = error_on_save
        self.title = "SalesPro - New order"

    def step(self, st, app):
        k = st["kind"]
        if k == "click":
            if st.get("aid") in self.fields:
                self.focus = st["aid"]
            elif st.get("name") == "Save":
                self.saved.append(dict(self.fields))
                if self.error:
                    self.title = "Error"
                for f in self.fields:
                    self.fields[f] = ""
            return ""
        if k == "type" and self.focus:
            self.fields[self.focus] = "WRONG" if self.focus == self.broken else st["text"]
        return ""

    def controls(self):
        out = []
        for i, (aid, v) in enumerate(self.fields.items()):
            out.append({"type": "Edit", "name": "", "value": v, "aid": aid, "rect": (10, 10 + 30 * i, 200, 30 + 30 * i)})
        return out

    def window_text(self):
        return "Customer name is required" if self.error else "Order saved"

    def foreground_title(self):
        return self.title

    def set_value(self, c, v):
        return False

    def sleep(self, s):
        pass


def _scan():
    fields = [
        {"type": "Edit", "name": "", "value": "", "aid": "txtCustomer", "rect": (100, 10, 300, 30), "label": "Customer"},
        {"type": "Edit", "name": "", "value": "", "aid": "txtProduct", "rect": (100, 40, 300, 60), "label": "Product"},
        {"type": "Edit", "name": "", "value": "", "aid": "txtQty", "rect": (100, 70, 300, 90), "label": "Quantity"},
    ]
    return {"app": "salespro", "exe": "salespro.exe", "title": "SalesPro - New order", "rect": (0, 0, 800, 600),
            "fields": fields, "buttons": [{"type": "Button", "name": "Save", "aid": "btnSave", "rect": (10, 500, 80, 530), "value": ""}]}


def test_scan_suggests_columns_and_labels_from_nearby_text():
    from app.sales import appdrive

    items = [
        {"type": "Text", "name": "Customer", "value": "", "aid": "", "rect": (10, 10, 90, 30)},
        {"type": "Edit", "name": "", "value": "", "aid": "e1", "rect": (100, 10, 300, 30)},
        {"type": "Edit", "name": "Product", "value": "", "aid": "e2", "rect": (100, 40, 300, 60)},
        {"type": "Button", "name": "Save", "value": "", "aid": "b", "rect": (10, 500, 80, 530)},
    ]
    win = type("W", (), {"hwnd": 1, "rect": (0, 0, 800, 600), "exe": "C:/x/salespro.exe", "app": "salespro", "title": "SalesPro"})()
    scan = appdrive.scan_form(controls_fn=lambda h: items, window_fn=lambda: win)
    assert [f["label"] for f in scan["fields"]] == ["Customer", "Product"]
    text = appdrive.scan_text(scan, ["Customer", "Product", "Qty"])
    assert "-> column 'Customer'" in text and "Buttons: Save" in text


def test_entry_template_enters_rows_with_read_back_and_never_twice():
    from app.sales import appdrive, batches

    appdrive.save_form("SalesPro order", {"1": "Customer", "2": "Product", "3": "Qty"}, save_button="Save", scan=_scan())
    b = batches.create("orders", list(ORDERS[0]), ORDERS)
    d = FakeDriver()
    res = appdrive.enter("salespro order", b["id"], driver=d)
    assert res["ok"] and res["verified"] == 3
    assert d.saved[0] == {"txtCustomer": "Ali Traders", "txtProduct": "Cartons", "txtQty": "20"}
    assert batches.get(b["id"])["status"] == ["verified"] * 3
    again = appdrive.enter("salespro order", b["id"], driver=d)
    assert again["entered"] == 0 and len(d.saved) == 3  # nothing entered twice


def test_entry_stops_before_save_on_a_mismatch_and_resumes():
    from app.sales import appdrive, batches

    appdrive.save_form("SalesPro order", {"1": "Customer", "2": "Product", "3": "Qty"}, save_button="Save", scan=_scan())
    b = batches.create("orders", list(ORDERS[0]), ORDERS)
    d = FakeDriver(broken_field="txtProduct")
    res = appdrive.enter("SalesPro order", b["id"], driver=d)
    assert not res["ok"] and res["failed_row"] == 1 and d.saved == []
    assert "Product shows 'WRONG'" in res["text"] and "start_row=1" in res["text"]
    assert batches.get(b["id"])["status"][0] == "failed"


def test_entry_notices_an_error_message_after_save():
    from app.sales import appdrive, batches

    appdrive.save_form("SalesPro order", {"1": "Customer", "2": "Product", "3": "Qty"}, save_button="Save", scan=_scan())
    b = batches.create("orders", list(ORDERS[0]), ORDERS)
    res = appdrive.enter("SalesPro order", b["id"], driver=FakeDriver(error_on_save=True))
    assert not res["ok"] and "message" in res["text"]


def test_learning_from_a_demonstration_maps_typed_values_to_columns():
    from app.sales import appdrive

    steps = [
        {"kind": "open", "app": "salespro", "exe": "", "title": "SalesPro"},
        {"kind": "click", "app": "salespro", "name": "", "aid": "txtCustomer", "ctype": "Edit", "rel": [0.2, 0.1]},
        {"kind": "type", "text": "Ali Traders"},
        {"kind": "click", "app": "salespro", "name": "", "aid": "txtQty", "ctype": "Edit", "rel": [0.2, 0.3]},
        {"kind": "type", "text": "20"},
        {"kind": "click", "app": "salespro", "name": "Save", "aid": "btnSave", "ctype": "Button", "rel": [0.1, 0.9]},
    ]
    p = appdrive.from_demo("SalesPro", steps, ORDERS[0], list(ORDERS[0]))
    assert p["columns"] == ["Customer", "Qty"]
    assert p["steps"][2]["text"] == "{customer}" and p["steps"][4]["text"] == "{qty}"
    assert p["submit"][0]["name"] == "Save"
    assert [c["aid"] for c in p["checks"]] == ["txtCustomer", "txtQty"]


def test_enter_batch_tool_asks_once_with_a_hard_card():
    from app import autonomy
    from app.sales import batches
    from app.tools import sales_tools

    b = batches.create("orders", list(ORDERS[0]), ORDERS)
    reason = sales_tools._confirm_enter({"app": "SalesPro", "batch": b["id"]})
    assert isinstance(reason, autonomy.HardConfirm) and "Enter 3 record(s)" in str(reason) and "Ali Traders" in str(reason)


def test_playbook_runs_whole_job_and_routes_without_a_model(tmp_path):
    from app.sales import playbooks

    src = tmp_path / "orders.csv"
    src.write_text("Customer,Product,Qty,Price,Amount\nAli,Tape,2,80,160\nSara,Box,1,50,50\nAli,Glue,1,30,30\n", encoding="utf-8")
    spec = {"source": str(src), "report": {"by": "Customer", "sum": ["Amount"], "excel": "Orders {date}", "pdf": "Summary {date}"},
            "documents": {"kind": "invoice"}}
    res = playbooks.run(spec)
    assert res["ok"] and len(res["files"]) == 2 + 2  # excel + pdf + two invoices
    assert "Made 2 invoice(s)" in res["text"]
    playbooks.save("daily orders", spec)
    plan = playbooks.route("run daily orders")
    assert plan["builtin"] and plan["steps"] == [{"tool": "run_playbook", "args": {"name": "daily orders"}}]
    assert playbooks.route("run something unknown") is None
    assert playbooks.route("open notepad") is None


def test_contact_extraction_keeps_only_what_the_page_publishes():
    from app.sales import contacts

    page = """<html><a href="mailto:sales@alitraders.pk">Email us</a> or write to info [at] alitraders [dot] pk.
    Call <a href="tel:+92 300 1234567">us</a>. <img src="logo@2x.png"> <a href="https://wa.me/923001234567">WhatsApp</a>
    <a href="https://www.facebook.com/alitraders">fb</a> <a href="/contact-us">Contact</a> <a href="https://other.com/contact">x</a>
    <a href="https://www.facebook.com/sharer/sharer.php?u=x">share</a></html>"""
    got = contacts.extract(page, "https://alitraders.pk/")
    assert got["emails"] == ["sales@alitraders.pk", "info@alitraders.pk"]
    assert got["phones"][0] == "+92 300 1234567"
    assert got["social"]["WhatsApp"].startswith("https://wa.me/") and got["social"]["Facebook"].endswith("/alitraders")
    assert got["links"] == ["https://alitraders.pk/contact-us"]


def test_contact_scan_skips_blocked_sites_and_respects_robots(monkeypatch):
    from app.sales import contacts

    class Resp:
        def __init__(self, status, text="", ctype="text/html"):
            self.status_code, self.text, self.headers = status, text, {"content-type": ctype}

    pages = {
        "https://ok.pk/robots.txt": Resp(200, "User-agent: *\nDisallow: /private", "text/plain"),
        "https://ok.pk": Resp(200, '<a href="/contact">Contact</a>'),
        "https://ok.pk/contact": Resp(200, "Mail: hello@ok.pk"),
        "https://blocked.pk/robots.txt": Resp(404),
        "https://blocked.pk": Resp(200, "<title>Attention Required! | Cloudflare</title> please complete the captcha"),
    }

    class S:
        headers: dict = {}

        def get(self, url, **k):
            return pages.get(url.rstrip("/") if url.endswith("/") and url.count("/") == 3 else url, Resp(404))

    ok = contacts.scan_site("ok.pk", pause=0, session=S())
    assert ok["emails"] == ["hello@ok.pk"] and ok["status"] == "found" and ok["found_on"] == "https://ok.pk/contact"
    bad = contacts.scan_site("https://blocked.pk", pause=0, session=S())
    assert bad["status"].startswith("blocked") and bad["emails"] == []


def test_contact_job_makes_a_batch_and_summary():
    from app.sales import contacts

    fake = lambda site: {"emails": ["a@b.pk"] if "good" in site else [], "phones": [], "social": {},  # noqa: E731
                         "status": "found" if "good" in site else "blocked (403)", "found_on": site}
    b = contacts.run([{"Business": "Good", "Website": "good.pk"}, {"Business": "Bad", "Website": "bad.pk"},
                      {"Business": "NoSite", "Phone": "042-1"}], scan=fake)
    assert [r["Email"] for r in b["rows"]] == ["a@b.pk", "", ""]
    text = contacts.summary(b)
    assert "1 with an email" in text and "Skipped 1" in text and "Bad" in text and "1 with no website" in text


def test_places_search_needs_a_key(monkeypatch):
    from app.sales import contacts

    monkeypatch.delenv(contacts.PLACES_KEY, raising=False)
    with pytest.raises(ValueError, match="Places API key"):
        contacts.places_search("shops in Lahore")


def test_office_and_sales_groups_switch_on_from_words():
    from app import toolsets, tools

    known = set(toolsets.available_groups(tools.load_all()))
    g = toolsets.keyword_groups("make an invoice PDF for Ali", known)
    assert "office" in g
    g = toolsets.keyword_groups("enter today's orders from outlook into our ERP", known)
    assert "sales" in g


def test_remote_hook_runs_requests_through_the_normal_agent():
    from app import remote_hook

    got = []

    class A:
        async def submit(self, text):
            got.append(text)

    remote_hook.register(lambda: A())
    assert asyncio.run(remote_hook.submit("make the invoice", "relay", "phone-1")) == {"ok": True}
    assert not asyncio.run(remote_hook.submit("x", "relay", ""))["ok"]  # unpaired: refused
    assert not asyncio.run(remote_hook.submit("x", "somewhere", "phone-1"))["ok"]
    assert got == ["make the invoice"]
