"""
Sales jobs end to end, and saved playbooks that repeat them with no AI (OFFICE-SALES.md).

A job is one spec, filled in once by the model (or by you in Settings), then run in code stage by stage:

    {"source": "outlook:subject:order", "days": 1,          # 1. intake: email / PDF / sheet / folder / pasted text
     "fields": ["Customer", "Product", "Qty", "Price"],      #    the columns you want
     "enter_into": "SalesPro order",                         # 2. type every record into the company software
     "report": {"by": "Customer", "sum": ["Amount"], "excel": "Orders {date}", "pdf": "Orders summary {date}"},
     "documents": {"kind": "invoice", "per": "Customer"},    # 3. one invoice / quotation per customer (PDF)
     "email_to": "manager@company.com"}                      # 4. an Outlook DRAFT with the files (never sent)

Saved as a playbook ("save this as daily orders"), "run daily orders" replays the whole job with no model call:
playbooks.route() hands the agent a one-step plan before the model is asked anything.
"""

from __future__ import annotations

import datetime as dt
import json
import logging
import re
import threading
from pathlib import Path

from .. import config
from ..office import fill_name
from . import batches, intake

logger = logging.getLogger(__name__)
_lock = threading.Lock()
STAGES = ("intake", "enter", "report", "documents", "email")


def _path() -> Path:
    d = config.DATA_DIR / "sales"
    d.mkdir(parents=True, exist_ok=True)
    return d / "playbooks.json"


