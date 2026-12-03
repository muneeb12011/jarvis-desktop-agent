"""
Intake: orders, leads and records from wherever they arrive, as a batch (OFFICE-SALES.md).

Sources:
    a file          Excel / CSV / PDF (tables first, then text) / Word / text / .eml
    a folder        every readable file in it, one batch
    pasted text     copied cells, CSV, 'Field: value' blocks, or free text
    outlook:<words> recent Outlook Inbox mail (Microsoft Outlook on this PC), attachments included
    gmail:<query>   Gmail through the Google connection (Settings > Connections)

Tables are read in code. Free text (an email that says "please send 20 cartons of X to Ali Traders, Lahore") needs
understanding: one call to the FAST model with a strict JSON answer, never the strong one, and only for the text
that has no table in it. The records are then cleaned (dates, amounts, phones) and matched to the fields you want,
and saved as a batch: the model sees a short preview, not every row.
"""

from __future__ import annotations

import json
import logging
import re
from pathlib import Path

from .. import config, dataentry
from ..platform_utils import resolve_path
from . import batches

logger = logging.getLogger(__name__)

_BRAIN = None  # set by main: a callable returning the running agent's brain
_READABLE = (".xlsx", ".xlsm", ".csv", ".tsv", ".pdf", ".docx", ".txt", ".eml", ".md")
_EXTRACT_SYSTEM = (
    "You extract business records (orders, leads, customers, payments) from text for data entry. Reply with ONLY a "
    "JSON array of objects, no prose. Use exactly the field names given. Copy values exactly as written (names, "
    "numbers, phone numbers, codes); never invent or guess a value: leave it \"\" when the text doesn't say it. One "
    "object per order line or per person. If there are no records, reply []."
)


def set_brain(getter) -> None:
    global _BRAIN
    _BRAIN = getter


def _brain():
    if _BRAIN is not None:
        try:
            b = _BRAIN()
            if b is not None:
                return b
        except Exception:
            pass
    from ..providers import Brain

    return Brain()


def extract_with_model(text: str, fields: list[str], hint: str = "") -> list[dict]:
    """Records from free text with one fast-model call (router fast tier)."""
    from .. import router

    brain = _brain()
    fields = fields or ["Customer", "Phone", "Email", "Product", "Quantity", "Price", "Address", "Notes"]
    prompt = (f"Fields: {json.dumps(fields)}\n" + (f"What these records are: {hint}\n" if hint else "")
              + "Text:\n<<<\n" + text[:14000] + "\n>>>")
    turn = router.complete(brain, router.pick(brain, "fast"), _EXTRACT_SYSTEM, [{"role": "user", "text": prompt}], [])
    raw = (turn.text or "").strip()
    m = re.search(r"\[.*\]", raw, re.S)
    if not m:
        return []
    try:
        data = json.loads(m.group(0))
    except ValueError:
        return []
    out = []
    for r in data if isinstance(data, list) else []:
        if isinstance(r, dict) and any(str(v).strip() for v in r.values()):
            out.append({str(k): ("" if v is None else str(v)) for k, v in r.items()})
    # Nothing invented: a value the text doesn't contain (digits and words compared loosely) is dropped.
    flat = re.sub(r"\s+", " ", text.lower())
    for r in out:
        for k, v in list(r.items()):
            probe = re.sub(r"\s+", " ", v.lower()).strip()
            if probe and probe not in flat and re.sub(r"\D", "", probe) not in re.sub(r"\D", "", flat):
                r[k] = ""
    return out


def _table_ok(t: dataentry.Table) -> bool:
    if len(t.headers) < 2 or not t.rows:
        return False
    named = sum(1 for h in t.headers if re.search(r"[A-Za-z]", h) and len(h) <= 40)
    return named >= max(2, int(len(t.headers) * 0.6))


