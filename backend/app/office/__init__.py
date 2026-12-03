"""
Native office work: Excel, Word and PDF files built directly from data (OFFICE-SALES.md).

Building a 500-row Excel report by clicking through Excel takes minutes and dozens of model calls; writing it with
openpyxl takes a fraction of a second and none. So Zuvo makes files natively:

    excel.py     workbooks: typed columns, money/date formats, tables with filters, totals, summaries with live
                 SUMIFS formulas, charts, frozen headers
    word.py      documents from blocks (headings, paragraphs, lists, tables, key-value lines, signature), letterhead
                 from the business profile, {{placeholder}} templates and mail merge
    pdf.py       the same blocks as a PDF (reportlab), tables to PDF, merge/split/text/tables/form filling (pypdf,
                 pdfplumber), and Word/Excel to PDF (Office itself when installed, else Zuvo's own renderer)
    sales_docs   invoices, quotations, order confirmations, receipts, delivery notes with exact totals
    business     the company profile those documents come from
    com.py       Microsoft Office through COM when it is installed (exact PDF export, recalculation, Outlook mail)

Every builder returns facts about what it wrote (rows, totals, pages, path) so the model can report without
opening the file. Nothing here clicks or types.
"""

from __future__ import annotations

import datetime as dt
import re
from pathlib import Path

# A block is one piece of a document, shared by word.py and pdf.py:
#   {"type": "heading", "text": "...", "level": 1}
#   {"type": "paragraph", "text": "..."}                    (**bold** allowed)
#   {"type": "bullets" | "numbered", "items": ["...", ...]}
#   {"type": "table", "columns": [...], "rows": [[...] | {...}], "totals": ["Amount"]}
#   {"type": "kv", "items": {"Label": "value", ...}}        (or [["Label", "value"], ...])
#   {"type": "image", "path": "...", "width_cm": 12}
#   {"type": "page_break"} | {"type": "signature", "name": "...", "title": "..."} | {"type": "note", "text": "..."}
BLOCK_TYPES = ("heading", "paragraph", "bullets", "numbered", "table", "kv", "image", "page_break", "signature", "note")


def out_path(raw: str, ext: str) -> Path:
    """Where a new file goes: a bare name goes in the files folder (Settings > Save locations)."""
    from ..tools.files import new_file_path

    name = (raw or "").strip() or f"Zuvo {dt.datetime.now():%Y-%m-%d %H%M}"
    p = new_file_path(name)
    if p.suffix.lower() != ext:
        p = p.with_name(p.name + ext) if p.suffix.lower() not in (".xlsx", ".docx", ".pdf", ".csv", ".xlsm") else p.with_suffix(ext)
    p.parent.mkdir(parents=True, exist_ok=True)
    return p


def fill_name(pattern: str, values: dict) -> str:
    """'Invoice {Customer} {date}' -> 'Invoice Ali Traders 2026-11-30' (file-name safe)."""
    today = dt.date.today().isoformat()

    def sub(m: re.Match) -> str:
        key = m.group(1).strip()
        if key.lower() == "date":
            return today
        for k, v in values.items():
            if str(k).strip().lower() == key.lower():
                return str(v)
        return m.group(0)

    name = re.sub(r"\{\{?\s*([^{}]+?)\s*\}?\}", sub, pattern)
    return re.sub(r'[<>:"/\\|?*\x00-\x1f]+', " ", name).strip()[:150] or "document"


def normalize_rows(columns: list[str], rows: list) -> list[list]:
    """Rows as lists in column order, whether they came as lists or as {column: value} objects."""
    out = []
    for r in rows or []:
        if isinstance(r, dict):
            low = {str(k).strip().lower(): v for k, v in r.items()}
            out.append([r.get(c, low.get(str(c).strip().lower(), "")) for c in columns])
        elif isinstance(r, (list, tuple)):
            out.append(list(r) + [""] * (len(columns) - len(r)))
        else:
            out.append([r] + [""] * (len(columns) - 1))
    return out


def columns_of(rows: list) -> list[str]:
    cols: list[str] = []
    for r in rows or []:
        if isinstance(r, dict):
            cols += [str(k) for k in r if str(k) not in cols]
    return cols


_NUM = re.compile(r"^\s*[-+]?(?:[A-Za-z$€£₨]{0,4}\.?\s*)?[-+]?\d[\d,]*(?:\.\d+)?\s*%?\s*(?:[A-Za-z]{0,4})?\s*$")


def to_number(v) -> float | None:
    """'Rs 1,250.50' -> 1250.5; '12%' -> 12.0; anything else -> None."""
    if isinstance(v, bool):
        return None
    if isinstance(v, (int, float)):
        return float(v)
    s = str(v or "").strip()
    if not s or not _NUM.match(s):
        return None
    neg = s.startswith("-") or (s.startswith("(") and s.endswith(")"))
    digits = re.sub(r"[^\d.]", "", s)
    if digits.count(".") > 1 or not re.search(r"\d", digits):
        return None
    try:
        n = float(digits)
    except ValueError:
        return None
    return -n if neg else n


def to_date(v) -> dt.date | None:
    if isinstance(v, dt.datetime):
        return v.date()
    if isinstance(v, dt.date):
        return v
    from .. import dataentry

    return dataentry.parse_date(str(v or ""))


def guess_type(name: str, values: list) -> str:
    """text | money | number | int | date | percent, from the column name first, then the values."""
    n = (name or "").lower()
    if re.search(r"(amount|price|total|cost|revenue|sales|value|balance|paid|due|rate|fee|subtotal|tax amount|discount amount|rs\b|pkr|usd)", n) and not re.search(r"(date|id|no\b|number|phone|qty)", n):
        return "money"
    if re.search(r"(%|percent|margin|share)", n):
        return "percent"
    if re.search(r"(qty|quantity|units|count|pcs|pieces)", n):
        return "int"
    if re.search(r"(date|day|due on|created|delivered|dated)", n):
        return "date"
    if re.search(r"(phone|mobile|cnic|ntn|zip|postal|code|id\b|no\.?$|number|invoice|order|sku|ref)", n):
        return "text"
    vals = [v for v in values if str(v or "").strip()][:30]
    if vals and all(to_number(v) is not None for v in vals):
        return "number"
    if vals and sum(1 for v in vals if to_date(v)) >= max(1, int(len(vals) * 0.8)):
        return "date"
    return "text"
