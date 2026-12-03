"""
Sales documents with exact totals (OFFICE-SALES.md): invoice, quotation, order confirmation, receipt, delivery note.

make(kind, customer, items, ...) computes every line in Decimal (quantity x price, line discount, line or default
tax), numbers the document from the business profile (INV-0007, QT-0003) unless a number is given, and writes a PDF
and/or a Word file. The totals it returns are the ones printed, so the reply can quote them exactly.
"""

from __future__ import annotations

import datetime as dt
import logging
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path

from . import business, fill_name, to_date, to_number

logger = logging.getLogger(__name__)

KINDS = {
    "invoice": "Invoice",
    "quotation": "Quotation",
    "quote": "Quotation",
    "order": "Order confirmation",
    "order_confirmation": "Order confirmation",
    "receipt": "Receipt",
    "delivery_note": "Delivery note",
    "delivery": "Delivery note",
}
_CENT = Decimal("0.01")


def _d(v, default: str = "0") -> Decimal:
    n = to_number(v)
    return Decimal(str(n)) if n is not None else Decimal(default)


def compute(items: list[dict], default_tax: float | None = None, discount: float = 0, shipping: float = 0) -> dict:
    """Line totals and document totals, rounded to cents the way an accountant does (half up)."""
    tax_default = _d(default_tax if default_tax is not None else business.profile().get("tax_rate", "0"))
    lines, subtotal, tax_total = [], Decimal(0), Decimal(0)
    for it in items or []:
        if not isinstance(it, dict):
            continue
        low = {str(k).lower().strip(): v for k, v in it.items()}
        desc = str(low.get("description") or low.get("item") or low.get("product") or low.get("name") or "").strip()
        qty = _d(low.get("qty", low.get("quantity", 1)), "1")
        price = _d(low.get("unit_price", low.get("price", low.get("rate", 0))))
        disc = _d(low.get("discount", 0))
        tax = _d(low["tax"]) if low.get("tax") not in (None, "") else tax_default
        gross = qty * price
        net = (gross * (Decimal(100) - disc) / Decimal(100)).quantize(_CENT, ROUND_HALF_UP)
        t = (net * tax / Decimal(100)).quantize(_CENT, ROUND_HALF_UP)
        subtotal += net
        tax_total += t
        lines.append({"description": desc, "qty": float(qty), "unit_price": float(price), "discount": float(disc),
                      "tax": float(tax), "amount": float(net), "sku": str(low.get("sku") or low.get("code") or "")})
    doc_disc = (subtotal * _d(discount) / Decimal(100)).quantize(_CENT, ROUND_HALF_UP) if discount else Decimal(0)
    if doc_disc and subtotal:
        tax_total = (tax_total * (subtotal - doc_disc) / subtotal).quantize(_CENT, ROUND_HALF_UP)
    ship = _d(shipping)
    total = (subtotal - doc_disc + tax_total + ship).quantize(_CENT, ROUND_HALF_UP)
    return {"lines": lines, "subtotal": float(subtotal), "discount": float(doc_disc), "tax": float(tax_total),
            "shipping": float(ship), "total": float(total)}


def _customer_lines(c) -> list[str]:
    if isinstance(c, str):
        return [x.strip() for x in c.splitlines() if x.strip()]
    if not isinstance(c, dict):
        return []
    low = {str(k).lower(): v for k, v in c.items()}
    out = [str(low.get(k) or "").strip() for k in ("name", "company", "address", "city", "phone", "email", "tax_id")]
    return [x for x in out if x]