def _load() -> dict:
    try:
        data = json.loads(_path().read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def save(name: str, spec: dict) -> dict:
    name = re.sub(r"\s+", " ", (name or "").strip())[:50]
    if not name:
        raise ValueError("Give the playbook a name, like 'daily orders'.")
    clean = {k: v for k, v in (spec or {}).items() if k in ("source", "days", "fields", "hint", "enter_into", "report",
                                                           "documents", "email_to", "column_map", "batch_name", "crm", "crm_deals")}
    if not clean.get("source"):
        raise ValueError("A playbook needs a source (outlook:..., gmail:..., a file or a folder).")
    with _lock:
        data = _load()
        data[name.lower()] = {"name": name, "spec": clean, "runs": data.get(name.lower(), {}).get("runs", 0)}
        _path().write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    return data[name.lower()]


def delete(name: str) -> bool:
    with _lock:
        data = _load()
        if data.pop((name or "").strip().lower(), None) is None:
            return False
        _path().write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    return True


def get(name: str) -> dict | None:
    return _load().get((name or "").strip().lower())


def public() -> list[dict]:
    return [{"name": p["name"], "source": p["spec"].get("source", ""), "enter_into": p["spec"].get("enter_into", ""),
             "runs": p.get("runs", 0), "last": p.get("last", ""), "preapproved": bool(p.get("preapproved"))}
            for p in _load().values()]


_RUN = re.compile(r"^\s*(?:please\s+)?(?:run|do|start)\s+(?:the\s+|my\s+)?(.+?)(?:\s+playbook)?(?:\s+(?:now|again|today))?\s*[.!]?\s*$", re.I)


def route(text: str) -> dict | None:
    """'run daily orders' -> a one-step plan for the agent (no model call), when such a playbook exists."""
    m = _RUN.match(text or "")
    if not m:
        return None
    p = get(m.group(1))
    if not p:
        return None
    return {"id": f"playbook:{p['name']}", "name": p["name"], "builtin": True, "status": "ok",
            "steps": [{"tool": "run_playbook", "args": {"name": p["name"]}}]}


def preapprove(name: str, on: bool = True) -> dict:
    """The user approved, once, that this job may run on its schedule without asking each time (schedule_sales).
    Changing the job (save again) clears it."""
    with _lock:
        data = _load()
        p = data.get((name or "").strip().lower())
        if not p:
            raise ValueError(f"There's no playbook called '{name}'.")
        p["preapproved"] = bool(on)
        _path().write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    return p


def mark_run(name: str, summary: str) -> None:
    with _lock:
        data = _load()
        p = data.get(name.lower())
        if p:
            p["runs"] = int(p.get("runs", 0)) + 1
            p["last"] = dt.datetime.now().strftime("%Y-%m-%d %H:%M") + " " + summary[:120]
            _path().write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")


def needs_approval(spec: dict) -> str:
    why = []
    if spec.get("enter_into"):
        why.append(f"enter the records into {spec['enter_into']}")
    if str(spec.get("crm", "")).lower() == "hubspot":
        why.append("add them to HubSpot")
    return " and ".join(why)


def run(spec: dict, driver=None) -> dict:
    """Run every stage the spec asks for. Stops at a stage that fails and says which."""
    log: list[str] = []
    files: list[str] = []
    ok = True
    res = intake.run(str(spec.get("source", "")), spec.get("fields") or [], spec.get("batch_name") or "",
                     str(spec.get("hint", "")), int(spec.get("days", 3) or 3))
    b = res["batch"]
    log.append(f"Read {len(b['rows'])} record(s) into batch {b['id']}" + (f" ({'; '.join(res['notes'])})" if res["notes"] else ""))
    if res["missing"]:
        log.append("Not found in the source: " + ", ".join(res["missing"]))
    if res["report"] and "no problems" not in res["report"].lower():
        log.append("Check: " + res["report"].splitlines()[0][:200])
    if spec.get("enter_into"):
        from . import appdrive

        got = appdrive.enter(spec["enter_into"], b["id"], driver=driver, column_map=spec.get("column_map") or None)
        log.append(got["text"])
        if not got["ok"]:
            ok = False
    if ok and spec.get("crm"):
        from . import crm

        try:
            target = str(spec["crm"]).lower()
            if target == "pipeline":
                got = crm.to_pipeline(b["id"])
            else:
                got = crm.push_hubspot(b["id"], bool(spec.get("crm_deals"))) if target == "hubspot" else crm.export(b["id"], target)
            log.append(got["text"])
            if got.get("path"):
                files.append(got["path"])
        except ValueError as e:
            log.append(f"CRM step not done: {e}")
            ok = False
    if ok and spec.get("report"):
        from . import report

        r = spec["report"] if isinstance(spec["report"], dict) else {}
        values = {"date": dt.date.today().isoformat()}
        got = report.build(b["id"], r.get("by", ""), r.get("sum") or [], r.get("title", ""),
                           fill_name(r.get("excel", "") or f"{b['name']} {{date}}", values),
                           fill_name(r["pdf"], values) if r.get("pdf") else "", fill_name(r["docx"], values) if r.get("docx") else "")
        files += got["files"]
        log.append("Report: " + got["headline"])
    if ok and spec.get("documents"):
        files_docs, line = documents(b, spec["documents"])
        files += files_docs
        log.append(line)
    if ok and spec.get("email_to"):
        from ..office import com

        body = "Hi,\n\n" + "\n".join(f"- {x}" for x in log) + "\n\nThe files are attached.\n"
        err = com.outlook_draft(str(spec["email_to"]), f"{b['name']} {dt.date.today():%d %b %Y}", body, files)
        log.append(f"Saved an Outlook draft to {spec['email_to']} with {len(files)} file(s) (not sent)." if not err else f"Email draft not made: {err}")
    return {"ok": ok, "batch": b["id"], "files": files, "log": log, "text": "\n".join(log)}


def documents(b: dict, spec: dict) -> tuple[list[str], str]:
    """One sales document per group of rows (per Customer by default): item lines from Product/Qty/Price columns."""
    from .. import dataentry
    from ..office import sales_docs

    kind = str(spec.get("kind") or "invoice")
    cols = b["columns"]
    canon = {c: dataentry._canon(c) for c in cols}

    def col(*names):
        for c in cols:
            if canon[c] in names or c.lower() in names:
                return c
        for c in cols:
            if any(n in c.lower() for n in names):
                return c
        return None

    per = spec.get("per") or col("customer", "client", "company", "name") or cols[0]
    item = col("product", "item", "description", "sku")
    qty = col("qty", "quantity", "units", "pcs")
    price = col("price", "unit price", "rate", "unit_price")
    amount = col("amount", "total", "value")
    if not item:
        raise ValueError("I need a Product (or Item / Description) column to make documents.")
    groups: dict[str, list[dict]] = {}
    for r, st in zip(b["rows"], b["status"]):
        if st in ("failed", "skipped"):
            continue
        groups.setdefault(r.get(per, "") or "customer", []).append(r)
    made: list[str] = []
    total = 0.0
    for customer, rows in groups.items():
        items = []
        for r in rows:
            q = r.get(qty, "1") if qty else "1"
            p = r.get(price, "") if price else ""
            if not p and amount:
                from ..office import to_number

                a, qn = to_number(r.get(amount, "")), to_number(q) or 1
                p = str((a or 0) / qn)
            items.append({"description": r.get(item, ""), "qty": q or "1", "unit_price": p or "0"})
        got = sales_docs.make(kind, {"name": customer}, items, formats=spec.get("formats") or ["pdf"])
        made += got["files"]
        total += got["total"]
    return made, f"Made {len(groups)} {kind}(s), {len(made)} file(s), together {total:,.2f}."
