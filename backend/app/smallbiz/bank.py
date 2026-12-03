"""
Bank statement reconciliation (SMALL-BUSINESS.md).

read(source) understands the statements Pakistani (and most other) banks export: HBL, Meezan, UBL, MCB, Allied,
Bank Alfalah, JS... as CSV, Excel or PDF, with or without a bank-name preamble above the table, with separate
Debit/Credit (Withdrawal/Deposit) columns or one Amount column with a sign or a Dr/Cr column.

reconcile() then, in code:
  - money in  -> matched to unpaid invoices in the sales book: the invoice number in the narration (sure), the exact
                 amount owed plus the customer's name (sure), the exact amount owed by exactly one customer (likely),
                 or the customer's name with a smaller amount (part payment, likely). Nothing is recorded until
                 apply() is called with the user's go-ahead.
  - money out -> an expense category from the user's own rules (learned from corrections) or built-in ones
                 (K-Electric, LESCO, SNGPL, PTCL, Jazz, fuel, rent, salaries, FBR, bank charges...)
  - the running balance is checked row by row, and repeated rows are flagged
  - one workbook: Summary, Transactions, Matched payments, Money in not matched, Expenses by category, Problems

Runs are kept in DATA_DIR/smallbiz/recon/<id>.json so the apply step uses the id, never retyped amounts.
"""

from __future__ import annotations

import datetime as dt
import json
import re
import time
import uuid
from collections import defaultdict
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path

from . import data_dir

# ------------------------------------------------------------------ reading a statement

_H_DATE = re.compile(r"\b(txn|tran|trans|transaction|posting|value|book)?\s*date\b|^date|tarikh", re.I)
_H_DESC = re.compile(r"descr|narrat|particular|details?|remarks?|transaction type|memo|payee|beneficiary", re.I)
_H_DEBIT = re.compile(r"debit|withdraw|\bdr\b|paid out|money out|outflow", re.I)
_H_CREDIT = re.compile(r"credit|deposit|\bcr\b|paid in|money in|inflow|lodg", re.I)
_H_AMOUNT = re.compile(r"^\s*(transaction\s+)?amount", re.I)
_H_BAL = re.compile(r"balance|bal\b", re.I)
_H_DRCR = re.compile(r"^\s*(dr\s*/\s*cr|cr\s*/\s*dr|type|d/c|c/d)\s*$", re.I)
_H_REF = re.compile(r"cheque|chq|instrument|ref|tran(saction)? ?id|stan", re.I)
_LINE = re.compile(  # a text-only PDF line: date, words, then two or three amounts (amount(s) and balance)
    r"^\s*(?P<date>\d{1,2}[-/. ](?:\d{1,2}|[A-Za-z]{3})[-/. ]\d{2,4})\s+(?P<desc>.+?)\s+"
    r"(?P<a>-?[\d,]+\.\d{2})(?:\s+(?P<b>-?[\d,]+\.\d{2}))?(?:\s+(?P<c>-?[\d,]+\.\d{2})\s*(?P<crdr>cr|dr)?)?\s*$", re.I)


def _d(v) -> Decimal:
    return Decimal(str(v or 0)).quantize(Decimal("0.01"), ROUND_HALF_UP)


def _num(v: str) -> Decimal | None:
    from ..dataentry import _amount

    s = str(v or "").strip()
    if not s or s in ("-", "--"):
        return None
    neg = bool(re.search(r"\b(dr|debit)\.?$", s, re.I))
    s = re.sub(r"(?i)\s*\b(cr|dr)\.?$", "", s)
    a = _amount(s)
    if a is None:
        return None
    n = _d(a)
    return -abs(n) if neg else n


def _date(v: str) -> dt.date | None:
    from ..dataentry import parse_date

    s = str(v or "").strip().split(" ")[0] if re.match(r"\d{4}-\d{2}-\d{2}[ T]\d", str(v or "")) else str(v or "").strip()
    return parse_date(s) or parse_date(s.replace(".", "-"))


