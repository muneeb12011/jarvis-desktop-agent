"""
Excel workbooks built natively with openpyxl (OFFICE-SALES.md).

build(path, sheets) writes a finished, formatted workbook in one go:

    {"name": "Orders",
     "columns": ["Date", "Customer", {"name": "Amount", "type": "money"}],   # type is guessed when left out
     "rows": [[...], ...] or [{"Date": ..., ...}],
     "totals": ["Amount"],                 # a total row under the table (SUBTOTAL, so it follows the filter)
     "summary": {"by": "Customer", "sum": ["Amount"], "count": true, "sheet": "By customer"},
     "chart": {"type": "bar", "title": "Sales by customer"},               # on the summary (or the data) sheet
     "highlight": [{"column": "Amount", "over": 100000, "color": "C6EFCE"}],
     "freeze": true, "table": true}

Values are written as real numbers and dates (not text), so sums and sorting work in Excel. Summary sheets use
SUMIFS/COUNTIFS formulas that point at the data sheet, so they stay live when rows are added; the same numbers are
also computed here and returned, because openpyxl doesn't calculate formulas.
"""

from __future__ import annotations

import datetime as dt
import logging
from pathlib import Path

from . import business, guess_type, normalize_rows, to_date, to_number

logger = logging.getLogger(__name__)

HEADER_FILL = "1F2937"
HEADER_FONT = "FFFFFF"
TOTAL_FILL = "E5E7EB"
_FORMATS = {"money": "#,##0.00", "number": "#,##0.##", "int": "#,##0", "percent": "0.0%", "date": "dd-mmm-yyyy"}
_CHARTS = ("bar", "col", "column", "line", "pie")


def available() -> bool:
    try:
        import openpyxl  # noqa: F401

        return True
    except Exception:
        return False


def _col_specs(columns: list, rows: list) -> list[dict]:
    names = [c["name"] if isinstance(c, dict) else str(c) for c in columns]
    table = normalize_rows(names, rows)
    specs = []
    for i, c in enumerate(columns):
        spec = dict(c) if isinstance(c, dict) else {"name": str(c)}
        spec["name"] = str(spec.get("name", f"Column {i + 1}"))
        if not spec.get("type"):
            spec["type"] = guess_type(spec["name"], [r[i] for r in table])
        specs.append(spec)
    return specs


def _cell_value(v, kind: str):
    if v is None or (isinstance(v, str) and not v.strip()):
        return None
    if kind in ("money", "number", "int"):
        n = to_number(v)
        if n is None:
            return str(v)
        return int(n) if kind == "int" and float(n).is_integer() else n
    if kind == "percent":
        n = to_number(v)
        if n is None:
            return str(v)
        return n / 100 if (str(v).strip().endswith("%") or abs(n) > 1) else n
    if kind == "date":
        d = to_date(v)
        return d if d else str(v)
    if isinstance(v, (int, float)) and not isinstance(v, bool):
        return v
    return str(v)


def _letter(i: int) -> str:
    from openpyxl.utils import get_column_letter

    return get_column_letter(i)


def _safe_sheet(name: str, used: set[str]) -> str:
    import re

    base = re.sub(r"[\[\]:*?/\\]", " ", str(name or "Sheet")).strip()[:31] or "Sheet"
    out, n = base, 2
    while out.lower() in used:
        suffix = f" {n}"
        out = base[: 31 - len(suffix)] + suffix
        n += 1
    used.add(out.lower())
    return out


