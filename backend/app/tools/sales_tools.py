"""Sales tools (group "sales", OFFICE-SALES.md): records in (intake), into the company software (entry templates,
learned once and replayed with no AI), reports and documents out, saved playbooks, and the background business
contact finder. Records live in batches on disk; the model works with batch ids and short previews."""

from __future__ import annotations

import json

from .. import autonomy
from ..sales import appdrive, batches, book, contacts, intake, playbooks, report
from . import ToolResult, tool


def _list(v):
    if isinstance(v, str):
        try:
            v = json.loads(v)
        except ValueError:
            return [x.strip() for x in v.split(",") if x.strip()]
    return v if isinstance(v, list) else []


@tool(
    "intake",
    "Read orders, leads or other records from wherever they are and save them as a batch: an Excel/CSV/PDF/Word "
    "file, a folder of them, pasted text, 'outlook:<words>' (recent Outlook Inbox mail and its attachments) or "
    "'gmail:<search>'. Tables are read in code; free text (an order written in an email) is read by the fast model "
    "with nothing guessed. Records are checked (dates, amounts, phones, duplicates) and matched to `fields`. Returns "
    "the batch id and a short preview: use the id with enter_batch, sales_report, mail_merge, run_sales_job.",
    {
        "source": {"type": "string"},
        "fields": {"type": "array", "items": {"type": "string"}, "description": "Columns wanted, e.g. the entry form's fields"},
        "name": {"type": "string", "description": "A name for the batch, e.g. 'orders 30 Nov'"},
        "hint": {"type": "string", "description": "What the records are, e.g. 'purchase orders from shops'"},
        "days": {"type": "integer", "description": "Mail: how many days back (default 3)"},
    },
    ["source"],
    category="sales",
)
def intake_tool(source: str, fields: list | None = None, name: str = "", hint: str = "", days: int = 3) -> ToolResult:
    try:
        res = intake.run(source, [str(f) for f in _list(fields)], name, hint, days)
    except ValueError as e:
        return ToolResult(str(e), ok=False)
    b = res["batch"]
    text = batches.preview(b, 0, 6, with_status=False)
    if res["missing"]:
        text += "\nNot found in the source: " + ", ".join(res["missing"])
    if res["report"]:
        text += "\n" + res["report"][:1500]
    if res["notes"]:
        text += "\n(" + "; ".join(res["notes"])[:300] + ")"
    return ToolResult(text)


intake_tool.__name__ = "intake"


@tool(
    "show_batch",
    "Show rows of a batch (with each row's status: entered, verified, failed...), list recent batches (no id), or "
    "change a row: row=<n> with values={column: value}, or drop=true to remove it.",
    {
        "batch": {"type": "string", "description": "Batch id, or 'last'"},
        "start": {"type": "integer", "description": "First row to show, 1-based"},
        "limit": {"type": "integer"},
        "row": {"type": "integer"},
        "values": {"type": "object"},
        "drop": {"type": "boolean"},
    },
    category="sales",
)
def show_batch(batch: str = "", start: int = 1, limit: int = 20, row: int = 0, values: dict | None = None, drop: bool = False) -> ToolResult:
    if not batch:
        items = batches.recent(10)
        if not items:
            return ToolResult("No batches yet.")
        return ToolResult("Recent batches:\n" + "\n".join(f"{b['id']} '{b['name']}': {b['rows']} rows, {b['done']} entered" for b in items))
    try:
        b = batches.get(batch)
    except KeyError:
        return ToolResult(f"There's no batch {batch}.", ok=False)
    if row:
        return ToolResult(batches.edit(b, row, values, drop))
    c = batches.counts(b)
    head = ", ".join(f"{k} {v}" for k, v in c.items() if v)
    return ToolResult(batches.preview(b, max(0, int(start or 1) - 1), max(1, min(int(limit or 20), 100))) + f"\nStatus: {head}.")


@tool(
    "scan_app_form",
    "Read the data-entry form that's open in front (the company's sales program, an ERP, a CRM page) through "
    "Windows UI Automation: every field with its label and id, numbered, and the buttons, with no screenshot. Pass "
    "the batch to get a suggested field -> column match. Then save_app_form.",
    {"batch": {"type": "string", "description": "Optional batch id to match its columns"}},
    category="sales",
    ui_thread=True,
)
def scan_app_form(batch: str = "") -> ToolResult:
    try:
        scan = appdrive.scan_form()
    except ValueError as e:
        return ToolResult(str(e), ok=False)
    cols = []
    if batch:
        try:
            cols = batches.get(batch)["columns"]
        except KeyError:
            pass
    if not scan["fields"]:
        return ToolResult("That window shows no fields I can read (some old apps hide them). Use teach_app instead: "
                          "the user enters one record while I watch.", ok=False)
    return ToolResult(appdrive.scan_text(scan, cols))


