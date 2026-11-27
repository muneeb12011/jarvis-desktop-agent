"""Data entry: reading tables from anywhere, checking records, matching columns, writing CSV/XLSX with read-back."""

from __future__ import annotations

import json

from app import dataentry
from app.tools import dataentry_tools as de


def test_parse_pasted_excel_cells():
    t = dataentry.parse_text("Name\tEmail\tPhone\nali khan\tALI@X.COM \t0300-1234567\nSara\tsara@y\t12\n")
    assert t.headers == ["Name", "Email", "Phone"]
    assert t.rows[0] == ["ali khan", "ALI@X.COM", "0300-1234567"]


def test_parse_key_value_blocks():
    t = dataentry.parse_text("Name: Ali\nEmail: a@b.com\n\nName: Sara\nEmail: s@b.com\nCity: Lahore")
    assert t.headers == ["Name", "Email", "City"]
    assert t.rows == [["Ali", "a@b.com", ""], ["Sara", "s@b.com", "Lahore"]]


def test_parse_markdown_and_csv():
    t = dataentry.parse_text("| Item | Qty |\n|---|---|\n| Pen | 3 |")
    assert t.headers == ["Item", "Qty"] and t.rows == [["Pen", "3"]]
    t = dataentry.parse_text("a,b\n1,\"x, y\"\n")
    assert t.rows == [["1", "x, y"]]


def test_check_finds_problems_and_cleans_safely():
    t = dataentry.Table(
        ["Name", "Email", "Phone", "Invoice Date", "Amount", "CNIC", "Company name"],
        [
            ["ALI KHAN", " Ali@X.com ", "0300 1234567", "3/4/2025", "Rs 1,250.50", "3520212345671", "IBM"],
            ["Sara", "sara@", "12", "31st Jan 2025", "abc", "123", "Acme"],
            ["", "ali@x.com", "+92 300 1234567", "", "", "", ""],
        ],
    )
    issues, cleaned, summary = dataentry.check(t, required=["Name"])
    probs = {(i.row, i.column, i.problem.split(" (")[0]) for i in issues}
    assert (2, "Email", "not a valid email address") in probs
    assert (2, "Phone", "not a phone number") in probs
    assert (2, "Amount", "not an amount") in probs
    assert (2, "CNIC", "CNIC should be 13 digits") in probs
    assert (3, "Name", "required but empty") in probs
    assert any(i.row == 3 and "duplicate of row 1" in i.problem for i in issues)  # same email, different case
    assert cleaned[0][:6] == ["Ali Khan", "ali@x.com", "03001234567", "2025-04-03", "1250.50", "35202-1234567-1"]
    assert cleaned[0][6] == "IBM"  # a company name is not title-cased
    assert cleaned[1][3] == "2025-01-31"
    assert summary["rows"] == 3 and summary["issues"] == len(issues)
    assert "row 2, Email" in dataentry.report(issues, summary)


def test_us_dates_and_formats():
    t = dataentry.Table(["Date"], [["03/04/2025"]])
    _, cleaned, _ = dataentry.check(t, day_first=False, date_format="%d/%m/%Y")
    assert cleaned == [["04/03/2025"]]


def test_column_kinds_dont_misfire():
    assert dataentry.column_kind("Corporate name") == "text"
    assert dataentry.column_kind("Invoice No") == "text"
    assert dataentry.column_kind("Unit price") == "amount"
    assert dataentry.column_kind("Mobile #") == "phone"


def test_match_columns_uses_synonyms():
    mapping, left = dataentry.match_columns(
        ["Full Name", "Email Address", "Contact No", "Notes"], ["name", "E-mail", "phone", "favourite colour"]
    )
    assert mapping == {"name": "Full Name", "E-mail": "Email Address", "phone": "Contact No"}
    assert left == ["favourite colour"]


def test_csv_write_append_and_read_back(tmp_path, monkeypatch):
    monkeypatch.setattr(de, "_files_path", lambda raw: tmp_path / raw)
    r = de.enter_rows("people.csv", [{"Name": "Ali", "Email": "a@b.com"}, {"Name": "Sara", "Email": "s@b.com"}])
    assert r.ok and "Added 2 row(s)" in r.text and "all match" in r.text
    r = de.enter_rows("people.csv", [{"name": "Zed", "e-mail": "z@b.com", "age": "4"}])
    assert r.ok and "now 3 rows" in r.text and "Not entered (no matching column): age" in r.text
    t = dataentry.load(str(tmp_path / "people.csv"))
    assert t.headers == ["Name", "Email"] and t.rows[-1] == ["Zed", "z@b.com"]


def test_xlsx_write_and_read_back(tmp_path, monkeypatch):
    monkeypatch.setattr(de, "_files_path", lambda raw: tmp_path / raw)
    r = de.enter_rows("orders.xlsx", json.dumps([{"Item": "Pen", "Qty": "3", "Phone": "0300123"}]))
    assert r.ok, r.text
    r = de.enter_rows("orders.xlsx", [{"Item": "Ink & paper <A4>", "Qty": "10", "Phone": "0311999"}])
    assert r.ok, r.text
    t = dataentry.load(str(tmp_path / "orders.xlsx"))
    assert t.headers == ["Item", "Qty", "Phone"]
    assert t.rows == [["Pen", "3", "0300123"], ["Ink & paper <A4>", "10", "0311999"]]  # leading zeros kept


def test_xlsx_reader_keeps_empty_cells_in_place(tmp_path):
    p = tmp_path / "gaps.xlsx"
    p.write_bytes(dataentry._xlsx_bytes([["A", "B", "C"], ["1", "", "3"]]))
    t = dataentry.load(str(p))
    assert t.rows == [["1", "", "3"]]


def test_check_data_tool_with_records_and_saved_copy(tmp_path, monkeypatch):
    monkeypatch.setattr(de, "_files_path", lambda raw: tmp_path / raw)
    recs = json.dumps([{"Name": "ali", "Email": "ALI@X.COM"}, {"Name": "", "Email": "bad"}])
    out = de.check_data(recs, required=["Name"], save_to="clean.csv")
    assert "row 2, Email 'bad': not a valid email address" in out
    assert "row 2, Name: required but empty" in out
    assert "Saved the cleaned copy" in out
    assert dataentry.load(str(tmp_path / "clean.csv")).rows[0] == ["Ali", "ali@x.com"]
    assert "already exists" in de.check_data(recs, save_to="clean.csv")


def test_read_table_pages(tmp_path):
    p = tmp_path / "t.csv"
    p.write_text("n\n" + "\n".join(str(i) for i in range(1, 121)), encoding="utf-8")
    out = de.read_table(str(p), limit=10, start=100)
    assert "120 row(s)" in out and "101. 101" in out and "110. 110" in out and "111." not in out


def test_tools_registered_in_their_group():
    from app import toolsets
    from app.tools import REGISTRY, load_all

    load_all()
    for name in ("read_table", "check_data", "enter_rows", "fill_form"):
        assert name in REGISTRY and toolsets.group_of(REGISTRY[name]) == "data_entry"
    assert "data_entry" in toolsets.GROUP_HELP
    assert REGISTRY["fill_form"].ui_thread
