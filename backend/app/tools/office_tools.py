"""Office tools (group "office", OFFICE-SALES.md): Excel, Word and PDF files built and changed natively, sales
documents with exact totals, and the business profile. No clicking: each call writes or reads a file in well under a
second, and several builders in one turn run at the same time (parallel_safe)."""

from __future__ import annotations

import json

from .. import undo
from ..office import business, out_path
from ..platform_utils import resolve_path
from . import ToolResult, tool

_BLOCKS_HELP = (
    "Blocks, in order: {type: heading, text, level 1-3} | {type: paragraph, text (**bold** ok)} | {type: bullets or "
    "numbered, items: [..]} | {type: table, columns: [..], rows: [[..]] or [{col: value}], totals: [column names]} | "
    "{type: kv, items: {Label: value}} | {type: image, path} | {type: page_break} | {type: signature, name, title} | "
    "{type: note, text}"
)


def _exists(ext: str):
    def rule(args: dict) -> str | None:
        p = out_path(str(args.get("path", "")), ext)
        return f"Replace the existing file {p.name}?" if p.exists() else None

    return rule


def _arg_list(v):
    if isinstance(v, str):
        try:
            return json.loads(v)
        except ValueError:
            return []
    return v if isinstance(v, list) else []


def _missing(lib: str) -> ToolResult:
    return ToolResult(f"The {lib} package isn't installed yet. Restart Zuvo with start-jarvis.bat (it installs "
                      "missing packages), then try again.", ok=False)


@tool(
    "excel_build",
    "Make a finished Excel workbook from data in one call (no clicking): typed columns (money/date/number formats), "
    "a table with filters, frozen header, a total row, a summary sheet grouped by a column with live SUMIFS formulas, "
    "a chart, highlighted cells. Each sheet: {name, columns: [names or {name, type: text|money|number|int|date|percent}], "
    "rows: [[..]] or [{col: value}], totals: [columns], summary: {by: column, sum: [columns]}, chart: {type: bar|line|pie, "
    "title}, highlight: [{column, over|under|equals, color}]}. Returns the totals it wrote. For data from a batch "
    "use sales_report instead.",
    {
        "path": {"type": "string", "description": "File name or path (.xlsx); a bare name goes in Zuvo's files folder"},
        "sheets": {"type": "array", "items": {"type": "object"}},
        "title": {"type": "string", "description": "Optional title line above the first sheet's table"},
    },
    ["path", "sheets"],
    category="office",
    confirm=_exists(".xlsx"),
    mutates=True,
    parallel_safe=True,
)
def excel_build(path: str, sheets: list, title: str = "") -> ToolResult:
    from ..office import excel

    if not excel.available():
        return _missing("openpyxl")
    sheets = [s for s in _arg_list(sheets) if isinstance(s, dict)]
    if not sheets:
        return ToolResult("Give at least one sheet with columns and rows.", ok=False)
    p = out_path(path, ".xlsx")
    res = excel.build(p, sheets, title)
    parts = []
    for s in res["sheets"]:
        line = f"'{s['name']}' {s['rows']} rows"
        if s.get("totals"):
            line += ", totals " + ", ".join(f"{k} {v:,.2f}" for k, v in s["totals"].items())
        if s.get("summary"):
            line += f", summary of {len(s['summary'])} groups"
        parts.append(line)
    return ToolResult(f"Saved {p} ({'; '.join(parts)}).")


@tool(
    "word_build",
    "Make a finished Word document (.docx) in one call: letterhead from the business profile, title, and blocks. "
    + _BLOCKS_HELP,
    {
        "path": {"type": "string"},
        "title": {"type": "string"},
        "subtitle": {"type": "string"},
        "blocks": {"type": "array", "items": {"type": "object"}},
        "letterhead": {"type": "boolean", "description": "Company header and footer (default true)"},
    },
    ["path", "blocks"],
    category="office",
    confirm=_exists(".docx"),
    mutates=True,
    parallel_safe=True,
)
def word_build(path: str, blocks: list, title: str = "", subtitle: str = "", letterhead: bool = True) -> ToolResult:
    from ..office import word

    if not word.available():
        return _missing("python-docx")
    p = out_path(path, ".docx")
    res = word.build(p, title, [b for b in _arg_list(blocks) if isinstance(b, dict)], letterhead, subtitle)
    return ToolResult(f"Saved {p} ({sum(res['blocks'].values())} blocks).")