@tool(
    "save_app_form",
    "Save an entry template for the form you scanned: mapping {field number: column}, the button that saves a "
    "record (or save_keys like ['ctrl','s']), optionally the button that opens a blank record and the text the app "
    "shows after a save (e.g. 'Saved'). fill='uia' types without the mouse where the app allows it.",
    {
        "name": {"type": "string", "description": "e.g. 'SalesPro order'"},
        "mapping": {"type": "object", "description": "{\"1\": \"Customer\", \"2\": \"Product\"}"},
        "save_button": {"type": "string"},
        "save_keys": {"type": "array", "items": {"type": "string"}},
        "new_button": {"type": "string"},
        "success_text": {"type": "string"},
        "fill": {"type": "string", "enum": ["keys", "uia"]},
    },
    ["name", "mapping"],
    category="sales",
    mutates=True,
)
def save_app_form(name: str, mapping: dict, save_button: str = "", save_keys: list | None = None, new_button: str = "",
                  success_text: str = "", fill: str = "keys") -> ToolResult:
    try:
        p = appdrive.save_form(name, mapping, save_button, new_button, success_text, _list(save_keys), fill)
    except ValueError as e:
        return ToolResult(str(e), ok=False)
    how = f"saves with '{save_button}'" if save_button else (f"saves with {'+'.join(_list(save_keys))}" if save_keys else "does NOT press save (the user saves)")
    return ToolResult(f"Saved the entry template '{p['name']}' for {p['app']}: {', '.join(p['columns'])}; it {how}.",
                      ui={"type": "office_changed"})


@tool(
    "teach_app",
    "Show me once, for data entry: the user enters ONE record of a batch into their sales program by hand while Zuvo "
    "watches (Ctrl+Alt+R when done). Zuvo matches what they typed to the record's columns and learns the rest (menus, "
    "tabs, Save) as fixed steps. Use when scan_app_form can't read the form, or the entry needs several screens.",
    {"name": {"type": "string"}, "batch": {"type": "string"}, "row": {"type": "integer", "description": "Which row they enter (default 1)"}},
    ["name", "batch"],
    category="sales",
)
def teach_app(name: str, batch: str, row: int = 1) -> ToolResult:
    try:
        sample = appdrive.start_lesson(name, batch, int(row or 1))
    except (ValueError, KeyError) as e:
        return ToolResult(f"I couldn't start watching: {e}", ok=False)
    return ToolResult(
        f"Watching now. Ask the user to enter this record into the program the way they always do, save it, then press "
        f"Ctrl+Alt+R: {sample}. I'll learn the entry from that.", ui={"type": "recording_changed"})


def _confirm_enter(args: dict):
    try:
        b = batches.get(str(args.get("batch", "")))
    except KeyError:
        return None
    start = max(1, int(args.get("start_row") or 1))
    end = min(len(b["rows"]), int(args.get("end_row") or len(b["rows"])))
    n = sum(1 for i in range(start - 1, end) if b["status"][i] not in ("entered", "verified"))
    first = next((b["rows"][i] for i in range(start - 1, end) if b["status"][i] not in ("entered", "verified")), {})
    sample = " | ".join(f"{c}: {first.get(c, '')}" for c in b["columns"][:6])
    return autonomy.HardConfirm(f"Enter {n} record(s) from '{b['name']}' into {args.get('app')}? First one: {sample}")


@tool(
    "enter_batch",
    "Type a batch's records into the company's software with a saved entry template (no AI calls, seconds per "
    "record): each field is read back before Save, a mismatch or an error pop-up stops it, and rows already entered "
    "are never entered twice. One approval for the batch. Continue after a stop with start_row.",
    {
        "app": {"type": "string", "description": "The entry template's name"},
        "batch": {"type": "string"},
        "start_row": {"type": "integer"},
        "end_row": {"type": "integer"},
        "column_map": {"type": "object", "description": "Only if names differ: {template column: batch column}"},
    },
    ["app", "batch"],
    category="sales",
    ui_thread=True,
    confirm=_confirm_enter,
    mutates=True,
)
def enter_batch(app: str, batch: str, start_row: int = 1, end_row: int = 0, column_map: dict | None = None) -> ToolResult:
    try:
        res = appdrive.enter(app, batch, start_row, end_row, column_map=column_map)
    except (ValueError, KeyError) as e:
        return ToolResult(str(e), ok=False)
    return ToolResult(res["text"], ok=res["ok"], ui={"type": "office_changed"})


