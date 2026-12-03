"""
The sales book (OFFICE-SALES.md, "Small and big sales"): what was sold, what is owed, and every deal in progress.

Small sales (a shop, a quick order): each invoice, receipt or order confirmation Zuvo makes is written here
automatically with its total and due date. Payments are recorded against it, so "who owes me?" and "what did we sell
this month?" are answered in code, and overdue invoices come with what's needed to write a personal reminder.

Big sales (B2B, long cycles): deals move through stages (lead -> contacted -> meeting -> quoted -> negotiating ->
won / lost) with a next step and a follow-up date. A quotation Zuvo makes opens or updates the customer's deal at
"quoted"; an invoice for that customer marks it won. briefing() is the morning summary: sales, money owed, follow-ups
due today, quotes with no answer.

Stored in DATA_DIR/sales/book.json. No AI here: every number is computed in code.
"""

from __future__ import annotations

import datetime as dt
import json
import re
import threading
import time
import uuid
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path

from .. import config

STAGES = ["lead", "contacted", "meeting", "quoted", "negotiating", "won", "lost"]
OPEN_STAGES = STAGES[:5]
# How likely a deal at each stage is to close (for the weighted pipeline value).
STAGE_ODDS = {"lead": 0.1, "contacted": 0.2, "meeting": 0.35, "quoted": 0.5, "negotiating": 0.7, "won": 1.0, "lost": 0.0}
QUOTE_NUDGE_DAYS = 5  # a quotation with no answer gets a follow-up after this many days
_lock = threading.RLock()


def _path() -> Path:
    d = Path(config.DATA_DIR) / "sales"
    d.mkdir(parents=True, exist_ok=True)
    return d / "book.json"


