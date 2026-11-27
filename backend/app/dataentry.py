"""
Data entry: the boring, error-prone part of office work, done carefully.

What a data entry person does all day is move records from one place to another (a PDF invoice into a sheet, a
list of leads into a CRM form, a pasted table into Excel) and make sure nothing is wrong on the way. This module
is the "careful" half; the agent is the "move" half:

  load()      reads a table from a CSV / Excel file, any document (PDF, Word...) or pasted text. Pasted text may be
              tab separated (copied from Excel), comma or pipe separated, or "Field: value" blocks.
  check()     finds what a human checker would: missing required values, malformed emails / phones / dates /
              amounts / CNICs, duplicates, stray spaces. It also offers a cleaned copy (trimmed, one date format,
              phone numbers and amounts normalised) and says exactly which cells it changed.
  match_columns()  maps the fields you have onto the columns the target has ("E-mail" = "email address").
  write()     appends rows to a CSV or Excel file (creating it with a header row if needed), then reads them back
              so the agent can say "added 12 rows, all 12 read back the same".

No dependencies: Excel files are read and written with the standard library (openpyxl is used when installed,
which keeps the target workbook's formatting).
"""

from __future__ import annotations

import csv
import datetime as dt
import html
import io
import re
import zipfile
from dataclasses import dataclass, field
from pathlib import Path

from . import docs

MAX_ROWS = 5000


@dataclass
class Table:
    headers: list[str]
    rows: list[list[str]]
    origin: str = "text"  # file path, or "text"
    sheets: list[str] = field(default_factory=list)

    def records(self) -> list[dict[str, str]]:
        return [dict(zip(self.headers, r + [""] * (len(self.headers) - len(r)))) for r in self.rows]


# ------------------------------------------------------------------ reading


def _col_index(ref: str) -> int:
    letters = re.match(r"[A-Z]+", ref.upper())
    n = 0
    for ch in letters.group(0) if letters else "A":
        n = n * 26 + (ord(ch) - 64)
    return n - 1


def xlsx_sheets(path: Path) -> dict[str, list[list[str]]]:
    """Every sheet of an .xlsx as rows of cell text, with empty cells kept in their column."""
    with zipfile.ZipFile(path) as z:
        names = z.namelist()
        shared: list[str] = []
        if "xl/sharedStrings.xml" in names:
            xml = z.read("xl/sharedStrings.xml").decode("utf-8", "replace")
            for si in re.findall(r"<si>(.*?)</si>", xml, re.S):
                shared.append(html.unescape("".join(re.findall(r"<t[^>]*>(.*?)</t>", si, re.S))))
        titles = []
        if "xl/workbook.xml" in names:
            wb = z.read("xl/workbook.xml").decode("utf-8", "replace")
            titles = [html.unescape(n) for n in re.findall(r'<sheet [^>]*name="([^"]+)"', wb)]
        files = sorted(
            (n for n in names if re.match(r"xl/worksheets/sheet\d+\.xml$", n)),
            key=lambda n: int(re.findall(r"\d+", n)[-1]),
        )
        out: dict[str, list[list[str]]] = {}
        for i, name in enumerate(files):
            xml = z.read(name).decode("utf-8", "replace")
            rows: list[list[str]] = []
            for row in re.findall(r"<row\b[^>]*>(.*?)</row>", xml, re.S):
                cells: dict[int, str] = {}
                for attrs, body in re.findall(r"<c\b([^>]*?)(?:/>|>(.*?)</c>)", row, re.S):
                    ref = re.search(r'r="([A-Z]+)\d+"', attrs)
                    col = _col_index(ref.group(1)) if ref else len(cells)
                    v = re.search(r"<v>(.*?)</v>", body or "", re.S)
                    inline = re.findall(r"<t[^>]*>(.*?)</t>", body or "", re.S)
                    if 't="s"' in attrs and v:
                        idx = int(v.group(1))
                        cells[col] = shared[idx] if idx < len(shared) else ""
                    elif inline:
                        cells[col] = html.unescape("".join(inline))
                    elif v:
                        cells[col] = html.unescape(v.group(1))
                if cells:
                    width = max(cells) + 1
                    rows.append([cells.get(c, "") for c in range(width)])
            out[titles[i] if i < len(titles) else f"Sheet{i + 1}"] = rows
        return out


