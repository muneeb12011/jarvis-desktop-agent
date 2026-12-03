"""
CRM step for sales jobs (OFFICE-SALES.md, "CRM").

A batch (orders, leads, contacts found by the contact finder) goes into the CRM in one go:

- HubSpot (connected under Settings > Connections): contacts are upserted by email in groups of 100, so running it
  twice never makes duplicates; rows with no email become companies; with deals=True each row with an amount or a
  product also gets a deal linked to its contact. Every row gets a "CRM" note with the id or the reason it failed.
- Any other CRM (Zoho, Salesforce, Pipedrive, Odoo, a custom one): export() writes an import-ready CSV with that
  CRM's own column names, and a CRM that is a desktop program is filled with enter_batch like any other program.

No AI per row: columns are matched in code.
"""

from __future__ import annotations

import csv
import re
from pathlib import Path

from . import batches

# Our field -> the words a column might use.
_FIELDS: dict[str, tuple[str, ...]] = {
    "email": ("email", "e-mail", "mail", "email address"),
    "firstname": ("first name", "firstname", "given name"),
    "lastname": ("last name", "lastname", "surname", "family name"),
    "name": ("name", "full name", "contact", "contact name", "customer name", "person"),
    "company": ("company", "business", "business name", "customer", "client", "organisation", "organization", "shop"),
    "phone": ("phone", "phone number", "mobile", "cell", "telephone", "tel", "whatsapp", "phones"),
    "website": ("website", "site", "url", "web", "domain"),
    "jobtitle": ("job title", "title", "position", "role", "designation"),
    "city": ("city", "town"),
    "address": ("address", "street"),
    "amount": ("amount", "total", "value", "deal value", "price total", "grand total"),
    "product": ("product", "item", "service", "deal", "deal name"),
}

# Column names other CRMs expect in their import files.
EXPORT_HEADERS: dict[str, dict[str, str]] = {
    "hubspot": {"firstname": "First Name", "lastname": "Last Name", "email": "Email", "company": "Company Name",
                "phone": "Phone Number", "website": "Website URL", "jobtitle": "Job Title", "city": "City",
                "address": "Street Address"},
    "zoho": {"firstname": "First Name", "lastname": "Last Name", "email": "Email", "company": "Company",
             "phone": "Phone", "website": "Website", "jobtitle": "Designation", "city": "City", "address": "Street"},
    "salesforce": {"firstname": "First Name", "lastname": "Last Name", "email": "Email", "company": "Company",
                   "phone": "Phone", "website": "Website", "jobtitle": "Title", "city": "City", "address": "Street"},
    "pipedrive": {"name": "Person - Name", "email": "Person - Email", "company": "Organization - Name",
                  "phone": "Person - Phone", "jobtitle": "Person - Job title", "address": "Organization - Address",
                  "product": "Deal - Title", "amount": "Deal - Value"},
    "odoo": {"name": "Contact Name", "email": "Email", "company": "Company Name", "phone": "Phone",
             "website": "Website", "jobtitle": "Job Position", "city": "City", "address": "Street",
             "product": "Opportunity", "amount": "Expected Revenue"},
}

_EMAIL = re.compile(r"[\w.+'-]+@[\w-]+(\.[\w-]+)+")


def _norm(s: str) -> str:
    return re.sub(r"[^a-z0-9]", "", (s or "").lower())


def match(columns: list[str]) -> dict[str, str]:
    """Our field -> the batch column that holds it (exact names first, then a column that contains the word)."""
    out: dict[str, str] = {}
    used: set[str] = set()
    for exact in (True, False):
        for field, words in _FIELDS.items():
            if field in out:
                continue
            for c in columns:
                if c in used:
                    continue
                n = _norm(c)
                hit = any(n == _norm(w) for w in words) if exact else any(len(_norm(w)) > 3 and _norm(w) in n for w in words)
                if hit:
                    out[field] = c
                    used.add(c)
                    break
    return out