def _load() -> dict:
    try:
        data = json.loads(_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        data = {}
    data.setdefault("docs", {})
    data.setdefault("deals", {})
    return data


def _save(data: dict) -> None:
    tmp = _path().with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(_path())


def _d(v) -> Decimal:
    return Decimal(str(v or 0)).quantize(Decimal("0.01"), ROUND_HALF_UP)


def _today() -> dt.date:
    return dt.date.today()


def _date(v, default: dt.date | None = None) -> dt.date | None:
    if isinstance(v, dt.date):
        return v
    if not v:
        return default
    from ..office import to_date

    return to_date(str(v)) or default


def _key(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", (name or "").lower()).strip()


def terms_days(terms: str, default: int = 30) -> int:
    """'Net 15', '30 days', 'due on receipt' -> days to pay."""
    t = (terms or "").lower()
    if re.search(r"on receipt|immediate|cash", t):
        return 0
    m = re.search(r"(\d{1,3})", t)
    return int(m.group(1)) if m else default


# ------------------------------------------------------------------ documents (the ledger)


def record_doc(res: dict, customer, *, date: str = "", due: str = "", email: str = "", paid: bool | None = None) -> dict:
    """Write a made sales document into the book (called by sales_docs.make). Returns the entry."""
    from ..office import business

    kind = res.get("kind", "Invoice")
    day = _date(date, _today())
    cust = res.get("customer") or "customer"
    if isinstance(customer, dict) and not email:
        email = str(customer.get("email", "") or "")
    total = _d(res.get("total"))
    if kind == "Invoice":
        due_d = _date(due) or day + dt.timedelta(days=terms_days(business.profile().get("payment_terms", "")))
    else:
        due_d = None
    is_paid = (kind == "Receipt") if paid is None else bool(paid)
    entry = {
        "number": res.get("number", ""), "kind": kind, "customer": cust, "email": email, "date": day.isoformat(),
        "due": due_d.isoformat() if due_d else "", "total": str(total), "paid": str(total if is_paid else Decimal(0)),
        "status": "paid" if is_paid else ("open" if kind == "Invoice" else kind.lower()),
        "files": list(res.get("files") or []), "payments": [], "created": time.time(),
    }
    with _lock:
        data = _load()
        data["docs"][entry["number"] or uuid.uuid4().hex[:8]] = entry
        if kind == "Quotation":
            _quote_to_deal(data, entry)
        elif kind in ("Invoice", "Receipt", "Order confirmation"):
            _sale_wins_deal(data, entry)
        _save(data)
    return entry


def _find_deal(data: dict, customer: str) -> dict | None:
    k = _key(customer)
    for d in data["deals"].values():
        if d["stage"] in OPEN_STAGES and (_key(d["customer"]) == k or (k and k in _key(d["customer"]))):
            return d
    return None


def _quote_to_deal(data: dict, q: dict) -> None:
    deal = _find_deal(data, q["customer"])
    nxt = (_date(q["date"], _today()) + dt.timedelta(days=QUOTE_NUDGE_DAYS)).isoformat()
    if deal is None:
        deal = _new_deal(q["customer"], f"Quote {q['number']}", q["total"], "quoted", email=q.get("email", ""))
        data["deals"][deal["id"]] = deal
    deal.update({"stage": "quoted", "value": q["total"], "quote": q["number"], "next_date": nxt,
                 "next_step": f"follow up on quotation {q['number']}", "updated": time.time()})
    deal["history"].append({"at": q["date"], "what": f"quotation {q['number']} sent ({q['total']})"})


def _sale_wins_deal(data: dict, s: dict) -> None:
    deal = _find_deal(data, s["customer"])
    if deal is None:
        return
    deal.update({"stage": "won", "value": s["total"], "next_date": "", "next_step": "", "updated": time.time()})
    deal["history"].append({"at": s["date"], "what": f"won: {s['kind'].lower()} {s['number']} ({s['total']})"})


def payment(ref: str, amount: float | str | None = None, date: str = "", note: str = "") -> dict:
    """Record a payment against an invoice number, or the oldest open invoices of a customer. amount None = in full."""
    with _lock:
        data = _load()
        docs = [d for d in data["docs"].values() if d["kind"] == "Invoice" and d["status"] in ("open", "part")]
        exact = [d for d in docs if d["number"].lower() == (ref or "").strip().lower()]
        targets = exact or sorted([d for d in docs if _key(ref) and _key(ref) in _key(d["customer"])], key=lambda d: d["date"])
        if not targets:
            raise ValueError(f"No unpaid invoice matches '{ref}'.")
        left = _d(amount) if amount not in (None, "") else sum((_d(d["total"]) - _d(d["paid"]) for d in targets), Decimal(0))
        if left <= 0:
            raise ValueError("The amount must be more than zero.")
        day = (_date(date, _today()) or _today()).isoformat()
        applied = []
        for d in targets:
            if left <= 0:
                break
            owed = _d(d["total"]) - _d(d["paid"])
            take = min(owed, left)
            d["paid"] = str(_d(d["paid"]) + take)
            d["payments"].append({"date": day, "amount": str(take), "note": note[:120]})
            d["status"] = "paid" if _d(d["paid"]) >= _d(d["total"]) else "part"
            left -= take
            applied.append((d["number"], take, d["status"]))
        _save(data)
    return {"applied": applied, "extra": str(left) if left > 0 else "0"}


def docs(kind: str = "", status: str = "", customer: str = "", since: str = "", until: str = "") -> list[dict]:
    s, u = _date(since), _date(until)
    out = []
    for d in _load()["docs"].values():
        if kind and d["kind"].lower() != kind.lower():
            continue
        if status and d["status"] != status:
            continue
        if customer and _key(customer) not in _key(d["customer"]):
            continue
        day = _date(d["date"])
        if (s and day and day < s) or (u and day and day > u):
            continue
        out.append(d)
    return sorted(out, key=lambda d: (d["date"], d["number"]))


def overdue(today: dt.date | None = None) -> list[dict]:
    today = today or _today()
    out = []
    for d in docs(kind="Invoice"):
        if d["status"] in ("open", "part") and d["due"] and _date(d["due"]) and _date(d["due"]) < today:
            out.append({**d, "owed": str(_d(d["total"]) - _d(d["paid"])), "days_late": (today - _date(d["due"])).days})
    return sorted(out, key=lambda d: -d["days_late"])


def period(name: str, today: dt.date | None = None) -> tuple[dt.date, dt.date]:
    t = today or _today()
    n = (name or "month").lower()
    if n in ("today", "day"):
        return t, t
    if n in ("yesterday",):
        return t - dt.timedelta(days=1), t - dt.timedelta(days=1)
    if n in ("week", "this week"):
        return t - dt.timedelta(days=t.weekday()), t
    if n in ("last month",):
        first = t.replace(day=1)
        last = first - dt.timedelta(days=1)
        return last.replace(day=1), last
    if n in ("year", "this year"):
        return t.replace(month=1, day=1), t
    return t.replace(day=1), t


def summary(name: str = "month", today: dt.date | None = None) -> dict:
    start, end = period(name, today)
    sold = [d for d in docs(since=start.isoformat(), until=end.isoformat()) if d["kind"] in ("Invoice", "Receipt")]
    total = sum((_d(d["total"]) for d in sold), Decimal(0))
    paid = sum((_d(d["paid"]) for d in sold), Decimal(0))
    by: dict[str, Decimal] = {}
    for d in sold:
        by[d["customer"]] = by.get(d["customer"], Decimal(0)) + _d(d["total"])
    owed_all = sum((_d(d["total"]) - _d(d["paid"]) for d in docs(kind="Invoice") if d["status"] in ("open", "part")), Decimal(0))
    quotes = [d for d in docs(kind="Quotation", since=start.isoformat(), until=end.isoformat())]
    won = [q for q in quotes if _quote_won(q)]
    return {
        "from": start.isoformat(), "to": end.isoformat(), "sales": len(sold), "total": str(total), "paid": str(paid),
        "owed_all": str(owed_all), "overdue": len(overdue(today)),
        "top": sorted(((c, str(v)) for c, v in by.items()), key=lambda x: -Decimal(x[1]))[:5],
        "quotes": len(quotes), "quotes_won": len(won),
    }


def _quote_won(q: dict) -> bool:
    for d in _load()["deals"].values():
        if d.get("quote") == q["number"] and d["stage"] == "won":
            return True
    return False


# ------------------------------------------------------------------ deals (the pipeline)


def _new_deal(customer: str, name: str, value, stage: str, email: str = "", contact: str = "", source: str = "") -> dict:
    return {"id": "D" + uuid.uuid4().hex[:6], "customer": customer.strip()[:120], "name": (name or customer)[:120],
            "contact": contact[:120], "email": email[:200], "value": str(_d(value)), "stage": stage,
            "next_date": "", "next_step": "", "notes": [], "history": [{"at": _today().isoformat(), "what": f"created at {stage}"}],
            "source": source[:200], "created": time.time(), "updated": time.time()}


def deal_add(customer: str, name: str = "", value=0, stage: str = "lead", email: str = "", contact: str = "",
             next_date: str = "", next_step: str = "", source: str = "") -> dict:
    if not (customer or "").strip():
        raise ValueError("A deal needs a customer.")
    stage = (stage or "lead").lower()
    if stage not in STAGES:
        raise ValueError(f"Stage must be one of: {', '.join(STAGES)}.")
    with _lock:
        data = _load()
        existing = _find_deal(data, customer)
        if existing and (not name or _key(name) == _key(existing["name"])):
            raise ValueError(f"{existing['customer']} already has an open deal ({existing['id']}, {existing['stage']}). Update it instead.")
        d = _new_deal(customer, name, value, stage, email, contact, source)
        nd = _date(next_date)
        d["next_date"], d["next_step"] = (nd.isoformat() if nd else ""), next_step[:200]
        data["deals"][d["id"]] = d
        _save(data)
    return d


def deal_get(ref: str) -> dict | None:
    data = _load()
    if ref in data["deals"]:
        return data["deals"][ref]
    return _find_deal(data, ref) or next((d for d in data["deals"].values() if _key(ref) and _key(ref) in _key(d["customer"])), None)


def deal_update(ref: str, stage: str = "", value=None, next_date: str = "", next_step: str = "", note: str = "",
                email: str = "", contact: str = "") -> dict:
    with _lock:
        data = _load()
        d = data["deals"].get(ref) or _find_deal(data, ref) or next(
            (x for x in data["deals"].values() if _key(ref) and _key(ref) in _key(x["customer"])), None)
        if d is None:
            raise ValueError(f"No deal matches '{ref}'.")
        today = _today().isoformat()
        if stage:
            stage = stage.lower()
            if stage not in STAGES:
                raise ValueError(f"Stage must be one of: {', '.join(STAGES)}.")
            if stage != d["stage"]:
                d["history"].append({"at": today, "what": f"{d['stage']} -> {stage}"})
                d["stage"] = stage
            if stage in ("won", "lost"):
                d["next_date"], d["next_step"] = "", ""
        if value not in (None, ""):
            d["value"] = str(_d(value))
        if next_date:
            nd = _date(next_date)
            if nd is None:
                raise ValueError(f"I can't read the date '{next_date}'.")
            d["next_date"] = nd.isoformat()
        if next_step:
            d["next_step"] = next_step[:200]
        if note:
            d["notes"].append({"at": today, "text": note[:500]})
        if email:
            d["email"] = email[:200]
        if contact:
            d["contact"] = contact[:120]
        d["updated"] = time.time()
        _save(data)
    return d


def deals(stage: str = "", open_only: bool = False) -> list[dict]:
    out = [d for d in _load()["deals"].values() if (not stage or d["stage"] == stage) and (not open_only or d["stage"] in OPEN_STAGES)]
    return sorted(out, key=lambda d: (STAGES.index(d["stage"]), d.get("next_date") or "9999"))


def due_followups(today: dt.date | None = None) -> list[dict]:
    today = today or _today()
    out = []
    for d in deals(open_only=True):
        nd = _date(d.get("next_date"))
        if nd and nd <= today:
            out.append({**d, "days_late": (today - nd).days})
    return out


def pipeline() -> dict:
    by: dict[str, dict] = {s: {"count": 0, "value": Decimal(0)} for s in STAGES}
    for d in _load()["deals"].values():
        by[d["stage"]]["count"] += 1
        by[d["stage"]]["value"] += _d(d["value"])
    weighted = sum((by[s]["value"] * Decimal(str(STAGE_ODDS[s])) for s in OPEN_STAGES), Decimal(0))
    closed = by["won"]["count"] + by["lost"]["count"]
    return {"stages": {s: {"count": v["count"], "value": str(v["value"])} for s, v in by.items()},
            "open_value": str(sum((by[s]["value"] for s in OPEN_STAGES), Decimal(0))),
            "weighted": str(weighted.quantize(Decimal("0.01"))),
            "win_rate": round(by["won"]["count"] / closed * 100) if closed else None}


# ------------------------------------------------------------------ the morning briefing


def briefing(today: dt.date | None = None) -> str:
    from ..office import business

    today = today or _today()
    m = business.money
    s_day, s_month = summary("today", today), summary("month", today)
    lines = [f"Sales today: {s_day['sales']} ({m(s_day['total'])}). This month: {s_month['sales']} ({m(s_month['total'])}), "
             f"{m(s_month['paid'])} paid."]
    od = overdue(today)
    if od:
        owed = sum((_d(d["owed"]) for d in od), Decimal(0))
        top = "; ".join(f"{d['customer']} {d['number']} {m(d['owed'])}, {d['days_late']} days late" for d in od[:5])
        lines.append(f"Overdue: {len(od)} invoice(s), {m(owed)} in all. {top}.")
    if Decimal(s_month["owed_all"]) > 0:
        lines.append(f"Owed to you in total: {m(s_month['owed_all'])}.")
    fu = due_followups(today)
    if fu:
        lines.append("Follow-ups due: " + "; ".join(
            f"{d['customer']} ({d['stage']}, {m(d['value'])}): {d.get('next_step') or 'check in'}" + (f", {d['days_late']} days late" if d["days_late"] else "")
            for d in fu[:8]) + ".")
    p = pipeline()
    if Decimal(p["open_value"]) > 0:
        lines.append(f"Pipeline: {m(p['open_value'])} open, about {m(p['weighted'])} likely"
                     + (f"; win rate {p['win_rate']}%." if p["win_rate"] is not None else "."))
    if len(lines) == 1 and not s_month["sales"]:
        lines.append("Nothing else in the sales book yet: invoices, receipts and quotations Zuvo makes are added automatically.")
    return "\n".join(lines)


def excel(path: str = "") -> dict:
    """The whole book as a workbook: Invoices and receipts, Payments due, Pipeline."""
    from ..office import excel as xl
    from ..office import out_path

    inv = [[d["number"], d["kind"], d["customer"], d["date"], d["due"], float(_d(d["total"])), float(_d(d["paid"])),
            float(_d(d["total"]) - _d(d["paid"])), d["status"]] for d in docs() if d["kind"] != "Quotation"]
    quotes = [[d["number"], d["customer"], d["date"], float(_d(d["total"])), "won" if _quote_won(d) else "open"]
              for d in docs(kind="Quotation")]
    deal_rows = [[d["id"], d["customer"], d["name"], d["stage"], float(_d(d["value"])), d.get("next_date", ""),
                  d.get("next_step", ""), d.get("email", "")] for d in deals()]
    sheets = [
        {"name": "Sales", "columns": ["Number", "Kind", "Customer", "Date", "Due", "Total", "Paid", "Owed", "Status"], "rows": inv,
         "totals": ["Total", "Paid", "Owed"]},
        {"name": "Quotations", "columns": ["Number", "Customer", "Date", "Total", "Result"], "rows": quotes, "totals": ["Total"]},
        {"name": "Pipeline", "columns": ["Deal", "Customer", "Name", "Stage", "Value", "Next date", "Next step", "Email"],
         "rows": deal_rows, "totals": ["Value"]},
    ]
    p = out_path(path or f"Sales book {_today():%Y-%m-%d}", ".xlsx")
    res = xl.build(p, sheets, "Sales book")
    return {"path": str(res.get("path", p)), "rows": len(inv) + len(quotes) + len(deal_rows)}