def build(path: Path, sheets: list[dict], title: str = "") -> dict:
    """Write the workbook. Returns {"path", "sheets": [{"name", "rows", "totals": {...}, "summary": [...]}]}."""
    path = Path(path)
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
    from openpyxl.worksheet.table import Table, TableStyleInfo

    wb = Workbook()
    wb.remove(wb.active)
    used: set[str] = set()
    facts = []
    thin = Side(style="thin", color="D1D5DB")
    sym = business.profile().get("currency_symbol", "")
    for n, spec in enumerate(sheets or [], 1):
        cols = _col_specs(spec.get("columns") or _infer_columns(spec.get("rows") or []), spec.get("rows") or [])
        names = [c["name"] for c in cols]
        rows = normalize_rows(names, spec.get("rows") or [])
        ws = wb.create_sheet(_safe_sheet(spec.get("name") or f"Sheet{n}", used))
        start = 1
        heading = spec.get("title") or (title if n == 1 else "")
        if heading:
            ws.cell(1, 1, heading).font = Font(bold=True, size=14)
            start = 3
        for j, c in enumerate(cols, 1):
            cell = ws.cell(start, j, c["name"])
            cell.font = Font(bold=True, color=HEADER_FONT)
            cell.fill = PatternFill("solid", fgColor=HEADER_FILL)
            cell.alignment = Alignment(vertical="center", wrap_text=True)
        for i, r in enumerate(rows, start + 1):
            for j, c in enumerate(cols, 1):
                cell = ws.cell(i, j, _cell_value(r[j - 1], c["type"]))
                fmt = c.get("format") or _FORMATS.get(c["type"])
                if c["type"] == "money" and sym and not c.get("format"):
                    fmt = f'"{sym} "#,##0.00'
                if fmt and not isinstance(cell.value, str):
                    cell.number_format = fmt
                cell.border = Border(bottom=thin)
        last = start + len(rows)
        sheet_facts: dict = {"name": ws.title, "rows": len(rows), "columns": names}
        if rows and spec.get("table", True) and not heading:
            ref = f"A{start}:{_letter(len(cols))}{last}"
            tname = "T" + "".join(ch for ch in ws.title if ch.isalnum())[:20] + str(n)
            t = Table(displayName=tname, ref=ref)
            t.tableStyleInfo = TableStyleInfo(name="TableStyleMedium2", showRowStripes=True)
            ws.add_table(t)
        elif rows:
            ws.auto_filter.ref = f"A{start}:{_letter(len(cols))}{last}"
        totals = [t for t in (spec.get("totals") or []) if t in names]
        if totals and rows:
            tr = last + 1
            ws.cell(tr, 1, "Total").font = Font(bold=True)
            sums = {}
            for t in totals:
                j = names.index(t) + 1
                col = _letter(j)
                cell = ws.cell(tr, j, f"=SUBTOTAL(109,{col}{start + 1}:{col}{last})")
                cell.font = Font(bold=True)
                cell.number_format = ws.cell(start + 1, j).number_format
                sums[t] = round(sum(x for x in (to_number(r[j - 1]) for r in rows) if x is not None), 2)
            for j in range(1, len(cols) + 1):
                ws.cell(tr, j).fill = PatternFill("solid", fgColor=TOTAL_FILL)
            sheet_facts["totals"] = sums
        for h in spec.get("highlight") or []:
            _highlight(ws, h, names, start, last)
        _autosize(ws, cols, rows, start)
        if spec.get("freeze", True) and rows:
            ws.freeze_panes = ws.cell(start + 1, 1)
        summary = spec.get("summary")
        chart = spec.get("chart")
        if summary and rows:
            sws, sfacts = _summary(wb, used, ws, summary, cols, rows, start, last)
            sheet_facts["summary"] = sfacts
            if chart:
                _chart(sws, chart, 2, len(sfacts) + 1, 1, [2 + k for k in range(len(summary.get("sum") or []) or 1)])
        elif chart and rows:
            cat = names.index(chart.get("category")) + 1 if chart.get("category") in names else 1
            vals = [names.index(v) + 1 for v in (chart.get("values") or []) if v in names] or [
                j for j, c in enumerate(cols, 1) if c["type"] in ("money", "number", "int")][:1]
            if vals:
                _chart(ws, chart, start, last, cat, vals)
        facts.append(sheet_facts)
    if not wb.sheetnames:
        wb.create_sheet("Sheet1")
    wb.properties.creator = business.profile().get("company") or "Zuvo"
    path.parent.mkdir(parents=True, exist_ok=True)
    wb.save(path)
    return {"path": str(path), "sheets": facts}


def _infer_columns(rows: list) -> list[str]:
    from . import columns_of

    cols = columns_of(rows)
    if cols:
        return cols
    width = max((len(r) for r in rows if isinstance(r, (list, tuple))), default=0)
    return [f"Column {i + 1}" for i in range(width)]


def _highlight(ws, h: dict, names: list[str], start: int, last: int) -> None:
    from openpyxl.formatting.rule import CellIsRule
    from openpyxl.styles import PatternFill

    col = h.get("column")
    if col not in names:
        return
    letter = _letter(names.index(col) + 1)
    color = str(h.get("color") or "C6EFCE").lstrip("#")[:6]
    rng = f"{letter}{start + 1}:{letter}{last}"
    if "over" in h:
        rule = CellIsRule(operator="greaterThan", formula=[str(to_number(h["over"]) or 0)], fill=PatternFill("solid", fgColor=color))
    elif "under" in h:
        rule = CellIsRule(operator="lessThan", formula=[str(to_number(h["under"]) or 0)], fill=PatternFill("solid", fgColor=color))
    elif "equals" in h:
        rule = CellIsRule(operator="equal", formula=['"%s"' % str(h["equals"]).replace('"', "")], fill=PatternFill("solid", fgColor=color))
    else:
        return
    ws.conditional_formatting.add(rng, rule)


def _autosize(ws, cols: list[dict], rows: list[list], start: int) -> None:
    for j, c in enumerate(cols, 1):
        if c.get("width"):
            w = float(c["width"])
        else:
            longest = max([len(str(c["name"]))] + [len(_shown(r[j - 1], c["type"])) for r in rows[:500]])
            w = min(max(8, longest + 2), 60)
        ws.column_dimensions[_letter(j)].width = w


