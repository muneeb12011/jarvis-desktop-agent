"""Data entry tools: read a table from anywhere, check it like a careful human would, add rows to a CSV or Excel
file and read them back, and fill the form on screen field by field with a read-back check.

The playbook the agent follows (prompts.py) is: read the source -> pull out the records -> check_data -> show the
problems -> enter (enter_rows, a Google Sheet tool, or fill_form per record) -> confirm what landed."""

from __future__ import annotations

import json
import time

from .. import dataentry
from ..platform_utils import resolve_path
from . import ToolResult, tool


def _files_path(raw: str):
    from .files import new_file_path

    return new_file_path(raw)


def _confirm_enter(args: dict) -> str | None:
    p = _files_path(str(args.get("target", "")))
    if p.exists():
        n = len(_rows_arg(args.get("rows")))
        return f"Add {n} row(s) to {p.name}?"
    return None


def _rows_arg(rows) -> list:
    if isinstance(rows, str):
        try:
            rows = json.loads(rows)
        except json.JSONDecodeError:
            t = dataentry.parse_text(rows)
            return t.records()
    return rows if isinstance(rows, list) else []


def _table_text(t: dataentry.Table, start: int, limit: int) -> str:
    lines = [f"Source: {t.origin}" + (f" (sheets: {', '.join(t.sheets)})" if len(t.sheets) > 1 else "")]
    lines.append(f"{len(t.rows)} row(s), columns: " + " | ".join(t.headers))
    for i, r in enumerate(t.rows[start : start + limit], start=start + 1):
        lines.append(f"{i}. " + " | ".join(r))
    if start + limit < len(t.rows):
        lines.append(f"...rows {start + limit + 1}-{len(t.rows)} not shown (use start= to page).")
    return "\n".join(lines)


@tool(
    "read_table",
    "Read rows from a spreadsheet or list: a CSV/Excel file path, any document (PDF, Word), or text the user "
    "pasted (copied Excel cells, CSV, a table, or 'Field: value' blocks). Returns numbered rows with the column "
    "names. Use it before data entry to see exactly what you are working from.",
    {
        "source": {"type": "string", "description": "File path, or the pasted text itself"},
        "sheet": {"type": "string", "description": "Excel sheet name (optional)"},
        "start": {"type": "integer", "description": "First row to show, 0-based (default 0)"},
        "limit": {"type": "integer", "description": "Rows to show (default 50, max 200)"},
    },
    ["source"],
    category="data_entry",
)
def read_table(source: str, sheet: str = "", start: int = 0, limit: int = 50) -> str:
    try:
        t = dataentry.load(source, sheet, resolve=resolve_path)
    except Exception as e:  # noqa: BLE001
        return f"I couldn't read that: {e}"
    if not t.headers:
        return "I found no rows in that."
    return _table_text(t, max(0, int(start or 0)), max(1, min(int(limit or 50), 200)))


@tool(
    "check_data",
    "Check records before they are entered, the way a careful data entry checker would: required fields, valid "
    "emails, phone numbers, CNICs, dates, amounts and numbers, duplicates, stray spaces. Lists each problem by row "
    "and column. With save_to, also writes a cleaned copy (consistent dates, phones, amounts; nothing invented). "
    "source can be a file, pasted text, or a JSON list of records you extracted.",
    {
        "source": {"type": "string", "description": "File path, pasted text, or JSON list of objects"},
        "required": {"type": "array", "items": {"type": "string"}, "description": "Columns that must not be empty"},
        "key": {"type": "string", "description": "Column that must be unique, e.g. 'Invoice No' (default: email/CNIC)"},
        "date_format": {"type": "string", "description": "Output date format, default %Y-%m-%d (e.g. %d/%m/%Y)"},
        "us_dates": {"type": "boolean", "description": "Read 03/04/2025 as March 4 (default: 3 April)"},
        "save_to": {"type": "string", "description": "Optional .csv or .xlsx path for the cleaned copy"},
        "sheet": {"type": "string"},
    },
    ["source"],
    category="data_entry",
    mutates=True,
)
def check_data(
    source: str,
    required: list | None = None,
    key: str = "",
    date_format: str = "",
    us_dates: bool = False,
    save_to: str = "",
    sheet: str = "",
) -> str:
    try:
        t = _as_table(source, sheet)
    except Exception as e:  # noqa: BLE001
        return f"I couldn't read that: {e}"
    if not t.headers:
        return "There are no rows to check."
    issues, cleaned, summary = dataentry.check(
        t, [str(r) for r in (required or [])], key, date_format or "%Y-%m-%d", day_first=not us_dates
    )
    out = dataentry.report(issues, summary)
    if save_to:
        p = _files_path(save_to)
        if p.exists():
            return out + f"\n\nI didn't save the cleaned copy: {p} already exists. Pick a new file name."
        try:
            dataentry.write(p, t.headers, cleaned)
            out += f"\n\nSaved the cleaned copy to {p}."
        except Exception as e:  # noqa: BLE001
            out += f"\n\nCouldn't save the cleaned copy: {e}"
    return out