@tool(
    "list_entry_apps",
    "List the entry templates Zuvo knows (company programs it can type records into), or delete one (delete=name).",
    {"delete": {"type": "string"}},
    category="sales",
)
def list_entry_apps(delete: str = "") -> ToolResult:
    if delete:
        ok = appdrive.delete(delete)
        return ToolResult(f"Deleted '{delete}'." if ok else f"No template called '{delete}'.", ok=ok, ui={"type": "office_changed"})
    items = appdrive.public()
    if not items:
        return ToolResult("No entry templates yet. Open the program's entry form and say 'learn this form', or 'watch me enter one'.")
    return ToolResult("\n".join(f"{p['name']} ({p['app']}, {p['kind']}): {', '.join(p['columns'])}; {p['rows']} rows entered so far"
                                + (f"; last problem: {p['last_error']}" if p["last_error"] else "") for p in items))


@tool(
    "sales_report",
    "A sales report from a batch or a sheet in one call: Excel with the data (formatted, totals), a summary sheet "
    "by a column (customer, product, salesperson...) with live formulas and a chart, and optionally a PDF and/or Word "
    "summary. The headline numbers are computed in code; quote them as given.",
    {
        "source": {"type": "string", "description": "Batch id ('last'), or a sheet / CSV path"},
        "by": {"type": "string", "description": "Group by this column"},
        "sum": {"type": "array", "items": {"type": "string"}},
        "title": {"type": "string"},
        "excel": {"type": "string", "description": "Excel file name (default: the title)"},
        "pdf": {"type": "string", "description": "PDF summary file name (optional)"},
        "docx": {"type": "string", "description": "Word summary file name (optional)"},
    },
    ["source"],
    category="sales",
    mutates=True,
    parallel_safe=True,
)
def sales_report(source: str, by: str = "", sum: list | None = None, title: str = "", excel: str = "", pdf: str = "",  # noqa: A002
                 docx: str = "") -> ToolResult:
    try:
        res = report.build(source, by, [str(s) for s in _list(sum)], title, excel, pdf, docx)
    except (ValueError, KeyError) as e:
        return ToolResult(str(e), ok=False)
    top = "; ".join(" ".join(str(v) for v in g.values()) for g in res["groups"][:3])
    return ToolResult(f"{res['headline']} Top by {res['by']}: {top}. Saved: " + ", ".join(res["files"]))


def _job_confirm(args: dict):
    spec = _spec(args)
    why = playbooks.needs_approval(spec)
    return autonomy.HardConfirm(f"Run this sales job and {why}? Source: {spec.get('source')}") if why else None


def _spec(args: dict) -> dict:
    spec = dict(args.get("spec") or {}) if isinstance(args.get("spec"), dict) else {}
    for k in ("source", "fields", "enter_into", "crm", "crm_deals", "report", "documents", "email_to", "days", "hint"):
        if args.get(k) not in (None, "", [], {}):
            spec[k] = args[k]
    return spec


