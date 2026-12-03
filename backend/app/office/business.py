"""
The business profile: who the documents come from (OFFICE-SALES.md).

Invoices, quotations, reports and letters all need the same facts: the company's name, address, phone, tax number,
currency, tax rate, logo and payment details, plus running document numbers (INV-0001, QT-0001...). They are kept in
DATA_DIR/business.json, edited in Settings > Office & sales or by saying "my company is ...", and never guessed:
a document with no profile simply leaves those lines out.
"""

from __future__ import annotations

import json
import re
import threading
from pathlib import Path

from .. import config

FIELDS: dict[str, str] = {
    "company": "Company name",
    "tagline": "Line under the name",
    "address": "Address",
    "phone": "Phone",
    "email": "Email",
    "website": "Website",
    "tax_id": "Tax number (NTN / GST / VAT)",
    "currency": "Currency code (PKR, USD...)",
    "currency_symbol": "Currency symbol (Rs, $...)",
    "tax_rate": "Default tax %",
    "payment_terms": "Payment terms",
    "bank": "Bank details",
    "logo": "Logo file",
    "signature": "Signed by",
    "invoice_prefix": "Invoice number prefix",
    "quote_prefix": "Quotation number prefix",
    "footer": "Footer note",
    "out_folder": "Folder for sales documents",
}
DEFAULTS = {"currency": "PKR", "currency_symbol": "Rs", "tax_rate": "0", "invoice_prefix": "INV-", "quote_prefix": "QT-"}
_lock = threading.Lock()


def _path() -> Path:
    return config.DATA_DIR / "business.json"


def load() -> dict:
    try:
        data = json.loads(_path().read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def profile() -> dict:
    """The saved profile over the defaults (values are strings)."""
    out = dict(DEFAULTS)
    out.update({k: str(v) for k, v in load().items() if k in FIELDS and v not in (None, "")})
    return out


def update(changes: dict) -> dict:
    with _lock:
        data = load()
        for k, v in (changes or {}).items():
            if k not in FIELDS:
                continue
            v = "" if v is None else str(v).strip()[:600]
            if k == "tax_rate" and v and not re.fullmatch(r"\d{1,2}(\.\d{1,3})?", v):
                continue
            if v:
                data[k] = v
            else:
                data.pop(k, None)
        _path().write_text(json.dumps(data, indent=1), encoding="utf-8")
    return profile()


def next_number(kind: str) -> str:
    """The next document number for 'invoice' or 'quote' (INV-0001...), saved so it never repeats."""
    with _lock:
        data = load()
        key = f"next_{kind}"
        n = int(data.get(key, 1) or 1)
        data[key] = n + 1
        _path().write_text(json.dumps(data, indent=1), encoding="utf-8")
    prefix = profile().get(f"{'invoice' if kind == 'invoice' else 'quote'}_prefix", "") if kind in ("invoice", "quote") else kind[:3].upper() + "-"
    return f"{prefix}{n:04d}"


def money(value: float, symbol: str | None = None) -> str:
    sym = profile().get("currency_symbol", "") if symbol is None else symbol
    try:
        s = f"{float(value or 0):,.2f}"  # the sales book keeps exact amounts as text ("1500.00")
    except (TypeError, ValueError):
        s = str(value)
    return f"{sym} {s}".strip() if sym else s


def out_folder() -> Path:
    raw = profile().get("out_folder", "")
    if raw:
        from ..platform_utils import resolve_path

        p = resolve_path(raw)
    else:
        from .. import save_places

        p = save_places.get("files") / "Sales"
    p.mkdir(parents=True, exist_ok=True)
    return p


def header_lines() -> list[str]:
    """Address block lines for a letterhead (only what is filled in)."""
    p = profile()
    lines = [p.get("address", "")]
    contact = " · ".join(x for x in (p.get("phone", ""), p.get("email", ""), p.get("website", "")) if x)
    lines.append(contact)
    if p.get("tax_id"):
        lines.append(f"Tax no. {p['tax_id']}")
    return [x for x in lines if x]


def logo_path() -> Path | None:
    raw = profile().get("logo", "")
    if not raw:
        return None
    from ..platform_utils import resolve_path

    p = resolve_path(raw)
    return p if p.is_file() else None