def _as_table(source: str, sheet: str = "") -> dataentry.Table:
    s = (source or "").strip()
    if s.startswith("["):
        try:
            recs = json.loads(s)
            if isinstance(recs, list) and recs and all(isinstance(r, dict) for r in recs):
                headers: list[str] = []
                for r in recs:
                    headers += [str(k) for k in r if str(k) not in headers]
                rows = [["" if r.get(h) is None else str(r.get(h)) for h in headers] for r in recs]
                return dataentry.Table(headers, rows, "records")
        except json.JSONDecodeError:
            pass
    return dataentry.load(s, sheet, resolve=resolve_path)


@tool(
    "enter_rows",
    "Add records as new rows at the end of a CSV or Excel (.xlsx) file, matching your field names to the file's "
    "columns (E-mail = Email Address and so on). Creates the file with a header row if it doesn't exist. Reads "
    "the rows back afterwards and reports anything that didn't land exactly. Run check_data first. For a Google "
    "Sheet use the Google Sheets tools; for a form in an app or web page use fill_form.",
    {
        "target": {"type": "string", "description": "Path to a .csv or .xlsx file"},
        "rows": {
            "type": "array",
            "items": {"type": "object"},
            "description": "Records as objects, e.g. [{\"Name\": \"Ali\", \"Email\": \"ali@x.com\"}]",
        },
        "sheet": {"type": "string", "description": "Excel sheet to add to (default: the first)"},
    },
    ["target", "rows"],
    category="data_entry",
    confirm=_confirm_enter,
    mutates=True,
)
def enter_rows(target: str, rows: list, sheet: str = "") -> ToolResult:
    recs = [r for r in _rows_arg(rows) if isinstance(r, dict)]
    if not recs:
        return ToolResult("Give me the rows as a list of records (field: value).", ok=False)
    p = _files_path(target)
    fields: list[str] = []
    for r in recs:
        fields += [str(k) for k in r if str(k) not in fields]
    headers = fields
    if p.is_file() and p.stat().st_size > 0:
        try:
            existing = dataentry.load(str(p), sheet)
        except Exception as e:  # noqa: BLE001
            return ToolResult(f"I couldn't open {p.name}: {e}", ok=False)
        if existing.headers:
            headers = existing.headers
    mapping, unmatched = dataentry.match_columns(headers, fields)
    if not mapping:
        return ToolResult(
            f"None of the fields ({', '.join(fields)}) match the columns of {p.name} ({', '.join(headers)}). "
            "Rename the fields to the column names and try again.",
            ok=False,
        )
    col_of = {col: f for f, col in mapping.items()}
    values = [["" if r.get(col_of.get(h, "")) is None else str(r.get(col_of.get(h, ""), "")) for h in headers] for r in recs]
    before = 0
    if p.is_file() and p.stat().st_size > 0:
        before = len(dataentry.load(str(p), sheet).rows)
    try:
        how = dataentry.write(p, headers, values, sheet)
    except Exception as e:  # noqa: BLE001
        return ToolResult(f"I couldn't add the rows: {e}", ok=False)
    # Read back and compare, so "done" means it's really in the file.
    after = dataentry.load(str(p), sheet)
    landed = after.rows[before : before + len(values)]
    bad = []
    for i, (want, got) in enumerate(zip(values, landed), start=before + 1):
        for h, a, b in zip(headers, want, got + [""] * (len(want) - len(got))):
            if _same(a, b):
                continue
            bad.append(f"row {i} {h}: wrote '{a}', file has '{b}'")
    msg = f"Added {len(values)} row(s) to {p} (now {len(after.rows)} rows)."
    if len(landed) < len(values):
        bad.append(f"only {len(landed)} of {len(values)} rows read back")
    msg += " Read back: " + ("all match." if not bad else f"{len(bad)} difference(s): " + "; ".join(bad[:8]))
    if unmatched:
        msg += f" Not entered (no matching column): {', '.join(unmatched)}."
    empty_cols = [h for h in headers if h not in col_of]
    if empty_cols and p.exists():
        msg += f" Left empty: {', '.join(empty_cols[:10])}."
    if how == "rewritten":
        msg += " (Saved without openpyxl, so cell formatting in that workbook was not kept.)"
    return ToolResult(msg, ok=not bad)