@tool(
    "run_sales_job",
    "Do a whole sales job in one call, in code: read the records (intake) -> type them into the company software "
    "(enter_into = an entry template) -> the CRM (crm = hubspot to add/update contacts there, crm_deals = true for a deal "
    "per order; or zoho|salesforce|pipedrive|odoo for an import file) -> Excel report (report: {by, sum, excel, pdf}) -> one document per customer "
    "(documents: {kind: invoice|quotation, per: column}) -> an Outlook DRAFT with the files (email_to; never sent). "
    "Any stage can be left out. save_as keeps it as a playbook the user can rerun with 'run <name>' (no AI).",
    {
        "source": {"type": "string"},
        "fields": {"type": "array", "items": {"type": "string"}},
        "enter_into": {"type": "string"},
        "crm": {"type": "string", "enum": ["hubspot", "zoho", "salesforce", "pipedrive", "odoo", "pipeline"]},
        "crm_deals": {"type": "boolean"},
        "report": {"type": "object"},
        "documents": {"type": "object"},
        "email_to": {"type": "string"},
        "days": {"type": "integer"},
        "hint": {"type": "string"},
        "save_as": {"type": "string", "description": "Save this job as a playbook with this name"},
    },
    ["source"],
    category="sales",
    ui_thread=True,
    confirm=_job_confirm,
    mutates=True,
)
def run_sales_job(source: str, fields: list | None = None, enter_into: str = "", report: dict | None = None,  # noqa: A002
                  documents: dict | None = None, email_to: str = "", days: int = 3, hint: str = "", save_as: str = "",
                  crm: str = "", crm_deals: bool = False) -> ToolResult:
    spec = _spec({"source": source, "fields": _list(fields), "enter_into": enter_into, "crm": crm, "crm_deals": crm_deals,
                  "report": report,
                  "documents": documents, "email_to": email_to, "days": days, "hint": hint})
    try:
        res = playbooks.run(spec)
    except (ValueError, KeyError) as e:
        return ToolResult(f"The job stopped: {e}", ok=False)
    text = res["text"]
    if save_as:
        try:
            playbooks.save(save_as, spec)
            text += f"\nSaved as the playbook '{save_as}': say 'run {save_as}' to repeat it."
        except ValueError as e:
            text += f"\nNot saved as a playbook: {e}"
    return ToolResult(text, ok=res["ok"], ui={"type": "office_changed"})


def _playbook_confirm(args: dict):
    p = playbooks.get(str(args.get("name", "")))
    if not p:
        return None
    why = playbooks.needs_approval(p["spec"])
    if p.get("preapproved"):
        return None  # approved once for its schedule (schedule_sales); every row is still read back before saving
    return autonomy.HardConfirm(f"Run the playbook '{p['name']}' and {why}?") if why else None


@tool(
    "run_playbook",
    "Run a saved sales playbook by name (the whole job, in code, no AI). With no name, lists the playbooks; "
    "delete=true removes one.",
    {"name": {"type": "string"}, "delete": {"type": "boolean"}},
    category="sales",
    ui_thread=True,
    confirm=_playbook_confirm,
    mutates=True,
)
def run_playbook(name: str = "", delete: bool = False) -> ToolResult:
    if not name:
        items = playbooks.public()
        return ToolResult("Playbooks: " + ("; ".join(f"{p['name']} (from {p['source']}, run {p['runs']}x)" for p in items) if items else "none yet."))
    if delete:
        ok = playbooks.delete(name)
        return ToolResult(f"Deleted the playbook '{name}'." if ok else f"No playbook '{name}'.", ok=ok, ui={"type": "office_changed"})
    p = playbooks.get(name)
    if not p:
        return ToolResult(f"There's no playbook called '{name}'.", ok=False)
    try:
        res = playbooks.run(p["spec"])
    except (ValueError, KeyError) as e:
        return ToolResult(f"The playbook '{p['name']}' stopped: {e}", ok=False)
    playbooks.mark_run(p["name"], res["log"][-1] if res["log"] else "")
    return ToolResult(f"Playbook '{p['name']}':\n" + res["text"], ok=res["ok"], ui={"type": "office_changed"})


@tool(
    "find_business_contacts",
    "Find the emails, phone numbers, WhatsApp and social pages that local businesses publish, as a BACKGROUND job "
    "with no browser window: the list comes from a Maps-style search (query, needs the Google Places key in Settings), "
    "or from businesses you pass ([{Business, Website, Phone, Address}], e.g. read off a Maps page already on screen), "
    "or a batch/sheet with a Website column. Each business's own site is read (home, contact, about); nothing is "
    "guessed; sites with a captcha or block are skipped and listed. The user is told when it finishes.",
    {
        "query": {"type": "string", "description": "e.g. 'furniture shops in DHA Lahore'"},
        "limit": {"type": "integer", "description": "How many businesses (default 20, max 60)"},
        "businesses": {"type": "array", "items": {"type": "object"}},
        "source": {"type": "string", "description": "A batch id or sheet with Business and Website columns"},
        "excel": {"type": "string", "description": "Also save the results to this Excel file"},
    },
    category="sales",
)
def find_business_contacts(query: str = "", limit: int = 20, businesses: list | None = None, source: str = "",
                           excel: str = "") -> ToolResult:
    items = [b for b in _list(businesses) if isinstance(b, dict)]
    limit = max(1, min(int(limit or 20), 60))
    if not items and source:
        try:
            _name, cols, rows = report.load(source)
            items = [dict(zip(cols, r)) for r in rows]
        except (ValueError, KeyError) as e:
            return ToolResult(f"I couldn't read that list: {e}", ok=False)
    if not items and query:
        try:
            items = contacts.places_search(query, limit)
        except Exception as e:  # noqa: BLE001
            return ToolResult(str(e), ok=False)
    if not items:
        return ToolResult("Give me a search (needs the Google Places key), the businesses, or a sheet with their websites.", ok=False)
    items = items[:limit]
    jid = contacts.start(items, query or "business contacts", excel)
    with_site = sum(1 for b in items if any(str(k).lower() in ("website", "url") and v for k, v in b.items()))
    return ToolResult(f"Started in the background (job {jid}): {len(items)} businesses, {with_site} with a website. "
                      "No browser window opens; I'll post the results when it's done. Tell the user they can keep working.")