def _aligned_table(text: str) -> list[dict]:
    """A table that lost its column lines (PDF text): a header line, then lines with the same number of words."""
    lines = [ln.split() for ln in text.splitlines()]
    best: list[dict] = []
    for i, head in enumerate(lines):
        if len(head) < 2 or not all(re.search(r"[A-Za-z]", w) for w in head) or len(set(head)) != len(head):
            continue
        rows = []
        for ln in lines[i + 1:]:
            if len(ln) != len(head):
                break
            rows.append(dict(zip(head, ln)))
        if len(rows) > len(best):
            best = rows
    return best


def _records_from_text(text: str, fields: list[str], hint: str, notes: list[str]) -> list[dict]:
    t = dataentry.parse_text(text)
    if _table_ok(t):
        return t.records()
    aligned = _aligned_table(text)
    if len(aligned) >= 2:
        notes.append(f"read {len(aligned)} row(s) from a table in the text")
        return aligned
    if not text.strip():
        return []
    try:
        recs = extract_with_model(text, fields, hint)
    except Exception as e:  # noqa: BLE001 - no model reachable: say so, don't crash the whole intake
        notes.append(f"couldn't read free text: no AI model answered ({str(e)[:120]})")
        return []
    notes.append(f"read {len(recs)} record(s) from free text with the fast model")
    return recs


def _from_file(p: Path, fields: list[str], hint: str, notes: list[str]) -> list[dict]:
    ext = p.suffix.lower()
    if ext in (".xlsx", ".xlsm", ".csv", ".tsv"):
        t = dataentry.load(str(p))
        return t.records()
    if ext == ".pdf":
        from ..office import pdf

        tabs = pdf.tables(p)
        if tabs:
            recs = []
            for tb in tabs:
                cols = [c or f"Column {i + 1}" for i, c in enumerate(tb["columns"])]
                recs += [dict(zip(cols, r)) for r in tb["rows"]]
            notes.append(f"{p.name}: {len(tabs)} table(s)")
            return recs
        return _records_from_text(pdf.text(p), fields, hint, notes)
    if ext == ".eml":
        import email
        from email import policy

        msg = email.message_from_bytes(p.read_bytes(), policy=policy.default)
        body = msg.get_body(preferencelist=("plain", "html"))
        text = f"From: {msg.get('From', '')}\nSubject: {msg.get('Subject', '')}\n\n" + (body.get_content() if body else "")
        return _records_from_text(text, fields, hint, notes)
    from .. import docs

    return _records_from_text(docs.extract(p), fields, hint, notes)


def _from_outlook(query: str, days: int, fields: list[str], hint: str, notes: list[str]) -> list[dict]:
    from ..office import com

    if not com.has("Outlook.Application"):
        raise ValueError("Microsoft Outlook isn't installed on this PC. Use gmail:<search> or a file instead.")
    folder = config.DATA_DIR / "sales" / "inbox"
    mails = com.outlook_messages(query, days, 25, folder)
    notes.append(f"{len(mails)} Outlook message(s)")
    recs: list[dict] = []
    for m in mails:
        got: list[dict] = []
        for a in m["attachments"]:
            try:
                got += _from_file(Path(a), fields, hint, notes)
            except Exception as e:  # noqa: BLE001
                notes.append(f"{Path(a).name}: {e}")
        if not got:
            got = _records_from_text(f"From: {m['from']}\nSubject: {m['subject']}\n\n{m['body']}", fields, hint, notes)
        for r in got:
            r.setdefault("Email from", m["from"])
            r.setdefault("Email date", m["when"])
        recs += got
    return recs


def _from_gmail(query: str, fields: list[str], hint: str, notes: list[str]) -> list[dict]:
    from .. import connectors

    conn = getattr(connectors, "CONNECTORS", {}).get("google")
    if conn is None or not conn.connected():
        raise ValueError("Gmail isn't connected. Connect Google in Settings > Connections, or use a file.")
    ids = conn._ids(query or "in:inbox newer_than:3d", 20)
    notes.append(f"{len(ids)} Gmail message(s)")
    recs: list[dict] = []
    for mid in ids:
        text = conn.gmail_read(mid)
        got = _records_from_text(text, fields, hint, notes)
        for r in got:
            r.setdefault("Email id", mid)
        recs += got
    return recs