def _same(a: str, b: str) -> bool:
    if a.strip() == b.strip():
        return True
    try:
        return abs(float(a) - float(b)) < 1e-9
    except ValueError:
        return False


@tool(
    "fill_form",
    "Fill the form that's on screen now (an app, a web page, an Excel data form), field by field, and check each "
    "field afterwards by reading its value back. Identify fields by their [number] from the latest screenshot or "
    "by their label text. Take a screenshot first. Never submits unless submit_id is given. Use once per record.",
    {
        "fields": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "id": {"type": "integer", "description": "The field's [number] in the latest screenshot"},
                    "label": {"type": "string", "description": "Or the field's label / placeholder text"},
                    "value": {"type": "string"},
                },
            },
        },
        "submit_id": {"type": "integer", "description": "Optional [number] of the Save/Submit button to click after"},
    },
    ["fields"],
    category="data_entry",
    ui_thread=True,
    mutates=True,
)
def fill_form(fields: list, submit_id: int | None = None) -> ToolResult:
    from .. import actuator, uia
    from . import screen

    elements = list(screen.STATE.get("elements") or [])
    if not elements:
        return ToolResult("Take a screenshot first so I can see the form's fields.", ok=False)
    editable = [e for e in elements if e.control_type in ("Edit", "ComboBox", "Document")]
    done, problems = [], []
    used: set[int] = set()
    for f in fields or []:
        if not isinstance(f, dict):
            continue
        value = "" if f.get("value") is None else str(f.get("value"))
        el = None
        if f.get("id") is not None:
            el = next((e for e in elements if e.id == int(f["id"])), None)
        elif f.get("label"):
            el = _by_label(editable, str(f["label"]), used, elements)
        name = f.get("label") or (el.name if el else f"[{f.get('id')}]")
        if el is None:
            problems.append(f"{name}: no such field on screen")
            continue
        used.add(el.id)
        actuator.click(*el.center)
        time.sleep(0.12)
        if el.control_type != "ComboBox":
            actuator.hotkey(["ctrl", "a"])
        actuator.type_text(value)
        time.sleep(0.12)
        got = uia.focused_value()
        if got is None:
            done.append(f"{name} (typed; this app doesn't let me read it back)")
        elif _same(" ".join(got.split()), " ".join(value.split())):
            done.append(f"{name} ✓")
        elif uia.focused_is_password():
            done.append(f"{name} (password box, not read back)")
        else:
            problems.append(f"{name}: typed '{value}' but the field shows '{got[:80]}'")
        if el.control_type == "ComboBox":
            actuator.hotkey(["enter"])
    msg = f"Filled {len(done)} field(s): " + ", ".join(done) if done else "Filled nothing."
    if problems:
        msg += "\nProblems: " + "; ".join(problems)
    if submit_id is not None and not problems:
        btn = next((e for e in elements if e.id == int(submit_id)), None)
        if btn:
            actuator.click(*btn.center)
            msg += f"\nClicked [{submit_id}] {btn.name}."
    elif submit_id is not None:
        msg += "\nI did NOT submit because of the problems above."
    return screen._observe(msg) if hasattr(screen, "_observe") else ToolResult(msg, ok=not problems)


def _by_label(editable, label: str, used: set[int], elements):
    want = dataentry._norm(label)
    for e in editable:  # the field's own name (UIA often names an edit box after its label or placeholder)
        if e.id not in used and want and (want == dataentry._norm(e.name) or want in dataentry._norm(e.name)):
            return e
    # else: the nearest empty-named field to the right of / below a text with that label
    labels = [e for e in elements if want and want in dataentry._norm(e.name)]
    for lab in labels:
        lx, ly = lab.center
        best = None
        for e in editable:
            if e.id in used:
                continue
            ex, ey = e.center
            dx, dy = ex - lx, ey - ly
            if (abs(dy) < 25 and 0 < dx < 600) or (0 < dy < 90 and abs(dx) < 300):
                d = abs(dx) + abs(dy) * 2
                if best is None or d < best[0]:
                    best = (d, e)
        if best:
            return best[1]
    return None