def record(row: dict, cols: dict[str, str]) -> dict[str, str]:
    """One row as CRM fields: names split, the first email/phone taken from lists, numbers cleaned."""
    r = {f: str(row.get(c, "") or "").strip() for f, c in cols.items()}
    m = _EMAIL.search(r.get("email", ""))
    r["email"] = m.group(0).lower() if m else ""
    if r.get("phone"):
        r["phone"] = re.split(r"[;,|/]", r["phone"])[0].strip()
    if r.get("name") and not (r.get("firstname") or r.get("lastname")):
        parts = r["name"].split()
        if len(parts) > 1 and not r.get("company") == r["name"]:
            r["firstname"], r["lastname"] = parts[0], " ".join(parts[1:])
        elif parts:
            r["firstname"] = parts[0]
    if r.get("amount"):
        try:
            r["amount"] = str(dataentry_number(r["amount"]))
        except ValueError:
            r["amount"] = ""
    return {k: v for k, v in r.items() if v}


def dataentry_number(text: str) -> float:
    s = re.sub(r"[^\d.\-]", "", str(text).replace(",", ""))
    if not s or s in ("-", "."):
        raise ValueError(text)
    return float(s)


def _hubspot():
    from .. import connectors

    conn = connectors.CONNECTORS.get("hubspot")
    if conn is None or not conn.connected():
        raise ValueError("HubSpot isn't connected. Connect it in Settings > Connections (a private app token), "
                         "or export the batch for your CRM with crm_push(crm='zoho'/'salesforce'/'pipedrive'/'odoo').")
    return conn


def _props(r: dict) -> dict:
    keep = ("email", "firstname", "lastname", "company", "phone", "website", "jobtitle", "city", "address")
    return {k: r[k] for k in keep if r.get(k)}


def push_hubspot(bid: str, deals: bool = False, api=None) -> dict:
    """Upsert a batch into HubSpot. Returns {added, companies, deals, failed, text}."""
    b = batches.get(bid)
    cols = match(b["columns"])
    if not cols.get("email") and not cols.get("company") and not cols.get("name"):
        raise ValueError(f"Batch {b['id']} has no email, name or company column, so there is nothing to put in a CRM. "
                         f"Its columns: {', '.join(b['columns'])}")
    api = api or _hubspot().api
    if "CRM" not in b["columns"]:
        b["columns"].append("CRM")
    with_email: list[tuple[int, dict]] = []
    companies: list[tuple[int, dict]] = []
    for i, row in enumerate(b["rows"]):
        if str(row.get("CRM", "")).startswith("hubspot "):
            continue  # already in
        r = record(row, cols)
        if r.get("email"):
            with_email.append((i, r))
        elif r.get("company"):
            companies.append((i, r))
        else:
            row["CRM"] = "skipped: no email or company"
    added = made_companies = made_deals = failed = 0
    for start in range(0, len(with_email), 100):
        chunk = with_email[start:start + 100]
        body = {"inputs": [{"idProperty": "email", "id": r["email"], "properties": _props(r)} for _, r in chunk]}
        try:
            res = api.post("crm/v3/objects/contacts/batch/upsert", body)
        except Exception as e:  # noqa: BLE001 - one bad group shouldn't lose the rest
            for i, _ in chunk:
                b["rows"][i]["CRM"] = f"failed: {str(e)[:120]}"
            failed += len(chunk)
            continue
        ids = {str((x.get("properties") or {}).get("email", "")).lower(): x.get("id") for x in res.get("results", [])}
        for i, r in chunk:
            cid = ids.get(r["email"])
            if cid:
                b["rows"][i]["CRM"] = f"hubspot contact {cid}"
                added += 1
                if deals and (r.get("amount") or r.get("product")):
                    try:
                        d = api.post("crm/v3/objects/deals", {
                            "properties": {k: v for k, v in {
                                "dealname": (r.get("product") or "Order") + (f" - {r.get('company') or r.get('firstname', '')}"),
                                "amount": r.get("amount", ""), "pipeline": "default", "dealstage": "appointmentscheduled",
                            }.items() if v},
                            "associations": [{"to": {"id": cid}, "types": [
                                {"associationCategory": "HUBSPOT_DEFINED", "associationTypeId": 3}]}],
                        })
                        b["rows"][i]["CRM"] += f", deal {d.get('id')}"
                        made_deals += 1
                    except Exception as e:  # noqa: BLE001
                        b["rows"][i]["CRM"] += f", deal failed: {str(e)[:80]}"
            else:
                b["rows"][i]["CRM"] = "failed: HubSpot didn't return this contact"
                failed += 1
    for i, r in companies:
        domain = re.sub(r"^https?://(www\.)?", "", r.get("website", "")).split("/")[0]
        props = {k: v for k, v in {"name": r["company"], "domain": domain, "phone": r.get("phone", ""),
                                   "city": r.get("city", ""), "address": r.get("address", "")}.items() if v}
        try:
            res = api.post("crm/v3/objects/companies", {"properties": props})
            b["rows"][i]["CRM"] = f"hubspot company {res.get('id')}"
            made_companies += 1
        except Exception as e:  # noqa: BLE001
            b["rows"][i]["CRM"] = f"failed: {str(e)[:120]}"
            failed += 1
    batches.save(b)
    text = (f"HubSpot: {added} contact(s) added or updated" + (f", {made_companies} compan(ies)" if made_companies else "")
            + (f", {made_deals} deal(s)" if made_deals else "") + (f"; {failed} failed (see the CRM column of batch {b['id']})" if failed else "")
            + ".")
    return {"added": added, "companies": made_companies, "deals": made_deals, "failed": failed, "text": text, "batch": b["id"]}