@tool(
    "read_app",
    "Read the app window in front as text through UI Automation, with no screenshot: every field with its current "
    "value, labels, table cells and the buttons. Much cheaper than a screenshot; use it to read a sales program, a "
    "form you filled, or a record on screen.",
    {},
    category="sales",
    ui_thread=True,
)
def read_app() -> ToolResult:
    from .. import screentext, uia

    text = screentext.window_text()
    if not text:
        return ToolResult("That window shares no readable text (take a screenshot instead).", ok=False)
    return ToolResult(f"Window '{uia.foreground_title()}':\n{text}")


def _crm_confirm(args: dict):
    if str(args.get("crm", "hubspot")).lower() != "hubspot":
        return None
    try:
        b = batches.get(str(args.get("batch", "")))
    except KeyError:
        return None
    n = sum(1 for r in b["rows"] if not str(r.get("CRM", "")).startswith("hubspot "))
    return autonomy.HardConfirm(f"Add or update {n} record(s) from '{b['name']}' in HubSpot"
                                + (" with a deal for each order" if args.get("deals") else "") + "?")


@tool(
    "crm_push",
    "Put a batch (orders, leads, contacts the contact finder found) into the CRM in one call, no clicking: crm = "
    "hubspot adds or updates contacts by email (never duplicates; rows without email become companies; deals = true "
    "adds a deal per order). crm = zoho | salesforce | pipedrive | odoo writes an import-ready CSV with that CRM's "
    "column names. crm = pipeline puts every row into Zuvo's own deal pipeline as a lead with a follow-up date (good "
    "for leads the contact finder found). A CRM that is a desktop program: use enter_batch instead.",
    {"batch": {"type": "string"}, "crm": {"type": "string", "enum": ["hubspot", "zoho", "salesforce", "pipedrive", "odoo", "pipeline"]},
     "deals": {"type": "boolean"}},
    ["batch"],
    category="sales",
    confirm=_crm_confirm,
    mutates=True,
)
def crm_push(batch: str, crm: str = "hubspot", deals: bool = False) -> ToolResult:
    from ..sales import crm as crm_mod

    try:
        if crm.lower() == "pipeline":
            res = crm_mod.to_pipeline(batch)
        else:
            res = crm_mod.push_hubspot(batch, bool(deals)) if crm.lower() == "hubspot" else crm_mod.export(batch, crm)
    except (ValueError, KeyError) as e:
        return ToolResult(str(e), ok=False)
    return ToolResult(res["text"], ok=not res.get("failed"), ui={"type": "office_changed"})


# ------------------------------------------------------------------ the sales book: small and big sales (sales/book.py)


def _money(v) -> str:
    from ..office import business

    return business.money(v)