@tool(
    "pdf_build",
    "Make a finished PDF (A4) in one call: letterhead from the business profile, title, and blocks. " + _BLOCKS_HELP,
    {
        "path": {"type": "string"},
        "title": {"type": "string"},
        "subtitle": {"type": "string"},
        "blocks": {"type": "array", "items": {"type": "object"}},
        "letterhead": {"type": "boolean"},
        "landscape": {"type": "boolean"},
    },
    ["path", "blocks"],
    category="office",
    confirm=_exists(".pdf"),
    mutates=True,
    parallel_safe=True,
)
def pdf_build(path: str, blocks: list, title: str = "", subtitle: str = "", letterhead: bool = True, landscape: bool = False) -> ToolResult:
    from ..office import pdf

    if not pdf.available():
        return _missing("reportlab")
    p = out_path(path, ".pdf")
    res = pdf.build(p, title, [b for b in _arg_list(blocks) if isinstance(b, dict)], letterhead, subtitle, landscape)
    return ToolResult(f"Saved {p} ({res['pages']} page(s)).")


@tool(
    "word_fill_template",
    "Fill the user's own Word template: every {{Placeholder}} in it (body, tables, header, footer) replaced with "
    "values, saved as a new file. Leave values empty to just list the template's placeholders. For one document per "
    "row of a batch or sheet use mail_merge.",
    {
        "template": {"type": "string", "description": "Path of the .docx template"},
        "path": {"type": "string", "description": "New file to write"},
        "values": {"type": "object", "description": "{Placeholder: value}"},
        "pdf": {"type": "boolean", "description": "Also save a PDF copy"},
    },
    ["template"],
    category="office",
    mutates=True,
    parallel_safe=True,
)
def word_fill_template(template: str, path: str = "", values: dict | None = None, pdf: bool = False) -> ToolResult:
    from ..office import word

    t = resolve_path(template)
    if not t.is_file():
        return ToolResult(f"There's no template at {t}.", ok=False)
    if not values:
        names = word.placeholders(t)
        return ToolResult("Placeholders in the template: " + (", ".join(names) if names else "none (use {{Name}} style)."))
    p = out_path(path or f"{t.stem} filled", ".docx")
    res = word.fill_template(t, p, values)
    msg = f"Saved {p} ({res['replaced']} placeholder(s) filled)."
    if res["missing"]:
        msg += f" No value given for: {', '.join(res['missing'])} (left as they were)."
    if pdf:
        from ..office import pdf as pdfmod

        got = pdfmod.convert(p, p.with_suffix(".pdf"))
        msg += f" PDF: {got['path']}."
    return ToolResult(msg)


@tool(
    "mail_merge",
    "One document per row: fill a Word template ({{Column}} placeholders) for every row of a batch, sheet or CSV, "
    "named by a pattern like 'Letter {Customer}'. Optionally a PDF of each.",
    {
        "template": {"type": "string"},
        "source": {"type": "string", "description": "Batch id ('last' = newest), or a sheet/CSV path"},
        "name_pattern": {"type": "string", "description": "File names, e.g. 'Quote {Customer} {date}'"},
        "folder": {"type": "string", "description": "Where to save (default: the sales folder)"},
        "pdf": {"type": "boolean"},
    },
    ["template", "source"],
    category="office",
    confirm=lambda a: None,
    mutates=True,
)
def mail_merge(template: str, source: str, name_pattern: str = "", folder: str = "", pdf: bool = False) -> ToolResult:
    from ..office import fill_name, word
    from ..sales import report

    t = resolve_path(template)
    if not t.is_file():
        return ToolResult(f"There's no template at {t}.", ok=False)
    _name, cols, rows = report.load(source)
    if not rows:
        return ToolResult("There are no rows to merge.", ok=False)
    out_dir = resolve_path(folder) if folder else business.out_folder()
    out_dir.mkdir(parents=True, exist_ok=True)
    made, missing = [], set()
    for i, r in enumerate(rows[:500], 1):
        values = dict(zip(cols, r))
        name = fill_name(name_pattern or f"{t.stem} {{{cols[0]}}}", values) or f"{t.stem} {i}"
        p = out_dir / f"{name}.docx"
        n = 2
        while p.exists():
            p = out_dir / f"{name} ({n}).docx"
            n += 1
        res = word.fill_template(t, p, values)
        missing |= set(res["missing"])
        made.append(p)
        if pdf:
            from ..office import pdf as pdfmod

            pdfmod.convert(p, p.with_suffix(".pdf"))
    msg = f"Made {len(made)} document(s) in {out_dir}" + (" with PDFs" if pdf else "") + "."
    if missing:
        msg += f" Placeholders with no matching column (left as they were): {', '.join(sorted(missing))}."
    return ToolResult(msg)