def _header_index(rows: list[list[str]]) -> int:
    for i, r in enumerate(rows[:40]):
        cells = [str(c) for c in r]
        has_date = any(_H_DATE.search(c) for c in cells)
        has_money = any(_H_DEBIT.search(c) or _H_CREDIT.search(c) or _H_AMOUNT.search(c) for c in cells)
        if has_date and has_money:
            return i
    return -1


def _col(headers: list[str], pat: re.Pattern, skip: set[int]) -> int:
    for i, h in enumerate(headers):
        if i not in skip and pat.search(h or ""):
            return i
    return -1


def _from_grid(rows: list[list[str]]) -> list[dict]:
    hi = _header_index(rows)
    if hi < 0:
        return []
    headers = [str(c).strip() for c in rows[hi]]
    used: set[int] = set()
    cols = {}
    for key, pat in (("drcr", _H_DRCR), ("balance", _H_BAL), ("debit", _H_DEBIT), ("credit", _H_CREDIT)):
        cols[key] = _col(headers, pat, used)
        if cols[key] >= 0:
            used.add(cols[key])
    cols["amount"] = _col(headers, _H_AMOUNT, used) if cols["debit"] < 0 or cols["credit"] < 0 else -1
    if cols["amount"] >= 0:
        used.add(cols["amount"])
    cols["date"] = _col(headers, _H_DATE, used)
    if cols["date"] >= 0:
        used.add(cols["date"])
    cols["desc"] = _col(headers, _H_DESC, used)
    if cols["desc"] >= 0:
        used.add(cols["desc"])
    cols["ref"] = _col(headers, _H_REF, used)
    out = []
    last_date = None
    for r in rows[hi + 1:]:
        cell = lambda k: (str(r[cols[k]]).strip() if 0 <= cols[k] < len(r) else "")  # noqa: E731
        day = _date(cell("date"))
        desc = cell("desc") or " ".join(str(c) for j, c in enumerate(r) if j not in used and str(c).strip())[:200]
        debit = _num(cell("debit")) if cols["debit"] >= 0 else None
        credit = _num(cell("credit")) if cols["credit"] >= 0 else None
        if cols["amount"] >= 0:
            amt = _num(cell("amount"))
            if amt is not None:
                flag = cell("drcr").lower()
                if flag.startswith("d") or (not flag and amt < 0):
                    debit = abs(amt)
                else:
                    credit = abs(amt)
        bal = _num(cell("balance")) if cols["balance"] >= 0 else None
        if day is None:
            # a narration that wrapped onto the next line belongs to the row above
            if out and desc and debit is None and credit is None and not re.search(r"total|closing|opening", desc, re.I):
                out[-1]["desc"] = (out[-1]["desc"] + " " + desc).strip()[:300]
            continue
        if debit is None and credit is None:
            if re.search(r"opening|b/f|brought forward", desc, re.I) and bal is not None:
                out.append({"date": day.isoformat(), "desc": desc, "debit": "0", "credit": "0",
                            "balance": str(bal), "ref": "", "opening": True})
            continue
        last_date = day
        out.append({"date": day.isoformat(), "desc": re.sub(r"\s+", " ", desc)[:300],
                    "debit": str(abs(debit or Decimal(0))), "credit": str(abs(credit or Decimal(0))),
                    "balance": "" if bal is None else str(bal), "ref": cell("ref")})
    del last_date
    return out


def _from_text(text: str) -> list[dict]:
    """Statements that are PDFs without a real table: one transaction per line."""
    out: list[dict] = []
    prev_bal: Decimal | None = None
    for ln in (text or "").splitlines():
        m = _LINE.match(ln)
        if not m:
            if re.search(r"opening balance|balance b/f|brought forward", ln, re.I):
                nums = re.findall(r"-?[\d,]+\.\d{2}", ln)
                if nums:
                    prev_bal = _d(nums[-1].replace(",", ""))
            elif out and ln.strip() and not re.search(r"\d+\.\d{2}", ln) and len(ln.strip()) < 80:
                out[-1]["desc"] = (out[-1]["desc"] + " " + ln.strip())[:300]
            continue
        day = _date(m.group("date"))
        if day is None:
            continue
        nums = [_d(x.replace(",", "")) for x in (m.group("a"), m.group("b"), m.group("c")) if x]
        debit = credit = Decimal(0)
        bal = nums[-1] if len(nums) >= 2 else None
        if len(nums) == 3:
            debit, credit = abs(nums[0]), abs(nums[1])
        else:
            amt = nums[0]
            if bal is not None and prev_bal is not None:
                if _d(prev_bal + amt) == bal:
                    credit = abs(amt)
                else:
                    debit = abs(amt)
            elif (m.group("crdr") or "").lower() == "cr" or re.search(r"\b(credit|deposit|received|inward|ibft in)\b", m.group("desc"), re.I):
                credit = abs(amt)
            else:
                debit = abs(amt)
        prev_bal = bal if bal is not None else prev_bal
        out.append({"date": day.isoformat(), "desc": m.group("desc").strip()[:300], "debit": str(debit),
                    "credit": str(credit), "balance": "" if bal is None else str(bal), "ref": ""})
    return out