def collect(source: str, fields: list[str] | None = None, hint: str = "", days: int = 3) -> tuple[list[dict], list[str]]:
    """(records, notes) from any source."""
    fields = [str(f) for f in (fields or []) if str(f).strip()]
    notes: list[str] = []
    src = (source or "").strip()
    low = src.lower()
    if low.startswith("outlook:") or low == "outlook":
        return _from_outlook(src.split(":", 1)[1] if ":" in src else "", days, fields, hint, notes), notes
    if low.startswith("gmail:") or low == "gmail":
        return _from_gmail(src.split(":", 1)[1] if ":" in src else "", fields, hint, notes), notes
    if src and "\n" not in src and len(src) < 400:
        p = resolve_path(src)
        if p.is_dir():
            recs: list[dict] = []
            files = [f for f in sorted(p.iterdir()) if f.is_file() and f.suffix.lower() in _READABLE][:60]
            for f in files:
                try:
                    got = _from_file(f, fields, hint, notes)
                except Exception as e:  # noqa: BLE001
                    notes.append(f"{f.name}: couldn't read ({e})")
                    continue
                for r in got:
                    r.setdefault("Source file", f.name)
                recs += got
            notes.append(f"{len(files)} file(s) in {p}")
            return recs, notes
        if p.is_file():
            return _from_file(p, fields, hint, notes), notes
    return _records_from_text(src, fields, hint, notes), notes


def shape(records: list[dict], fields: list[str]) -> tuple[list[str], list[dict], list[str]]:
    """Records renamed to the wanted fields (E-mail -> Email...). Returns (columns, rows, fields not found)."""
    found: list[str] = []
    for r in records:
        found += [k for k in r if k not in found]
    if not fields:
        return found, records, []
    mapping, left = dataentry.match_columns(fields, found)
    # Second pass: "Customer name" -> "Customer", "Order date" -> "Date" (one name contains the other).
    for f in left:
        nf = dataentry._norm(f)
        if not nf:
            continue
        for col in fields:
            nc = dataentry._norm(col)
            if col in mapping.values() or len(nc) < 3:
                continue
            if nf.startswith(nc) or nc.startswith(nf) or nf.endswith(nc):
                mapping[f] = col
                break
    col_of = {col: f for f, col in mapping.items()}
    rows = [{col: r.get(col_of[col], "") if col in col_of else r.get(col, "") for col in fields} for r in records]
    extra = [k for k in found if k not in mapping and k not in fields]
    for r, src in zip(rows, records):
        for k in extra:
            if src.get(k):
                r[k] = src[k]
    missing = [f for f in fields if f not in col_of and not any(f in r and r[f] for r in rows)]
    return fields + extra, rows, missing


def run(source: str, fields: list[str] | None = None, name: str = "", hint: str = "", days: int = 3,
        check: bool = True) -> dict:
    recs, notes = collect(source, fields, hint, days)
    if not recs:
        raise ValueError("I found no records there." + (f" ({'; '.join(notes)})" if notes else ""))
    cols, rows, missing = shape(recs, list(fields or []))
    report = ""
    if check:
        t = dataentry.Table(cols, [[r.get(c, "") for c in cols] for r in rows], "intake")
        issues, cleaned, summary = dataentry.check(t, [], "", "%Y-%m-%d", day_first=True)
        rows = [dict(zip(cols, r)) for r in cleaned]
        report = dataentry.report(issues, summary, limit=15)
    b = batches.create(name or _name_for(source), cols, rows, source, "; ".join(notes))
    return {"batch": b, "notes": notes, "missing": missing, "report": report}


def _name_for(source: str) -> str:
    s = (source or "").strip()
    if s.lower().startswith(("outlook", "gmail")):
        return s[:60]
    if "\n" in s or len(s) > 120:
        return "pasted records"
    return Path(s).name[:60] or "records"