@tool(
    "pdf_tools",
    "Everyday PDF work: action=convert (Word/Excel/CSV/text file to PDF; uses Office when installed), merge (paths "
    "-> one PDF), split (one PDF -> parts by ranges like '1-2, 3-end', or every page), text (read it), tables (the "
    "tables in it as rows), fields (list form fields), fill_form (values into a PDF form), info (pages).",
    {
        "action": {"type": "string", "enum": ["convert", "merge", "split", "text", "tables", "fields", "fill_form", "info"]},
        "path": {"type": "string", "description": "The PDF (or the file to convert)"},
        "paths": {"type": "array", "items": {"type": "string"}, "description": "merge: the PDFs in order"},
        "output": {"type": "string", "description": "New file (convert, merge, fill_form) or folder (split)"},
        "ranges": {"type": "string"},
        "values": {"type": "object", "description": "fill_form: {field: value}"},
    },
    ["action"],
    category="office",
    mutates=True,
    parallel_safe=True,
)
def pdf_tools(action: str, path: str = "", paths: list | None = None, output: str = "", ranges: str = "",
              values: dict | None = None) -> ToolResult:
    from ..office import pdf

    src = resolve_path(path) if path else None
    if action == "merge":
        files = [resolve_path(p) for p in (paths or [])]
        bad = [str(f) for f in files if not f.is_file()]
        if len(files) < 2 or bad:
            return ToolResult("Give two or more PDF files" + (f" (not found: {', '.join(bad)})" if bad else "") + ".", ok=False)
        res = pdf.merge(files, out_path(output or "merged", ".pdf"))
        return ToolResult(f"Merged {res['files']} files into {res['path']} ({res['pages']} pages).")
    if src is None or not src.is_file():
        return ToolResult(f"There's no file at {src}.", ok=False)
    if action == "convert":
        res = pdf.convert(src, out_path(output or str(src.with_suffix(".pdf")), ".pdf"))
        return ToolResult(f"Saved {res['path']} ({res['pages']} page(s), made with {res['how']}).")
    if action == "split":
        res = pdf.split(src, resolve_path(output) if output else src.parent / f"{src.stem} parts", ranges)
        return ToolResult(f"Split {src.name} ({res['pages']} pages) into {len(res['files'])} file(s): " + ", ".join(res["files"][:10]))
    if action == "text":
        return ToolResult(pdf.text(src)[:12000] or "No text in that PDF (it may be a scan).")
    if action == "tables":
        tabs = pdf.tables(src)
        if not tabs:
            return ToolResult("I found no tables in that PDF (or pdfplumber isn't installed). Try action=text.")
        out = []
        for t in tabs[:8]:
            out.append(f"Page {t['page']}: " + " | ".join(t["columns"]))
            out += ["  " + " | ".join(r) for r in t["rows"][:40]]
        return ToolResult("\n".join(out))
    if action == "fields":
        f = pdf.form_fields(src)
        return ToolResult("Form fields: " + (", ".join(f"{k}={v or ''}" for k, v in f.items()) if f else "none."))
    if action == "fill_form":
        res = pdf.fill_form(src, out_path(output or f"{src.stem} filled", ".pdf"), values or {})
        msg = f"Saved {res['path']} with {len(res['filled'])} field(s) filled."
        if res["unknown"]:
            msg += f" No such field: {', '.join(res['unknown'])}. Fields: {', '.join(res['fields'][:30])}."
        return ToolResult(msg)
    if action == "info":
        return ToolResult(f"{src.name}: {pdf.pages(src)} page(s).")
    return ToolResult(f"Unknown action {action}.", ok=False)


