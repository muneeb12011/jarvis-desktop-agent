"""
Batches: the records a sales job works on, kept on disk instead of in the model's context (OFFICE-SALES.md).

Intake turns an email, PDF, sheet or pasted text into a batch (DATA_DIR/sales/batches/<id>.json). Every later step
(checking, entering into the company software, reports, documents) refers to it by id, so 300 orders cost the model
a few words instead of thousands of tokens, and each row remembers whether it was entered, checked or failed.
"""

from __future__ import annotations

import json
import re
import threading
import time
import uuid
from pathlib import Path

from .. import config

_lock = threading.Lock()
STATUSES = ("pending", "entered", "verified", "failed", "skipped")


def _dir() -> Path:
    d = config.DATA_DIR / "sales" / "batches"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _file(bid: str) -> Path:
    if not re.fullmatch(r"[a-z0-9-]{4,40}", bid or ""):
        raise KeyError(bid)
    return _dir() / f"{bid}.json"


def create(name: str, columns: list[str], rows: list[dict], source: str = "", notes: str = "") -> dict:
    bid = time.strftime("b%m%d-") + uuid.uuid4().hex[:5]
    data = {
        "id": bid, "name": (name or "records")[:80], "source": str(source)[:300], "created": time.time(),
        "columns": [str(c) for c in columns],
        "rows": [{str(k): ("" if v is None else str(v)) for k, v in r.items()} for r in rows],
        "status": ["pending"] * len(rows), "notes": [""] * len(rows), "info": notes[:500],
    }
    save(data)
    return data


def save(data: dict) -> None:
    with _lock:
        _file(data["id"]).write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")


def get(bid: str) -> dict:
    """A batch by id; 'last' (or '') is the newest one."""
    if bid in ("", "last", "latest"):
        items = recent(1)
        if not items:
            raise KeyError("no batches yet")
        bid = items[0]["id"]
    try:
        return json.loads(_file(bid).read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        raise KeyError(bid) from e


def recent(n: int = 10) -> list[dict]:
    files = sorted(_dir().glob("*.json"), key=lambda p: p.stat().st_mtime, reverse=True)[:n]
    out = []
    for f in files:
        try:
            d = json.loads(f.read_text(encoding="utf-8"))
            out.append({"id": d["id"], "name": d.get("name", ""), "rows": len(d.get("rows", [])),
                        "done": sum(1 for s in d.get("status", []) if s in ("entered", "verified")), "created": d.get("created", 0)})
        except (OSError, ValueError, KeyError):
            continue
    return out


def mark(data: dict, index: int, status: str, note: str = "") -> None:
    if status in STATUSES and 0 <= index < len(data["rows"]):
        data["status"][index] = status
        data["notes"][index] = note[:300]


def counts(data: dict) -> dict:
    c = {s: 0 for s in STATUSES}
    for s in data.get("status", []):
        c[s] = c.get(s, 0) + 1
    return c


def table(data: dict) -> tuple[list[str], list[list[str]]]:
    cols = data["columns"]
    return cols, [[r.get(c, "") for c in cols] for r in data["rows"]]


def preview(data: dict, start: int = 0, limit: int = 8, with_status: bool = True) -> str:
    cols = data["columns"]
    lines = [f"Batch {data['id']} '{data['name']}': {len(data['rows'])} row(s), columns: " + " | ".join(cols)]
    for i in range(start, min(len(data["rows"]), start + limit)):
        r = data["rows"][i]
        st = f" [{data['status'][i]}{': ' + data['notes'][i] if data['notes'][i] else ''}]" if with_status and data["status"][i] != "pending" else ""
        lines.append(f"{i + 1}. " + " | ".join(r.get(c, "") for c in cols) + st)
    if start + limit < len(data["rows"]):
        lines.append(f"...rows {start + limit + 1}-{len(data['rows'])} not shown.")
    return "\n".join(lines)


def edit(data: dict, row: int, values: dict | None = None, drop: bool = False) -> str:
    """Change one row's values (1-based row), or drop it."""
    i = int(row) - 1
    if not 0 <= i < len(data["rows"]):
        return f"There is no row {row}."
    if drop:
        for key in ("rows", "status", "notes"):
            data[key].pop(i)
        save(data)
        return f"Removed row {row}."
    for k, v in (values or {}).items():
        col = next((c for c in data["columns"] if c.lower() == str(k).lower()), None)
        if col is None:
            col = str(k)
            data["columns"].append(col)
        data["rows"][i][col] = "" if v is None else str(v)
    data["status"][i] = "pending"
    save(data)
    return f"Row {row} now: " + " | ".join(data["rows"][i].get(c, "") for c in data["columns"])