@tool(
    "sales_book",
    "The sales book, computed in code. Every invoice, receipt, order confirmation and quotation Zuvo makes is in it "
    "automatically. action: briefing (today's sales, money owed, overdue invoices, follow-ups due, pipeline: use this "
    "for 'how are sales', 'who owes me', 'what should I do today'), summary (period: today|week|month|last month|year), "
    "overdue (unpaid invoices past due, with the customer's email, so you can write each a personal reminder and save "
    "it as a draft with outlook_email action=draft), list (kind, status open|part|paid, customer), excel (the whole "
    "book as a workbook).",
    {"action": {"type": "string", "enum": ["briefing", "summary", "overdue", "list", "excel"]},
     "period": {"type": "string"}, "kind": {"type": "string"}, "status": {"type": "string"}, "customer": {"type": "string"}},
    ["action"],
    category="sales",
)
def sales_book(action: str = "briefing", period: str = "month", kind: str = "", status: str = "", customer: str = "") -> ToolResult:
    if action == "briefing":
        return ToolResult(book.briefing())
    if action == "summary":
        s = book.summary(period or "month")
        top = "; ".join(f"{c} {_money(v)}" for c, v in s["top"]) or "none"
        return ToolResult(f"{s['from']} to {s['to']}: {s['sales']} sale(s), {_money(s['total'])} sold, {_money(s['paid'])} paid. "
                          f"Owed to you overall: {_money(s['owed_all'])} ({s['overdue']} overdue). Top customers: {top}. "
                          f"Quotations: {s['quotes']} sent, {s['quotes_won']} won.")
    if action == "overdue":
        od = book.overdue()
        if not od:
            return ToolResult("No overdue invoices.")
        lines = [f"- {d['number']} | {d['customer']} | {d['email'] or 'no email saved'} | owes {_money(d['owed'])} of "
                 f"{_money(d['total'])} | due {d['due']} ({d['days_late']} days late)" for d in od]
        return ToolResult(f"{len(od)} overdue invoice(s):\n" + "\n".join(lines)
                          + "\nFor reminders: one short, polite, personal email each (their name, the invoice number, the "
                            "amount, the due date, how to pay), saved as drafts; send only if the user says so.")
    if action == "excel":
        try:
            res = book.excel()
        except Exception as e:  # noqa: BLE001
            return ToolResult(f"Couldn't build the workbook: {e}", ok=False)
        return ToolResult(f"Saved the sales book ({res['rows']} rows): {res['path']}")
    items = book.docs(kind=kind, status=status, customer=customer)
    if not items:
        return ToolResult("Nothing in the sales book matches.")
    return ToolResult("\n".join(f"- {d['number']} {d['kind']} | {d['customer']} | {d['date']} | {_money(d['total'])} | "
                                 f"paid {_money(d['paid'])} | {d['status']}" for d in items[-40:]))


@tool(
    "record_payment",
    "Record money received: ref = an invoice number (INV-0007) or a customer name (pays their oldest unpaid invoices "
    "first). amount empty = paid in full. Only when the user says they were paid.",
    {"ref": {"type": "string"}, "amount": {"type": "number"}, "date": {"type": "string"}, "note": {"type": "string"}},
    ["ref"],
    category="sales",
    mutates=True,
)
def record_payment(ref: str, amount: float | None = None, date: str = "", note: str = "") -> ToolResult:
    try:
        res = book.payment(ref, amount, date, note)
    except ValueError as e:
        return ToolResult(str(e), ok=False)
    done = "; ".join(f"{n}: {_money(a)} ({s})" for n, a, s in res["applied"])
    extra = f" {_money(res['extra'])} was more than they owed." if float(res["extra"]) > 0 else ""
    return ToolResult(f"Recorded: {done}.{extra}", ui={"type": "office_changed"})