@tool(
    "make_sales_document",
    "Make an invoice, quotation, order confirmation, receipt or delivery note with exact totals (quantity x price, "
    "discounts, tax, delivery), numbered from the business profile (INV-0001...), as PDF and/or Word. Items: "
    "[{description, qty, unit_price, discount (%), tax (%)}]. Customer: {name, company, address, phone, email} or text.",
    {
        "kind": {"type": "string", "enum": ["invoice", "quotation", "order_confirmation", "receipt", "delivery_note"]},
        "customer": {"type": "object"},
        "items": {"type": "array", "items": {"type": "object"}},
        "number": {"type": "string", "description": "Leave empty to use the next number"},
        "date": {"type": "string"},
        "due": {"type": "string"},
        "notes": {"type": "string"},
        "discount": {"type": "number", "description": "Whole-document discount %"},
        "shipping": {"type": "number"},
        "tax": {"type": "number", "description": "Tax % for lines without their own (default: the profile's)"},
        "formats": {"type": "array", "items": {"type": "string", "enum": ["pdf", "docx"]}},
        "path": {"type": "string", "description": "Optional file name (without extension)"},
    },
    ["kind", "customer", "items"],
    category="office",
    mutates=True,
    parallel_safe=True,
)
def make_sales_document(kind: str, customer, items: list, number: str = "", date: str = "", due: str = "", notes: str = "",
                        discount: float = 0, shipping: float = 0, tax: float | None = None, formats: list | None = None,
                        path: str = "") -> ToolResult:
    from ..office import pdf, sales_docs, word

    if not pdf.available() and "docx" not in (formats or []):
        return _missing("reportlab")
    if "docx" in (formats or []) and not word.available():
        return _missing("python-docx")
    try:
        res = sales_docs.make(kind, customer, [i for i in _arg_list(items) if isinstance(i, dict)], number=number, date=date,
                              due=due, notes=notes, discount=discount or 0, shipping=shipping or 0, tax=tax,
                              formats=formats, path=path)
    except ValueError as e:
        return ToolResult(str(e), ok=False)
    money = business.money
    detail = f"subtotal {money(res['subtotal'])}" + (f", discount {money(res['discount'])}" if res["discount"] else "") + \
        (f", tax {money(res['tax'])}" if res["tax"] else "") + (f", delivery {money(res['shipping'])}" if res["shipping"] else "")
    return ToolResult(f"{res['text']} ({detail}; {res['lines']} line(s)). Saved: " + ", ".join(res["files"]))


@tool(
    "business_profile",
    "The user's company details used on invoices, quotations, letters and reports: company, tagline, address, phone, "
    "email, website, tax_id, currency, currency_symbol, tax_rate, payment_terms, bank, logo (file path), signature, "
    "invoice_prefix, quote_prefix, footer, out_folder. With no changes it shows what's saved. Only save what the "
    "user said; never invent company details.",
    {"changes": {"type": "object", "description": "{field: value}; an empty value removes it"}},
    category="office",
    mutates=True,
)
def business_profile(changes: dict | None = None) -> ToolResult:
    if changes:
        p = business.update(changes)
        return ToolResult("Saved. Business profile now: " + "; ".join(f"{k}={v}" for k, v in p.items() if v),
                          ui={"type": "office_changed"})
    p = business.profile()
    empty = [k for k in business.FIELDS if not p.get(k)]
    return ToolResult("Business profile: " + "; ".join(f"{k}={v}" for k, v in p.items() if v)
                      + (f". Not set: {', '.join(empty)}." if empty else "."))


# Undo: each builder's new file can be taken back (the previous version comes back if it replaced one).
for _name in ("excel_build", "word_build", "pdf_build"):
    _ext = {"excel_build": ".xlsx", "word_build": ".docx", "pdf_build": ".pdf"}[_name]
    undo.SPECS[_name] = (
        (lambda ext: lambda a: undo._snap_write_file({"path": str(out_path(str(a.get("path", "")), ext))}))(_ext),
        undo._undo_write_file,
        None,
    )