def _shown(v, kind: str) -> str:
    if kind == "money":
        n = to_number(v)
        return f"Rs {n:,.2f}" if n is not None else str(v or "")
    if kind == "date":
        return "30-Nov-2026"
    return str(v if v is not None else "")


def _summary(wb, used, data_ws, summary: dict, cols: list[dict], rows: list[list], start: int, last: int):
    """A summary sheet: one row per group with live SUMIFS/COUNTIFS formulas, biggest first."""
    from openpyxl.styles import Font, PatternFill

    names = [c["name"] for c in cols]
    by = summary.get("by")
    if by not in names:
        by = next((c["name"] for c in cols if c["type"] == "text"), names[0])
    sums = [s for s in (summary.get("sum") or []) if s in names] or [
        c["name"] for c in cols if c["type"] == "money"][:1]
    count = summary.get("count", True)
    bj = names.index(by)
    groups: dict[str, dict] = {}
    for r in rows:
        key = str(r[bj] if r[bj] is not None else "").strip() or "(blank)"
        g = groups.setdefault(key, {"count": 0, **{s: 0.0 for s in sums}})
        g["count"] += 1
        for s in sums:
            n = to_number(r[names.index(s)])
            g[s] += n or 0.0
    order = sorted(groups.items(), key=lambda kv: -(kv[1][sums[0]] if sums else kv[1]["count"]))
    ws = wb.create_sheet(_safe_sheet(summary.get("sheet") or f"By {by}", used))
    headers = [by] + [f"Total {s}" for s in sums] + (["Count"] if count else [])
    for j, h in enumerate(headers, 1):
        cell = ws.cell(1, j, h)
        cell.font = Font(bold=True, color=HEADER_FONT)
        cell.fill = PatternFill("solid", fgColor=HEADER_FILL)
    ref = f"'{data_ws.title}'!"
    bl = _letter(bj + 1)
    crit = f"{ref}${bl}${start + 1}:${bl}${last}"
    sym = business.profile().get("currency_symbol", "")
    facts = []
    for i, (key, g) in enumerate(order, 2):
        ws.cell(i, 1, key)
        for k, s in enumerate(sums, 2):
            sl = _letter(names.index(s) + 1)
            cell = ws.cell(i, k, f'=SUMIFS({ref}${sl}${start + 1}:${sl}${last},{crit},$A{i})')
            cell.number_format = f'"{sym} "#,##0.00' if sym else "#,##0.00"
        if count:
            ws.cell(i, 2 + len(sums), f"=COUNTIFS({crit},$A{i})")
        facts.append({by: key, **{s: round(g[s], 2) for s in sums}, "count": g["count"]})
    tr = len(order) + 2
    ws.cell(tr, 1, "Total").font = Font(bold=True)
    for k in range(2, len(headers) + 1):
        col = _letter(k)
        cell = ws.cell(tr, k, f"=SUM({col}2:{col}{tr - 1})")
        cell.font = Font(bold=True)
        cell.number_format = ws.cell(2, k).number_format if len(order) else "General"
    for j in range(1, len(headers) + 1):
        ws.column_dimensions[_letter(j)].width = max(12, min(45, max([len(str(h)) for h in headers] + [len(str(k)) for k, _ in order[:200]]) + 2))
    ws.freeze_panes = "A2"
    return ws, facts


def _chart(ws, chart: dict, first_row: int, last_row: int, cat_col: int, value_cols: list[int]) -> None:
    from openpyxl.chart import BarChart, LineChart, PieChart, Reference

    kind = str(chart.get("type") or "bar").lower()
    if kind not in _CHARTS:
        kind = "bar"
    if kind == "pie":
        c = PieChart()
        value_cols = value_cols[:1]
    elif kind == "line":
        c = LineChart()
    else:
        c = BarChart()
        c.type = "col" if kind in ("col", "column", "bar") else "bar"
    c.title = str(chart.get("title") or "")[:80] or None
    end = min(last_row, first_row + 30)  # a readable chart: the top 30
    for vc in value_cols:
        data = Reference(ws, min_col=vc, min_row=first_row - 1 if first_row > 1 else 1, max_row=end)
        c.add_data(data, titles_from_data=True)
    cats = Reference(ws, min_col=cat_col, min_row=first_row, max_row=end)
    c.set_categories(cats)
    c.height, c.width = 9, 18
    anchor = chart.get("anchor") or f"{_letter(max(value_cols + [cat_col]) + 2)}2"
    ws.add_chart(c, anchor)


def read_values(path: Path, sheet: str = "") -> dict:
    """Headers and rows of one sheet (cached values if Excel saved them), for reports and PDFs."""
    from .. import dataentry

    t = dataentry.load(str(path), sheet)
    return {"headers": t.headers, "rows": t.rows, "sheets": t.sheets}


def today_name(prefix: str) -> str:
    return f"{prefix} {dt.date.today():%Y-%m-%d}"