def make(kind: str, customer, items: list[dict], *, number: str = "", date: str = "", due: str = "", notes: str = "",
         discount: float = 0, shipping: float = 0, tax: float | None = None, formats: list[str] | None = None,
         path: str = "", currency_symbol: str | None = None, reference: str = "") -> dict:
    kind_key = (kind or "invoice").lower().replace(" ", "_")
    label = KINDS.get(kind_key, "Invoice")
    if not items:
        raise ValueError("There are no items on it.")
    totals = compute(items, tax, discount, shipping)
    if not number:
        number = business.next_number("invoice" if label == "Invoice" else "quote" if label == "Quotation" else kind_key[:3])
    day = to_date(date) or dt.date.today()
    prof = business.profile()
    sym = prof.get("currency_symbol", "") if currency_symbol is None else currency_symbol
    money = lambda v: business.money(v, sym)  # noqa: E731
    cust = _customer_lines(customer)
    cust_name = cust[0] if cust else "customer"
    meta = {f"{label} no.": number, "Date": day.strftime("%d %b %Y")}
    if due or (label == "Invoice" and prof.get("payment_terms")):
        d = to_date(due) if due else None
        meta["Due"] = d.strftime("%d %b %Y") if d else (due or prof.get("payment_terms", ""))
    if label == "Quotation":
        meta["Valid until"] = (day + dt.timedelta(days=15)).strftime("%d %b %Y") if not due else meta.get("Due", "")
        meta.pop("Due", None)
    if reference:
        meta["Reference"] = reference
    show_disc = any(line["discount"] for line in totals["lines"])
    cols = ["#", "Description", "Qty", "Unit price"] + (["Disc %"] if show_disc else []) + ["Amount"]
    rows = []
    for i, line in enumerate(totals["lines"], 1):
        qty = int(line["qty"]) if float(line["qty"]).is_integer() else line["qty"]
        r = [str(i), line["description"], str(qty), money(line["unit_price"])]
        if show_disc:
            r.append(f"{line['discount']:g}")
        r.append(money(line["amount"]))
        rows.append(r)
    if label == "Delivery note":
        cols, rows = ["#", "Description", "Qty"], [r[:3] for r in rows]
    sums = [["Subtotal", money(totals["subtotal"])]]
    if totals["discount"]:
        sums.append(["Discount", "-" + money(totals["discount"])])
    if totals["tax"]:
        rates = sorted({line["tax"] for line in totals["lines"]})
        sums.append([f"Tax ({', '.join(f'{r:g}%' for r in rates)})", money(totals["tax"])])
    if totals["shipping"]:
        sums.append(["Delivery", money(totals["shipping"])])
    sums.append(["Total", money(totals["total"])])
    blocks: list[dict] = [
        {"type": "kv", "items": meta},
        {"type": "heading", "text": "Bill to" if label in ("Invoice", "Receipt") else "Customer", "level": 3},
        {"type": "paragraph", "text": "\n".join(cust) or "-"},
        {"type": "table", "columns": cols, "rows": rows},
    ]
    if label != "Delivery note":
        blocks.append({"type": "table", "columns": ["", "Amount"], "rows": sums})
    if label == "Receipt":
        blocks.append({"type": "paragraph", "text": f"**Received with thanks: {money(totals['total'])}.**"})
    if notes:
        blocks.append({"type": "paragraph", "text": notes})
    if label == "Invoice" and prof.get("bank"):
        blocks.append({"type": "heading", "text": "Payment details", "level": 3})
        blocks.append({"type": "paragraph", "text": prof["bank"]})
    if prof.get("payment_terms") and label in ("Invoice", "Quotation"):
        blocks.append({"type": "note", "text": f"Terms: {prof['payment_terms']}"})
    blocks.append({"type": "signature", "name": prof.get("signature", "")})
    wanted = [f.lower().strip(".") for f in (formats or ["pdf"])] or ["pdf"]
    base = path or str(business.out_folder() / fill_name(f"{label} {number} {cust_name}", {}))
    made = []
    for f in wanted:
        if f == "pdf":
            from . import out_path, pdf

            made.append(pdf.build(out_path(base, ".pdf"), f"{label}", blocks)["path"])
        elif f in ("docx", "word"):
            from . import out_path, word

            made.append(word.build(out_path(base, ".docx"), f"{label}", blocks)["path"])
    res = {"kind": label, "number": number, "customer": cust_name, "files": made, **{k: totals[k] for k in ("subtotal", "discount", "tax", "shipping", "total")},
           "lines": len(totals["lines"]), "text": f"{label} {number} for {cust_name}: total {money(totals['total'])}"}
    if label != "Delivery note":
        try:  # the sales book: what was sold, what is owed, which deal a quotation belongs to (sales/book.py)
            from ..sales import book

            entry = book.record_doc(res, customer, date=day.isoformat(), due=due)
            if entry.get("due"):
                res["due"] = entry["due"]
        except Exception:  # noqa: BLE001 - the document is made even if the book can't be written
            logger.warning("couldn't write %s %s to the sales book", label, number, exc_info=True)
    return res


def out_base(name: str) -> Path:
    return business.out_folder() / name