def export(bid: str, crm: str, out: str = "") -> dict:
    """An import-ready CSV for another CRM. Returns {path, rows, text}."""
    crm = (crm or "").lower().strip()
    heads = EXPORT_HEADERS.get(crm)
    if not heads:
        raise ValueError(f"I know the import columns for: {', '.join(EXPORT_HEADERS)}. For another CRM, use excel_build "
                         "with the columns it asks for.")
    b = batches.get(bid)
    cols = match(b["columns"])
    from ..office import out_path

    path = Path(out_path(out or f"{b['name']} for {crm}", ".csv"))
    path.parent.mkdir(parents=True, exist_ok=True)
    fields = [f for f in heads if f in cols or (f in ("firstname", "lastname") and "name" in cols)]
    n = 0
    with path.open("w", newline="", encoding="utf-8-sig") as fh:
        w = csv.writer(fh)
        w.writerow([heads[f] for f in fields])
        for row in b["rows"]:
            r = record(row, cols)
            if not any(r.get(f) for f in fields):
                continue
            w.writerow([r.get(f, "") for f in fields])
            n += 1
    return {"path": str(path), "rows": n,
            "text": f"Wrote {n} row(s) for {crm.title()} to {path}. Import it in {crm.title()} (its Import contacts/leads page)."}


def to_pipeline(bid: str, stage: str = "lead", next_days: int = 2) -> dict:
    """Every row of a batch as a deal in Zuvo's own pipeline (sales/book.py), with a first follow-up date. Customers
    who already have an open deal are skipped."""
    import datetime as dt

    from . import book

    b = batches.get(bid)
    cols = match(b["columns"])
    if not cols.get("company") and not cols.get("name"):
        raise ValueError(f"Batch {b['id']} has no company or name column. Its columns: {', '.join(b['columns'])}")
    nxt = (dt.date.today() + dt.timedelta(days=max(0, int(next_days)))).isoformat()
    added = skipped = 0
    for row in b["rows"]:
        r = record(row, cols)
        who = r.get("company") or " ".join(x for x in (r.get("firstname"), r.get("lastname")) if x)
        if not who:
            continue
        try:
            book.deal_add(who, "", r.get("amount") or 0, stage, r.get("email", ""),
                          " ".join(x for x in (r.get("firstname"), r.get("lastname")) if x and who != r.get("firstname")),
                          nxt, "first contact" if stage == "lead" else "follow up", source=f"batch {b['id']}")
            added += 1
        except ValueError:
            skipped += 1
    return {"added": added, "skipped": skipped, "failed": 0,
            "text": f"Added {added} deal(s) to the pipeline at {stage}, first follow-up {nxt}"
                    + (f"; {skipped} already had an open deal" if skipped else "") + "."}