def read(source: str) -> tuple[list[dict], str]:
    """(transactions, where they came from). Raises ValueError when nothing usable is found."""
    from .. import dataentry
    from ..platform_utils import resolve_path

    src = (source or "").strip()
    p = resolve_path(src) if src and "\n" not in src and len(src) < 400 else None
    txns: list[dict] = []
    origin = "pasted text"
    if p is not None and p.is_file():
        origin = p.name
        ext = p.suffix.lower()
        if ext == ".pdf":
            from ..office import pdf

            grid: list[list[str]] = []
            for t in pdf.tables(p, max_tables=200):
                grid += [[str(c or "") for c in t["columns"]]] + [[str(c or "") for c in r] for r in t["rows"]]
            txns = _from_grid(grid) if grid else []
            if not txns:
                txns = _from_text(pdf.text(p, max_chars=400000))
        else:
            t = dataentry.load(str(p))
            txns = _from_grid([t.headers] + t.rows)
            if not txns and ext in (".txt", ".csv"):
                txns = _from_text(p.read_text(encoding="utf-8", errors="replace"))
    elif p is not None and not p.exists() and re.search(r"\.(pdf|csv|xlsx?|xlsm|txt)$", src, re.I):
        raise ValueError(f"I couldn't find the file {src}.")
    else:
        t = dataentry.parse_text(src)
        txns = _from_grid([t.headers] + t.rows) or _from_text(src)
    if not txns:
        raise ValueError("I couldn't find transactions in that statement (no Date with Debit/Credit or Amount columns). "
                         "Export it from online banking as Excel or CSV if you can.")
    return txns, origin


# ------------------------------------------------------------------ expense categories

BUILTIN_RULES: list[tuple[str, str]] = [
    (r"k-?electric|kelectric|lesco|iesco|mepco|fesco|gepco|pesco|hesco|qesco|sepco|tesco|electric(ity)? bill|wapda", "Electricity"),
    (r"sngpl|ssgc|sui gas|gas bill", "Gas"),
    (r"\bwasa\b|water (bill|board|charges)|kwsc", "Water"),
    (r"ptcl|nayatel|storm ?fiber|transworld|wateen|cybernet|internet|broadband|fiberlink", "Internet & phone"),
    (r"jazz|mobilink|zong|telenor|ufone|easyload|mobile (load|top ?up)|recharge", "Internet & phone"),
    (r"salary|salaries|payroll|wages?\b|staff pay", "Salaries"),
    (r"\brent\b|rental|lease", "Rent"),
    (r"\bfbr\b|income tax|withholding|w\.?h\.?t|sales tax|\bpsid\b|\bcprn\b|excise|\bpra\b|\bsrb\b|\bkpra\b|token tax", "Taxes"),
    (r"\bpso\b|shell|total ?parco|attock|hascol|go petroleum|byco|petrol|diesel|\bfuel\b|cng", "Fuel"),
    (r"bank charges?|service charges?|\bfed\b|sms (charges|alert)|atm (fee|charges)|card fee|annual fee|"
     r"cheque book|stamp duty|ibft (fee|charges)|transfer fee|commission|maintenance charges|zakat", "Bank charges"),
    (r"eobi|pessi|sessi|social security", "Staff benefits"),
    (r"daraz|amazon|aliexpress|alibaba", "Purchases online"),
    (r"foodpanda|cheetay|restaurant|cafe|hotel|kfc|mcdonald|pizza|bakery|tea|chai", "Food & entertainment"),
    (r"careem|uber|indrive|bykea|yango|tcs|leopards|m&p|trax|postex|call ?courier|courier|pakistan post|blueex|swyft", "Delivery & travel"),
    (r"insurance|takaful|efu|jubilee|adamjee|state life", "Insurance"),
    (r"google|facebook|meta ?ads|microsoft|zoom|godaddy|namecheap|hostinger|canva|adobe|software|subscription", "Software & ads"),
    (r"school|college|university|fee challan", "Education"),
    (r"hospital|clinic|pharmacy|medical|doctor|lab test", "Medical"),
    (r"stationery|printing|paper|toner|cartridge", "Office supplies"),
    (r"repair|maintenance|plumber|electrician|carpenter", "Repairs"),
    (r"loan|installment|instalment|emi|leasing", "Loan repayments"),
    (r"atm (cash )?withdraw|cash withdrawal|\batm\b|cash wdl|chq paid cash|self cheque", "Cash withdrawn"),
]
_NOISE = re.compile(r"\b(ibft|raast|ift|ft|fund transfer|transfer|to|from|a/c|acc|account|pk\d+|trf|via|ref|txn|"
                    r"mobile banking|internet banking|online|debit card|pos|purchase|payment|bill|paid|\d+)\b", re.I)