@tool(
    "deal",
    "Big sales: the deal pipeline (lead -> contacted -> meeting -> quoted -> negotiating -> won / lost). action: add "
    "(customer, name, value, stage, email, contact, next_date, next_step), update (customer or deal id: stage, value, "
    "next_date, next_step, note), list (stage), due (follow-ups due today or late, with what to do), pipeline (value per "
    "stage, likely value, win rate). A quotation Zuvo makes moves its customer's deal to quoted with a follow-up in 5 "
    "days; an invoice marks it won. Always set a next step and date when a deal moves.",
    {"action": {"type": "string", "enum": ["add", "update", "list", "due", "pipeline"]},
     "customer": {"type": "string"}, "name": {"type": "string"}, "value": {"type": "number"},
     "stage": {"type": "string", "enum": book.STAGES}, "email": {"type": "string"}, "contact": {"type": "string"},
     "next_date": {"type": "string"}, "next_step": {"type": "string"}, "note": {"type": "string"}},
    ["action"],
    category="sales",
    mutates=True,
)
def deal(action: str, customer: str = "", name: str = "", value: float | None = None, stage: str = "", email: str = "",
         contact: str = "", next_date: str = "", next_step: str = "", note: str = "") -> ToolResult:
    try:
        if action == "add":
            d = book.deal_add(customer, name, value or 0, stage or "lead", email, contact, next_date, next_step)
            return ToolResult(f"Deal {d['id']} for {d['customer']} at {d['stage']} ({_money(d['value'])})"
                              + (f"; next: {d['next_step']} on {d['next_date']}" if d["next_date"] else "; no follow-up date set") + ".",
                              ui={"type": "office_changed"})
        if action == "update":
            d = book.deal_update(customer or name, stage, value, next_date, next_step, note, email, contact)
            return ToolResult(f"{d['customer']}: {d['stage']}, {_money(d['value'])}"
                              + (f"; next: {d['next_step']} on {d['next_date']}" if d.get("next_date") else "") + ".",
                              ui={"type": "office_changed"})
    except ValueError as e:
        return ToolResult(str(e), ok=False)
    if action == "due":
        due = book.due_followups()
        if not due:
            return ToolResult("No follow-ups due.")
        return ToolResult("\n".join(
            f"- {d['customer']} ({d['id']}, {d['stage']}, {_money(d['value'])}) {d.get('email') or 'no email saved'}: "
            f"{d.get('next_step') or 'check in'}" + (f", {d['days_late']} days late" if d["days_late"] else "")
            + (f". Last note: {d['notes'][-1]['text'][:160]}" if d["notes"] else "") for d in due)
            + "\nWrite each a personal follow-up (what was sent, one useful point, one question) as a draft; then set "
              "the next step and date with deal update.")
    if action == "pipeline":
        p = book.pipeline()
        parts = "; ".join(f"{s} {v['count']} ({_money(v['value'])})" for s, v in p["stages"].items() if v["count"])
        return ToolResult(f"Pipeline: {parts or 'empty'}. Open {_money(p['open_value'])}, likely {_money(p['weighted'])}"
                          + (f", win rate {p['win_rate']}%." if p["win_rate"] is not None else "."))
    items = book.deals(stage=stage, open_only=not stage)
    if not items:
        return ToolResult("No deals" + (f" at {stage}" if stage else " open") + ".")
    return ToolResult("\n".join(f"- {d['id']} {d['customer']} | {d['name']} | {d['stage']} | {_money(d['value'])} | "
                                 f"next {d.get('next_date') or '-'} {d.get('next_step') or ''}" for d in items[:60]))


def _schedule_confirm(args: dict):
    what = str(args.get("what", "")).strip()
    p = playbooks.get(what)
    if not p:
        return None
    why = playbooks.needs_approval(p["spec"])
    if not why:
        return None
    return autonomy.HardConfirm(
        f"Let '{p['name']}' run by itself {args.get('days') or 'daily'} at {args.get('at')} and {why} without asking "
        "each time? Every record is still read back before saving, and emails stay drafts.")


@tool(
    "schedule_sales",
    "Make a sales job run by itself: what = a saved playbook's name, or 'briefing' (the morning sales briefing). at = "
    "'HH:MM' (24h), days = daily | weekdays | weekends | 'mon,wed'. A playbook that types into company software or "
    "the CRM asks the user once now, then runs on its schedule without asking. off = true stops it.",
    {"what": {"type": "string"}, "at": {"type": "string"}, "days": {"type": "string"}, "off": {"type": "boolean"}},
    ["what"],
    category="sales",
    confirm=_schedule_confirm,
    mutates=True,
)
def schedule_sales(what: str, at: str = "09:00", days: str = "weekdays", off: bool = False) -> ToolResult:
    from .. import routines

    briefing = what.strip().lower() in ("briefing", "sales briefing", "morning briefing")
    name = "sales briefing" if briefing else f"sales job: {what.strip()}"
    if off:
        routines.delete(name)
        if not briefing and playbooks.get(what):
            playbooks.preapprove(what, False)
        return ToolResult(f"Stopped '{name}'.")
    if not briefing and not playbooks.get(what):
        return ToolResult(f"There's no playbook called '{what}'. Run the job once with save_as first.", ok=False)
    action = ("Give me my sales briefing (sales_book briefing) and list today's follow-ups and overdue invoices."
              if briefing else f"run {what.strip()}")
    try:
        r = routines.create(name, "time", {"at": at, "days": days}, action, True)
    except ValueError as e:
        return ToolResult(str(e), ok=False)
    if not briefing:
        playbooks.preapprove(what, True)
    return ToolResult(f"Scheduled: {routines.describe_trigger(r)} -> {action}", ui={"type": "routines_changed"})