def _strip_empty(rows: list[list[str]]) -> list[list[str]]:
    rows = [[str(c).strip() for c in r] for r in rows]
    return [r for r in rows if any(r)]


def _from_rows(rows: list[list[str]], origin: str, sheets: list[str] | None = None) -> Table:
    rows = _strip_empty(rows)
    if not rows:
        return Table([], [], origin, sheets or [])
    headers = [h or f"Column {i + 1}" for i, h in enumerate(rows[0])]
    width = max(len(headers), *(len(r) for r in rows))
    headers += [f"Column {i + 1}" for i in range(len(headers), width)]
    body = [r + [""] * (width - len(r)) for r in rows[1 : MAX_ROWS + 1]]
    return Table(headers, body, origin, sheets or [])


_KV = re.compile(r"^\s*([A-Za-z][\w .#/()'-]{0,40}?)\s*[:=]\s*(.*)$")


def parse_text(text: str) -> Table:
    """A table from pasted text: copied Excel cells, CSV, a pipe table, or 'Field: value' records."""
    text = (text or "").replace("\r\n", "\n").strip("\n")
    lines = [ln for ln in text.split("\n") if ln.strip()]
    if not lines:
        return Table([], [])
    if sum("\t" in ln for ln in lines) >= max(1, len(lines) // 2):
        return _from_rows([ln.split("\t") for ln in lines], "text")
    if sum(ln.count("|") >= 1 for ln in lines) >= max(1, len(lines) // 2):
        rows = [[c.strip() for c in ln.strip().strip("|").split("|")] for ln in lines]
        rows = [r for r in rows if not all(re.fullmatch(r":?-{2,}:?", c or "--") for c in r)]  # markdown rule
        return _from_rows(rows, "text")
    kv = [_KV.match(ln) for ln in lines]
    if sum(bool(m) for m in kv) >= max(2, int(len(lines) * 0.6)):
        # "Name: Ali\nEmail: a@b.c\n\nName: Sara..." -> one record per block (or per repeat of the first field)
        records: list[dict[str, str]] = []
        cur: dict[str, str] = {}
        for raw in text.split("\n"):
            m = _KV.match(raw)
            if not raw.strip() or (m and m.group(1).strip() in cur):
                if cur:
                    records.append(cur)
                cur = {}
            if m:
                cur[m.group(1).strip()] = m.group(2).strip()
        if cur:
            records.append(cur)
        headers: list[str] = []
        for r in records:
            headers += [k for k in r if k not in headers]
        return Table(headers, [[r.get(h, "") for h in headers] for r in records][:MAX_ROWS])
    try:
        dialect = csv.Sniffer().sniff("\n".join(lines[:20]), delimiters=",;")
        return _from_rows(list(csv.reader(io.StringIO("\n".join(lines)), dialect)), "text")
    except csv.Error:
        return _from_rows([[ln] for ln in lines], "text")


def load(source: str, sheet: str = "", resolve=None) -> Table:
    """A table from a file path (CSV/TSV/Excel, or any document Zuvo can read) or from pasted text."""
    src = (source or "").strip()
    path = None
    if src and "\n" not in src and len(src) < 400:
        p = resolve(src) if resolve else Path(src).expanduser()
        if p.is_file():
            path = p
    if path is None:
        return parse_text(src)
    ext = path.suffix.lower()
    if ext in (".csv", ".tsv", ".txt"):
        raw = path.read_bytes()
        for enc in ("utf-8-sig", "cp1252", "latin-1"):
            try:
                text = raw.decode(enc)
                break
            except UnicodeDecodeError:
                continue
        if ext == ".tsv":
            return _from_rows([ln.split("\t") for ln in text.splitlines()], str(path))
        t = parse_text(text)
        t.origin = str(path)
        return t
    if ext in (".xlsx", ".xlsm"):
        sheets = xlsx_sheets(path)
        names = list(sheets)
        if not names:
            return Table([], [], str(path))
        pick = next((n for n in names if n.lower() == sheet.strip().lower()), None) if sheet else None
        if pick is None:
            pick = next((n for n in names if _strip_empty(sheets[n])), names[0])
        return _from_rows(sheets[pick], f"{path} [{pick}]", names)
    text = docs.extract(path)  # PDF, Word, PowerPoint...: the agent extracts records from this text itself
    t = parse_text(text)
    t.origin = str(path)
    return t


# ------------------------------------------------------------------ column kinds and checking

_KINDS: list[tuple[str, re.Pattern]] = [
    ("email", re.compile(r"e-?mail", re.I)),
    ("phone", re.compile(r"phone|mobile|cell|contact (no|number)|whats ?app|tel\b|fax", re.I)),
    ("cnic", re.compile(r"\bcnic\b|national id|\bnic\b|id card", re.I)),
    ("date", re.compile(r"date|\bdob\b|birth|\bdue\b|joined|expiry|expires|issued", re.I)),
    ("amount", re.compile(r"\b(amount|price|total|cost|salary|fees?|balance|paid|rate|payment|tax|vat|subtotal)\b", re.I)),
    ("number", re.compile(r"\b(qty|quantity|count|units?|age)\b|number of", re.I)),
    ("url", re.compile(r"\burl\b|website|link|web ?site", re.I)),
    ("postcode", re.compile(r"post ?code|zip", re.I)),
    ("name", re.compile(r"^\s*(full|first|last|middle|customer|client|contact|person)?\s*name\s*$", re.I)),
]

EMAIL = re.compile(r"^[A-Za-z0-9._%+'-]+@[A-Za-z0-9-]+(\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,}$")
URL = re.compile(r"^(https?://)?[\w-]+(\.[\w-]+)+(/\S*)?$", re.I)
CNIC = re.compile(r"^\d{5}-?\d{7}-?\d$")
_DATE_FORMATS = (
    "%Y-%m-%d", "%d/%m/%Y", "%d-%m-%Y", "%d.%m.%Y", "%m/%d/%Y", "%d/%m/%y", "%m/%d/%y", "%Y/%m/%d",
    "%d %b %Y", "%d %B %Y", "%b %d, %Y", "%B %d, %Y", "%d-%b-%Y", "%d-%b-%y", "%b %d %Y", "%B %d %Y",
)


def column_kind(header: str) -> str:
    for kind, pat in _KINDS:
        if pat.search(header or ""):
            return kind
    return "text"


def parse_date(value: str, day_first: bool = True) -> dt.date | None:
    v = re.sub(r"(\d)(st|nd|rd|th)\b", r"\1", (value or "").strip())
    if re.fullmatch(r"\d{5}(\.0+)?", v):  # an Excel serial date that came through as a number
        n = int(float(v))
        if 20000 < n < 80000:
            return dt.date(1899, 12, 30) + dt.timedelta(days=n)
    fmts = _DATE_FORMATS if day_first else tuple(sorted(_DATE_FORMATS, key=lambda f: not f.startswith("%m")))
    for f in fmts:
        try:
            return dt.datetime.strptime(v, f).date()
        except ValueError:
            continue
    return None


def _amount(value: str) -> str | None:
    v = re.sub(r"(?i)\b(rs\.?|pkr|usd|eur|gbp|aed|inr|sar)\b|[$€£₹]|\s", "", value or "")
    neg = v.startswith("(") and v.endswith(")")
    v = v.strip("()")
    if re.fullmatch(r"-?\d{1,3}(,\d{3})+(\.\d+)?|-?\d+(\.\d+)?", v):
        num = v.replace(",", "")
        return ("-" if neg and not num.startswith("-") else "") + num
    if re.fullmatch(r"-?\d{1,3}(\.\d{3})+,\d{1,2}", v):  # 1.234,50 (European)
        return v.replace(".", "").replace(",", ".")
    return None


def _phone(value: str) -> str | None:
    digits = re.sub(r"[^\d+]", "", value or "")
    if digits.count("+") > 1 or ("+" in digits and not digits.startswith("+")):
        return None
    n = len(digits.lstrip("+"))
    return digits if 7 <= n <= 15 else None


@dataclass
class Issue:
    row: int  # 1-based data row (the header is row 0)
    column: str
    value: str
    problem: str
    fix: str = ""  # suggested replacement, when it is safe


def check(
    table: Table,
    required: list[str] | None = None,
    key: str = "",
    date_format: str = "%Y-%m-%d",
    day_first: bool = True,
) -> tuple[list[Issue], list[list[str]], dict]:
    """Problems in the table, a cleaned copy of its rows, and a summary.

    The cleaned copy only changes what is safe to change (spaces, formats); a value that is wrong (an email with
    no @, a missing required field) is reported, never invented.
    """
    headers = table.headers
    kinds = [column_kind(h) for h in headers]
    req = {_norm(r) for r in (required or [])}
    req_idx = [i for i, h in enumerate(headers) if _norm(h) in req]
    issues: list[Issue] = []
    cleaned: list[list[str]] = []
    changed = 0
    for n, row in enumerate(table.rows, start=1):
        out = []
        for i, raw in enumerate(row):
            col = headers[i] if i < len(headers) else f"Column {i + 1}"
            kind = kinds[i] if i < len(kinds) else "text"
            v = " ".join(str(raw).split())
            fixed = v  # stray and double spaces are tidied silently: not worth a line each
            if v:
                if kind == "email":
                    low = v.lower().replace(" ", "").rstrip(".")
                    if not EMAIL.match(low):
                        issues.append(Issue(n, col, raw, "not a valid email address"))
                    fixed = low
                elif kind == "phone":
                    p = _phone(v)
                    if p is None:
                        issues.append(Issue(n, col, raw, "not a phone number (expected 7 to 15 digits)"))
                    else:
                        fixed = p
                elif kind == "cnic":
                    d = re.sub(r"\D", "", v)
                    if not CNIC.match(v.replace(" ", "")) and len(d) != 13:
                        issues.append(Issue(n, col, raw, "CNIC should be 13 digits (12345-1234567-1)"))
                    elif len(d) == 13:
                        fixed = f"{d[:5]}-{d[5:12]}-{d[12]}"
                elif kind == "date":
                    d = parse_date(v, day_first)
                    if d is None:
                        issues.append(Issue(n, col, raw, "date not recognised"))
                    else:
                        fixed = d.strftime(date_format)
                        if d.year < 1900 or d.year > dt.date.today().year + 30:
                            issues.append(Issue(n, col, raw, f"unlikely year {d.year}"))
                elif kind == "amount":
                    a = _amount(v)
                    if a is None:
                        issues.append(Issue(n, col, raw, "not an amount"))
                    else:
                        fixed = a
                elif kind == "number":
                    if not re.fullmatch(r"-?\d+(\.\d+)?", v.replace(",", "")):
                        issues.append(Issue(n, col, raw, "not a number"))
                    else:
                        fixed = v.replace(",", "")
                elif kind == "url":
                    if not URL.match(v):
                        issues.append(Issue(n, col, raw, "not a web address"))
                elif kind == "name":
                    if re.search(r"\d", v):
                        issues.append(Issue(n, col, raw, "name contains digits"))
                    elif v.isupper() or v.islower():
                        fixed = " ".join(w[:1].upper() + w[1:].lower() if w.isalpha() else w for w in v.split(" "))
            elif i in req_idx:
                issues.append(Issue(n, col, "", "required but empty"))
            if fixed != raw:
                changed += 1
            out.append(fixed)
        for i in req_idx:  # required column missing from a short row
            if i >= len(row):
                issues.append(Issue(n, headers[i], "", "required but empty"))
        cleaned.append(out)

    # duplicates: by the key column when given (or an email/CNIC column), else whole rows
    k = next((i for i, h in enumerate(headers) if _norm(h) == _norm(key)), None) if key else None
    if k is None and not key:
        k = next((i for i, kd in enumerate(kinds) if kd in ("cnic", "email")), None)
    seen: dict[str, int] = {}
    for n, row in enumerate(cleaned, start=1):
        sig = (row[k].strip().lower() if k is not None and k < len(row) else "|".join(c.lower() for c in row))
        if not sig.strip("|"):
            continue
        if sig in seen:
            col = headers[k] if k is not None else "(whole row)"
            issues.append(Issue(n, col, row[k] if k is not None else "", f"duplicate of row {seen[sig]}"))
        else:
            seen[sig] = n
    missing_required = [r for r in (required or []) if _norm(r) not in {_norm(h) for h in headers}]
    summary = {
        "rows": len(table.rows),
        "columns": len(headers),
        "kinds": {h: kd for h, kd in zip(headers, kinds) if kd != "text"},
        "issues": len(issues),
        "rows_with_issues": len({i.row for i in issues}),
        "cells_cleaned": changed,
        "missing_required_columns": missing_required,
    }
    issues.sort(key=lambda i: (i.row, i.column))
    return issues, cleaned, summary


def report(issues: list[Issue], summary: dict, limit: int = 40) -> str:
    lines = [
        f"Checked {summary['rows']} rows x {summary['columns']} columns. "
        + (f"{summary['issues']} problem(s) in {summary['rows_with_issues']} row(s)." if issues else "No problems found.")
    ]
    if summary.get("kinds"):
        lines.append("Checked as: " + ", ".join(f"{h} = {k}" for h, k in summary["kinds"].items()))
    if summary.get("missing_required_columns"):
        lines.append("Missing required columns: " + ", ".join(summary["missing_required_columns"]))
    for i in issues[:limit]:
        shown = f" '{i.value}'" if i.value else ""
        lines.append(f"- row {i.row}, {i.column}{shown}: {i.problem}")
    if len(issues) > limit:
        lines.append(f"...and {len(issues) - limit} more.")
    if summary.get("cells_cleaned"):
        lines.append(f"{summary['cells_cleaned']} cell(s) can be tidied automatically (spaces, date/phone/amount formats).")
    return "\n".join(lines)


# ------------------------------------------------------------------ mapping fields onto a target's columns

_SYNONYMS = {
    "email": {"email", "e-mail", "emailaddress", "mail", "emailid"},
    "phone": {"phone", "phoneno", "phonenumber", "mobile", "mobileno", "cell", "contact", "contactno", "tel", "telephone", "whatsapp"},
    "name": {"name", "fullname", "customername", "clientname", "contactname"},
    "firstname": {"firstname", "givenname", "fname"},
    "lastname": {"lastname", "surname", "familyname", "lname"},
    "company": {"company", "companyname", "organisation", "organization", "business", "firm"},
    "address": {"address", "streetaddress", "addressline1", "street"},
    "city": {"city", "town"},
    "country": {"country", "nation"},
    "date": {"date", "invoicedate", "orderdate"},
    "amount": {"amount", "total", "totalamount", "value", "price", "grandtotal"},
    "invoice": {"invoice", "invoiceno", "invoicenumber", "invoiceid", "billno"},
    "cnic": {"cnic", "nic", "nationalid", "idcard", "cnicno"},
    "postcode": {"postcode", "zip", "zipcode", "postalcode"},
    "notes": {"notes", "note", "comments", "remarks", "description"},
}


def _norm(s: str) -> str:
    return re.sub(r"[^a-z0-9]", "", (s or "").lower().replace("number", "no").replace("#", "no"))


def _canon(s: str) -> str:
    n = _norm(s)
    for c, alts in _SYNONYMS.items():
        if n in {_norm(a) for a in alts} or n == c:
            return c
    return n


def match_columns(target: list[str], fields: list[str]) -> tuple[dict[str, str], list[str]]:
    """field -> target column, and the fields that fit no column."""
    by_norm = {_norm(t): t for t in target}
    by_canon = {_canon(t): t for t in target}
    out: dict[str, str] = {}
    left: list[str] = []
    for f in fields:
        col = by_norm.get(_norm(f)) or by_canon.get(_canon(f))
        if col and col not in out.values():
            out[f] = col
        else:
            left.append(f)
    return out, left


# ------------------------------------------------------------------ writing


def _xlsx_bytes(rows: list[list[str]], sheet: str = "Sheet1") -> bytes:
    """A minimal valid .xlsx (inline strings; numbers stored as numbers)."""

    def cell(ref: str, v: str) -> str:
        if re.fullmatch(r"-?\d{1,15}(\.\d+)?", v or "") and not (len(v) > 1 and v.startswith("0") and "." not in v):
            return f'<c r="{ref}"><v>{v}</v></c>'
        esc = html.escape(v or "", quote=False)
        return f'<c r="{ref}" t="inlineStr"><is><t xml:space="preserve">{esc}</t></is></c>'

    def col(i: int) -> str:
        s = ""
        i += 1
        while i:
            i, r = divmod(i - 1, 26)
            s = chr(65 + r) + s
        return s

    body = "".join(
        f'<row r="{r + 1}">' + "".join(cell(f"{col(c)}{r + 1}", str(v)) for c, v in enumerate(row)) + "</row>"
        for r, row in enumerate(rows)
    )
    ns = 'xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"'
    rel = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr(
            "[Content_Types].xml",
            '<?xml version="1.0" encoding="UTF-8"?><Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
            '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
            '<Default Extension="xml" ContentType="application/xml"/>'
            '<Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>'
            '<Override PartName="/xl/worksheets/sheet1.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
            "</Types>",
        )
        z.writestr(
            "_rels/.rels",
            '<?xml version="1.0" encoding="UTF-8"?><Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            f'<Relationship Id="rId1" Type="{rel}/officeDocument" Target="xl/workbook.xml"/></Relationships>',
        )
        z.writestr(
            "xl/workbook.xml",
            f'<?xml version="1.0" encoding="UTF-8"?><workbook {ns} xmlns:r="{rel}"><sheets>'
            f'<sheet name="{html.escape(sheet[:31])}" sheetId="1" r:id="rId1"/></sheets></workbook>',
        )
        z.writestr(
            "xl/_rels/workbook.xml.rels",
            '<?xml version="1.0" encoding="UTF-8"?><Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            f'<Relationship Id="rId1" Type="{rel}/worksheet" Target="worksheets/sheet1.xml"/></Relationships>',
        )
        z.writestr("xl/worksheets/sheet1.xml", f'<?xml version="1.0" encoding="UTF-8"?><worksheet {ns}><sheetData>{body}</sheetData></worksheet>')
    return buf.getvalue()


def write(path: Path, headers: list[str], rows: list[list[str]], sheet: str = "") -> str:
    """Append rows (already in the file's column order) to a CSV or Excel file, creating it with headers."""
    ext = path.suffix.lower()
    path.parent.mkdir(parents=True, exist_ok=True)
    exists = path.is_file() and path.stat().st_size > 0
    if ext in (".csv", ".tsv", ".txt"):
        delim = "\t" if ext == ".tsv" else ","
        if exists:
            raw = path.read_bytes()
            sep = "" if raw.endswith((b"\n", b"\r")) else "\r\n"
            with path.open("a", encoding="utf-8", newline="") as f:
                f.write(sep)
                csv.writer(f, delimiter=delim).writerows(rows)
        else:
            with path.open("w", encoding="utf-8-sig", newline="") as f:
                w = csv.writer(f, delimiter=delim)
                w.writerow(headers)
                w.writerows(rows)
        return "csv"
    if ext in (".xlsx", ".xlsm"):
        try:
            import openpyxl  # keeps the workbook's formatting, formulas and other sheets

            if exists:
                wb = openpyxl.load_workbook(path)
                ws = wb[sheet] if sheet and sheet in wb.sheetnames else wb.active
            else:
                wb = openpyxl.Workbook()
                ws = wb.active
                if sheet:
                    ws.title = sheet[:31]
                ws.append(headers)
            for r in rows:
                ws.append([_typed(v) for v in r])
            wb.save(path)
            return "openpyxl"
        except ImportError:
            pass
        existing: list[list[str]] = []
        title = sheet or "Sheet1"
        if exists:
            sheets = xlsx_sheets(path)
            if len(sheets) > 1:
                raise ValueError(
                    f"{path.name} has {len(sheets)} sheets; without the openpyxl package I can only safely add to "
                    "one-sheet workbooks. Run setup again (it installs openpyxl), or give me a CSV."
                )
            title = next(iter(sheets), title)
            existing = _strip_empty(next(iter(sheets.values()), []))
        all_rows = existing if existing else [headers]
        path.write_bytes(_xlsx_bytes(all_rows + rows, title))
        return "rewritten"
    raise ValueError("I can add rows to .csv, .tsv and .xlsx files. For Word or PDF, I'd fill the form on screen instead.")


def _typed(v: str):
    if re.fullmatch(r"-?\d{1,15}", v or "") and not (len(v) > 1 and v.startswith("0")):
        return int(v)
    if re.fullmatch(r"-?\d+\.\d+", v or ""):
        return float(v)
    return v