def _rules_path() -> Path:
    return data_dir() / "expense_rules.json"


def rules() -> dict:
    try:
        data = json.loads(_rules_path().read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def key_phrase(desc: str) -> str:
    """The part of a narration that names who was paid: 'IBFT TO ALI TRADERS PK12...' -> 'ali traders'."""
    words = _NOISE.sub(" ", re.sub(r"[^A-Za-z0-9& ]+", " ", desc or "")).split()
    return " ".join(w.lower() for w in words if len(w) > 1)[:40].strip()


def learn(phrase: str, category: str) -> dict:
    """Remember: narrations containing <phrase> are <category> (the user's correction wins over built-in rules)."""
    phrase, category = (phrase or "").strip().lower(), (category or "").strip()
    if len(phrase) < 3 or not category:
        raise ValueError("Give a word or name from the narration (3+ letters) and a category.")
    data = rules()
    data[phrase] = category
    tmp = _rules_path().with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(_rules_path())
    return data


def categorise(desc: str, own: dict | None = None) -> tuple[str, str]:
    """(category, why). Own rules first (longest phrase wins), then built-in ones, else 'Not sorted'."""
    low = (desc or "").lower()
    own = rules() if own is None else own
    for phrase in sorted(own, key=len, reverse=True):
        if phrase and phrase in low:
            return own[phrase], f"your rule '{phrase}'"
    for pat, cat in BUILTIN_RULES:
        if re.search(pat, low):
            return cat, "built-in"
    return "Not sorted", ""


# ------------------------------------------------------------------ matching money in to invoices

def _key(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", (s or "").lower()).strip()


_STOP = {"and", "the", "co", "company", "traders", "trading", "enterprises", "pvt", "ltd", "limited", "private",
         "store", "stores", "shop", "sons", "brothers", "bros", "mr", "mrs", "ms", "m", "s", "sb", "sahib"}


def _name_hit(customer: str, desc: str) -> bool:
    words = [w for w in _key(customer).split() if len(w) > 2 and w not in _STOP]
    d = f" {_key(desc)} "
    if not words:
        return False
    hits = sum(f" {w} " in d for w in words)
    return hits >= min(2, len(words)) or (len(words) == 1 and hits == 1)


def _open_invoices() -> list[dict]:
    from ..sales import book

    out = []
    for d in book.docs(kind="Invoice"):
        if d["status"] in ("open", "part"):
            owed = _d(d["total"]) - _d(d["paid"])
            if owed > 0:
                out.append({**d, "owed": owed})
    return out


def _match(txn: dict, invoices: list[dict], taken: set[str]) -> dict | None:
    amt = _d(txn["credit"])
    desc = txn["desc"]
    free = [i for i in invoices if i["number"] not in taken]
    for i in free:  # the invoice number written in the narration
        num = i["number"]
        if num and re.search(r"(?<![A-Za-z0-9])" + re.escape(num) + r"(?![0-9])", desc, re.I):
            return {"invoice": num, "customer": i["customer"], "amount": str(min(amt, i["owed"])), "owed": str(i["owed"]),
                    "sure": True, "why": f"invoice number {num} is in the narration"}
    named = [i for i in free if _name_hit(i["customer"], desc)]
    exact_named = [i for i in named if i["owed"] == amt]
    if exact_named:
        i = sorted(exact_named, key=lambda x: x["date"])[0]
        return {"invoice": i["number"], "customer": i["customer"], "amount": str(amt), "owed": str(i["owed"]), "sure": True,
                "why": f"{i['customer']} named and the amount equals what they owe"}
    exact = [i for i in free if i["owed"] == amt]
    if len({i["customer"] for i in exact}) == 1 and exact:
        i = sorted(exact, key=lambda x: x["date"])[0]
        return {"invoice": i["number"], "customer": i["customer"], "amount": str(amt), "owed": str(i["owed"]), "sure": False,
                "why": "only invoice owing exactly this amount (name not in the narration)"}
    if named:
        cust = sorted(named, key=lambda x: x["date"])[0]["customer"]
        owed = sum((i["owed"] for i in named if i["customer"] == cust), Decimal(0))
        if amt <= owed:
            return {"invoice": cust, "customer": cust, "amount": str(amt), "owed": str(owed), "sure": False,
                    "why": f"{cust} named; part payment of {owed} owed (oldest invoices first)"}
    return None


# ------------------------------------------------------------------ the run

def _recon_dir() -> Path:
    d = data_dir() / "recon"
    d.mkdir(parents=True, exist_ok=True)
    return d


def reconcile(source: str, *, out: str = "", use_book: bool = True) -> dict:
    txns, origin = read(source)
    own = rules()
    invoices = _open_invoices() if use_book else []
    taken: set[str] = set()
    problems: list[str] = []
    seen: dict[tuple, int] = {}
    prev_bal: Decimal | None = None
    for n, t in enumerate(txns, 1):
        t["n"] = n
        if t.get("opening"):
            prev_bal = _d(t["balance"])
            continue
        debit, credit = _d(t["debit"]), _d(t["credit"])
        if t["balance"] != "":
            bal = _d(t["balance"])
            if prev_bal is not None and _d(prev_bal + credit - debit) != bal:
                gap = _d(bal - (prev_bal + credit - debit))
                problems.append(f"Row {n} ({t['date']}): balance {bal} doesn't follow from the row before (off by {gap}). "
                                "A row may be missing or the statement pages are out of order.")
            prev_bal = bal
        k = (t["date"], t["debit"], t["credit"], _key(t["desc"]))
        if k in seen:
            problems.append(f"Row {n} repeats row {seen[k]} exactly (same date, amount and narration). Check it isn't charged twice.")
        seen.setdefault(k, n)
        if credit > 0:
            m = _match(t, invoices, taken)
            if m:
                t["match"] = m
                if m["invoice"] != m["customer"]:
                    taken.add(m["invoice"])
        if debit > 0:
            t["category"], t["why"] = categorise(t["desc"], own)
    rid = time.strftime("%Y%m%d") + "-" + uuid.uuid4().hex[:4]
    money_in = sum((_d(t["credit"]) for t in txns), Decimal(0))
    money_out = sum((_d(t["debit"]) for t in txns), Decimal(0))
    by_cat: dict[str, Decimal] = defaultdict(Decimal)
    for t in txns:
        if _d(t["debit"]) > 0:
            by_cat[t.get("category", "Not sorted")] += _d(t["debit"])
    matched = [t for t in txns if t.get("match")]
    run = {
        "id": rid, "origin": origin, "created": time.time(), "txns": txns, "problems": problems,
        "first": min((t["date"] for t in txns), default=""), "last": max((t["date"] for t in txns), default=""),
        "money_in": str(money_in), "money_out": str(money_out),
        "by_category": {k: str(v) for k, v in sorted(by_cat.items(), key=lambda kv: -kv[1])},
        "applied": [],
    }
    run["file"] = _workbook(run, out)
    (_recon_dir() / f"{rid}.json").write_text(json.dumps(run, ensure_ascii=False, indent=1), encoding="utf-8")
    run["matched"] = len(matched)
    return run


def load_run(rid: str) -> dict:
    rid = (rid or "").strip()
    files = sorted(_recon_dir().glob("*.json"), key=lambda p: p.stat().st_mtime)
    if rid in ("", "last") and files:
        p = files[-1]
    else:
        p = _recon_dir() / f"{rid}.json"
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raise ValueError(f"No reconciliation '{rid}'. Run bank_reconcile first.") from None


def proposals(run: dict, which: str = "sure") -> list[dict]:
    """The payments apply() would record. which: 'sure', 'all', or row numbers '3,7,12'."""
    rows = [t for t in run["txns"] if t.get("match") and t["n"] not in run.get("applied", [])]
    w = (which or "sure").strip().lower()
    if w == "all":
        return rows
    if w == "sure":
        return [t for t in rows if t["match"]["sure"]]
    want = {int(x) for x in re.findall(r"\d+", w)}
    return [t for t in rows if t["n"] in want]


def apply(rid: str, which: str = "sure") -> dict:
    """Record the matched money in as payments in the sales book (oldest invoices first for a customer)."""
    from ..sales import book

    run = load_run(rid)
    done, failed = [], []
    for t in proposals(run, which):
        m = t["match"]
        try:
            r = book.payment(m["invoice"], m["amount"], t["date"], note=f"bank: {t['desc'][:80]}")
            done.append({"row": t["n"], "applied": [(a, str(b), c) for a, b, c in r["applied"]], "extra": r["extra"]})
            run.setdefault("applied", []).append(t["n"])
        except ValueError as e:
            failed.append({"row": t["n"], "why": str(e)})
    (_recon_dir() / f"{run['id']}.json").write_text(json.dumps(run, ensure_ascii=False, indent=1), encoding="utf-8")
    return {"done": done, "failed": failed}


def _workbook(run: dict, out: str) -> str:
    from ..office import excel as xl
    from ..office import out_path

    txns = [t for t in run["txns"] if not t.get("opening")]
    f = lambda v: float(_d(v))  # noqa: E731
    rows = []
    for t in txns:
        m = t.get("match") or {}
        what = (f"pays {m['invoice']} ({'sure' if m['sure'] else 'check'})" if m else
                t.get("category", "") if _d(t["debit"]) > 0 else "money in, not matched")
        rows.append([t["n"], t["date"], t["desc"], f(t["debit"]), f(t["credit"]),
                     f(t["balance"]) if t["balance"] != "" else "", what])
    matched = [[t["n"], t["date"], t["desc"], f(t["credit"]), t["match"]["customer"], t["match"]["invoice"],
                f(t["match"]["owed"]), "sure" if t["match"]["sure"] else "check", t["match"]["why"]]
               for t in txns if t.get("match")]
    unmatched = [[t["n"], t["date"], t["desc"], f(t["credit"])] for t in txns if _d(t["credit"]) > 0 and not t.get("match")]
    months: dict[tuple, Decimal] = defaultdict(Decimal)
    for t in txns:
        if _d(t["debit"]) > 0:
            months[(t["date"][:7], t.get("category", "Not sorted"))] += _d(t["debit"])
    cat_rows = [[mo, cat, float(v)] for (mo, cat), v in sorted(months.items())]
    exp_rows = [[t["n"], t["date"], t["desc"], f(t["debit"]), t.get("category", ""), t.get("why", "")]
                for t in txns if _d(t["debit"]) > 0]
    summary = [
        ["Statement", run["origin"]], ["From", run["first"]], ["To", run["last"]],
        ["Money in", f(run["money_in"])], ["Money out", f(run["money_out"])],
        ["Net", f(_d(run["money_in"]) - _d(run["money_out"]))],
        ["Payments matched to invoices", len(matched)], ["Money in not matched", len(unmatched)],
        ["Expenses not sorted", sum(1 for r in exp_rows if r[4] == "Not sorted")], ["Problems", len(run["problems"])],
    ] + [[f"Spent on {k}", f(v)] for k, v in run["by_category"].items()]
    sheets = [
        {"name": "Summary", "columns": ["What", "Value"], "rows": summary},
        {"name": "Transactions", "columns": ["Row", "Date", "Narration", "Debit", "Credit", "Balance", "Zuvo"],
         "rows": rows, "totals": ["Debit", "Credit"]},
        {"name": "Matched payments", "columns": ["Row", "Date", "Narration", "Amount", "Customer", "Invoice", "Owed",
                                                 "Confidence", "Why"], "rows": matched, "totals": ["Amount"]},
        {"name": "Money in not matched", "columns": ["Row", "Date", "Narration", "Amount"], "rows": unmatched, "totals": ["Amount"]},
        {"name": "Expenses", "columns": ["Row", "Date", "Narration", "Amount", "Category", "Rule"], "rows": exp_rows,
         "totals": ["Amount"], "summary": {"by": "Category", "sum": ["Amount"]}},
        {"name": "By month", "columns": ["Month", "Category", "Amount"], "rows": cat_rows, "totals": ["Amount"]},
        {"name": "Problems", "columns": ["Problem"], "rows": [[p] for p in run["problems"]] or [["None found"]]},
    ]
    p = out_path(out or f"Bank reconciliation {run['first']} to {run['last']}", ".xlsx")
    res = xl.build(p, sheets, f"Bank reconciliation: {run['origin']}")
    return str(res.get("path", p))


def report(run: dict, limit: int = 12) -> str:
    """A short text for the model to tell the user (numbers only from code)."""
    from ..office import business

    money = lambda v: business.money(float(_d(v)))  # noqa: E731
    txns = [t for t in run["txns"] if not t.get("opening")]
    sure = [t for t in txns if t.get("match") and t["match"]["sure"] and t["n"] not in run.get("applied", [])]
    check = [t for t in txns if t.get("match") and not t["match"]["sure"] and t["n"] not in run.get("applied", [])]
    unmatched = [t for t in txns if _d(t["credit"]) > 0 and not t.get("match")]
    unsorted = [t for t in txns if _d(t["debit"]) > 0 and t.get("category") == "Not sorted"]
    lines = [f"Reconciliation {run['id']} of {run['origin']}: {len(txns)} transactions, {run['first']} to {run['last']}. "
             f"Money in {money(run['money_in'])}, money out {money(run['money_out'])}.",
             f"Workbook: {run['file']}"]
    if sure:
        lines.append(f"\n{len(sure)} payment(s) match invoices for sure (apply with which='sure'):")
        lines += [f"  row {t['n']} {t['date']} {money(t['credit'])} -> {t['match']['invoice']} ({t['match']['customer']})"
                  for t in sure[:limit]]
    if check:
        lines.append(f"\n{len(check)} likely match(es) to confirm with the user first (which='<row numbers>'):")
        lines += [f"  row {t['n']} {t['date']} {money(t['credit'])} -> {t['match']['invoice']}: {t['match']['why']}"
                  for t in check[:limit]]
    if unmatched:
        lines.append(f"\n{len(unmatched)} money-in row(s) match no invoice:")
        lines += [f"  row {t['n']} {t['date']} {money(t['credit'])} '{t['desc'][:60]}'" for t in unmatched[:limit]]
    if run["by_category"]:
        lines.append("\nSpending: " + ", ".join(f"{k} {money(v)}" for k, v in list(run["by_category"].items())[:8]))
    if unsorted:
        lines.append(f"{len(unsorted)} expense(s) not sorted, e.g. " + "; ".join(f"'{t['desc'][:40]}' {money(t['debit'])}"
                                                                              for t in unsorted[:5])
                     + ". Ask the user what they are and save with expense_rule.")
    if run["problems"]:
        lines.append("\nProblems: " + " ".join(run["problems"][:5]))
    lines.append("\nNothing was recorded yet: payments are recorded only with bank_apply.")
    return "\n".join(lines)
