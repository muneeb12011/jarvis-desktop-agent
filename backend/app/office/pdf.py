"""
PDF files (OFFICE-SALES.md): made with reportlab, read and changed with pypdf / pdfplumber.

build(path, title, blocks)  the same blocks as word.py, laid out as a clean A4 PDF with the business letterhead
convert(src, out)           Word/Excel/CSV to PDF: Microsoft Office itself when installed (exact), else Zuvo's own
                            renderer (Word -> blocks -> PDF, Excel/CSV -> table pages)
merge / split / text / tables / fill_form / info   everyday PDF chores
"""

from __future__ import annotations

import logging
import re
from pathlib import Path

from . import business, normalize_rows, to_number

logger = logging.getLogger(__name__)
_BOLD = re.compile(r"\*\*(.+?)\*\*")


def available() -> bool:
    try:
        import reportlab  # noqa: F401

        return True
    except Exception:
        return False


def _esc(text: str) -> str:
    s = str(text or "").replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    return _BOLD.sub(r"<b>\1</b>", s).replace("\n", "<br/>")


def _styles():
    from reportlab.lib import colors
    from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet

    ss = getSampleStyleSheet()
    base = ParagraphStyle("zBody", parent=ss["BodyText"], fontName="Helvetica", fontSize=10, leading=14)
    return {
        "body": base,
        "title": ParagraphStyle("zTitle", parent=base, fontName="Helvetica-Bold", fontSize=18, leading=22, spaceAfter=6),
        "sub": ParagraphStyle("zSub", parent=base, textColor=colors.HexColor("#6B7280"), spaceAfter=10),
        "h1": ParagraphStyle("zH1", parent=base, fontName="Helvetica-Bold", fontSize=13.5, leading=18, spaceBefore=10, spaceAfter=4),
        "h2": ParagraphStyle("zH2", parent=base, fontName="Helvetica-Bold", fontSize=11.5, leading=15, spaceBefore=8, spaceAfter=3),
        "h3": ParagraphStyle("zH3", parent=base, fontName="Helvetica-Bold", fontSize=10.5, leading=14, spaceBefore=6, spaceAfter=2),
        "note": ParagraphStyle("zNote", parent=base, fontSize=8.5, leading=11, textColor=colors.HexColor("#6B7280")),
        "cell": ParagraphStyle("zCell", parent=base, fontSize=8.5, leading=10.5),
        "cellr": ParagraphStyle("zCellR", parent=base, fontSize=8.5, leading=10.5, alignment=2),
        "head": ParagraphStyle("zHead", parent=base, fontSize=8.5, leading=10.5, fontName="Helvetica-Bold", textColor=colors.white),
    }


def _page_decor(canvas, doc) -> None:
    """Letterhead on every page (company name, contact line) and 'Page n' at the bottom."""
    from reportlab.lib import colors
    from reportlab.lib.units import cm

    p = business.profile()
    w, h = doc.pagesize
    canvas.saveState()
    if p.get("company") and getattr(doc, "zuvo_letterhead", True):
        x = doc.leftMargin
        logo = business.logo_path()
        if logo:
            try:
                canvas.drawImage(str(logo), x, h - 2.0 * cm, width=1.3 * cm, height=1.3 * cm, preserveAspectRatio=True, mask="auto")
                x += 1.6 * cm
            except Exception:
                pass
        canvas.setFont("Helvetica-Bold", 13)
        canvas.setFillColor(colors.HexColor("#111827"))
        canvas.drawString(x, h - 1.25 * cm, p["company"][:80])
        canvas.setFont("Helvetica", 7.8)
        canvas.setFillColor(colors.HexColor("#6B7280"))
        for i, line in enumerate(business.header_lines()[:3]):
            canvas.drawString(x, h - 1.7 * cm - i * 0.33 * cm, line[:140])
        canvas.setStrokeColor(colors.HexColor("#D1D5DB"))
        canvas.line(doc.leftMargin, h - 2.75 * cm, w - doc.rightMargin, h - 2.75 * cm)
    canvas.setFont("Helvetica", 7.5)
    canvas.setFillColor(colors.HexColor("#9CA3AF"))
    foot = p.get("footer", "")
    if foot:
        canvas.drawCentredString(w / 2, 1.0 * cm, foot[:150])
    canvas.drawRightString(w - doc.rightMargin, 1.0 * cm, f"Page {doc.page}")
    canvas.restoreState()


def table_flowable(columns: list, rows: list, totals: list | None = None, widths: list | None = None, avail: float = 0):
    from reportlab.lib import colors
    from reportlab.platypus import Paragraph, Table, TableStyle

    st = _styles()
    cols = [str(c) for c in columns]
    data_rows = normalize_rows(cols, rows)
    numeric = [bool(data_rows) and all(to_number(r[j]) is not None for r in data_rows if str(r[j] if r[j] is not None else "").strip())
               and any(str(r[j] if r[j] is not None else "").strip() for r in data_rows) for j in range(len(cols))]
    data = [[Paragraph(_esc(c), st["head"]) for c in cols]]
    for r in data_rows:
        data.append([Paragraph(_esc(_fmt(v)), st["cellr"] if numeric[j] else st["cell"]) for j, v in enumerate(r)])
    tot = [c for c in (totals or []) if c in cols]
    if tot and data_rows:
        line = [Paragraph("<b>Total</b>", st["cell"])] + [Paragraph("", st["cell"]) for _ in cols[1:]]
        for c in tot:
            j = cols.index(c)
            s = sum(x for x in (to_number(r[j]) for r in data_rows) if x is not None)
            line[j] = Paragraph(f"<b>{s:,.2f}</b>", st["cellr"])
        data.append(line)
    if not widths and avail:
        lens = [max([len(str(c))] + [len(_fmt(r[j])) for r in data_rows[:200]]) for j, c in enumerate(cols)]
        lens = [min(max(n, 4), 40) for n in lens]
        total = sum(lens) or 1
        widths = [avail * n / total for n in lens]
    t = Table(data, colWidths=widths, repeatRows=1)
    style = [
        ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#1F2937")),
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("LINEBELOW", (0, 0), (-1, -1), 0.25, colors.HexColor("#E5E7EB")),
        ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#F9FAFB")]),
        ("TOPPADDING", (0, 0), (-1, -1), 3), ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
    ]
    if tot and data_rows:
        style.append(("BACKGROUND", (0, -1), (-1, -1), colors.HexColor("#E5E7EB")))
    t.setStyle(TableStyle(style))
    return t


def _fmt(v) -> str:
    if isinstance(v, float):
        return f"{v:,.2f}"
    if v is None:
        return ""
    return str(v)


def flowables(title: str, blocks: list[dict], subtitle: str = "", avail: float = 450) -> list:
    from reportlab.lib.units import cm
    from reportlab.platypus import Image, ListFlowable, ListItem, PageBreak, Paragraph, Spacer

    st = _styles()
    out: list = []
    if title:
        out.append(Paragraph(_esc(title), st["title"]))
    if subtitle:
        out.append(Paragraph(_esc(subtitle), st["sub"]))
    for b in blocks or []:
        if not isinstance(b, dict):
            continue
        kind = str(b.get("type") or "paragraph")
        if kind == "heading":
            lvl = max(1, min(int(b.get("level", 1) or 1), 3))
            out.append(Paragraph(_esc(b.get("text", "")), st[f"h{lvl}"]))
        elif kind in ("bullets", "numbered"):
            items = [ListItem(Paragraph(_esc(i), st["body"])) for i in (b.get("items") or [])]
            if items:
                out.append(ListFlowable(items, bulletType="bullet" if kind == "bullets" else "1", leftIndent=14))
        elif kind == "table":
            if b.get("columns"):
                out.append(table_flowable(b["columns"], b.get("rows") or [], b.get("totals"), avail=avail))
                out.append(Spacer(1, 8))
        elif kind == "kv":
            items = b.get("items") or {}
            pairs = items.items() if isinstance(items, dict) else [tuple(x)[:2] for x in items if isinstance(x, (list, tuple)) and len(x) >= 2]
            for k, v in pairs:
                out.append(Paragraph(f"<b>{_esc(k)}:</b> {_esc(v)}", st["body"]))
        elif kind == "image":
            from ..platform_utils import resolve_path

            p = resolve_path(str(b.get("path", "")))
            if p.is_file():
                w = float(b.get("width_cm") or 14) * cm
                img = Image(str(p))
                ratio = img.imageHeight / float(img.imageWidth or 1)
                img.drawWidth, img.drawHeight = w, w * ratio
                out.append(img)
        elif kind == "page_break":
            out.append(PageBreak())
        elif kind == "signature":
            out.append(Spacer(1, 26))
            out.append(Paragraph("_" * 34, st["body"]))
            name = b.get("name") or business.profile().get("signature", "")
            if name:
                out.append(Paragraph(f"<b>{_esc(name)}</b>", st["body"]))
            if b.get("title"):
                out.append(Paragraph(_esc(b["title"]), st["note"]))
        elif kind == "note":
            out.append(Paragraph(_esc(b.get("text", "")), st["note"]))
        else:
            out.append(Paragraph(_esc(b.get("text", "")), st["body"]))
            out.append(Spacer(1, 4))
    return out


def build(path: Path, title: str = "", blocks: list[dict] | None = None, letterhead: bool = True, subtitle: str = "",
          landscape: bool = False) -> dict:
    path = Path(path)
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.pagesizes import landscape as land
    from reportlab.lib.units import cm
    from reportlab.platypus import SimpleDocTemplate

    size = land(A4) if landscape else A4
    has_head = letterhead and bool(business.profile().get("company"))
    doc = SimpleDocTemplate(str(path), pagesize=size, leftMargin=1.8 * cm, rightMargin=1.8 * cm,
                            topMargin=(3.2 if has_head else 1.8) * cm, bottomMargin=1.8 * cm,
                            title=title or path.stem, author=business.profile().get("company") or "Zuvo")
    doc.zuvo_letterhead = letterhead
    path.parent.mkdir(parents=True, exist_ok=True)
    doc.build(flowables(title, blocks or [], subtitle, avail=doc.width), onFirstPage=_page_decor, onLaterPages=_page_decor)
    return {"path": str(path), "pages": pages(path)}


def from_table(path: Path, title: str, columns: list, rows: list, totals: list | None = None, subtitle: str = "") -> dict:
    wide = len(columns) > 6
    return build(path, title, [{"type": "table", "columns": columns, "rows": rows, "totals": totals or []}],
                 subtitle=subtitle, landscape=wide)


# ------------------------------------------------------------------ convert


def convert(src: Path, out: Path) -> dict:
    """Word / Excel / CSV / text to PDF. Office does it exactly when installed; otherwise Zuvo's own layout."""
    from . import com

    ext = src.suffix.lower()
    if ext in (".docx", ".doc", ".rtf", ".xlsx", ".xlsm", ".xls") and com.office_ok():
        done = com.export_pdf(src, out)
        if done:
            return {"path": str(out), "pages": pages(out), "how": done}
    if ext == ".docx":
        from . import word

        title, blocks = word.read_blocks(src)
        res = build(out, title, blocks, letterhead=False)
        return {**res, "how": "Zuvo's layout (Word isn't available, so fonts and spacing may differ)"}
    if ext in (".xlsx", ".xlsm", ".csv"):
        from .. import dataentry

        t = dataentry.load(str(src))
        res = from_table(out, src.stem, t.headers, t.rows)
        return {**res, "how": "Zuvo's table layout (Excel isn't available)"}
    if ext in (".txt", ".md"):
        text = src.read_text(encoding="utf-8", errors="replace")
        blocks = [{"type": "paragraph", "text": p} for p in re.split(r"\n\s*\n", text) if p.strip()]
        return {**build(out, src.stem, blocks, letterhead=False), "how": "text"}
    raise ValueError(f"I can't turn a {ext or 'file'} file into a PDF.")


# ------------------------------------------------------------------ chores


def pages(path: Path) -> int:
    try:
        from pypdf import PdfReader

        return len(PdfReader(str(path)).pages)
    except Exception:
        return 0


def merge(paths: list[Path], out: Path) -> dict:
    from pypdf import PdfWriter

    w = PdfWriter()
    for p in paths:
        w.append(str(p))
    out.parent.mkdir(parents=True, exist_ok=True)
    with open(out, "wb") as f:
        w.write(f)
    return {"path": str(out), "pages": pages(out), "files": len(paths)}


def _ranges(spec: str, total: int) -> list[tuple[int, int]]:
    out = []
    for part in re.split(r"[,;]", spec or ""):
        part = part.strip()
        if not part:
            continue
        m = re.fullmatch(r"(\d+)\s*-\s*(\d+|end)", part, re.I)
        if m:
            a = int(m.group(1))
            b = total if m.group(2).lower() == "end" else int(m.group(2))
        elif part.isdigit():
            a = b = int(part)
        else:
            raise ValueError(f"'{part}' isn't a page range (use 1-3, 5, 7-end).")
        a, b = max(1, a), min(total, b)
        if a <= b:
            out.append((a, b))
    return out


def split(src: Path, out_dir: Path, ranges: str = "") -> dict:
    """Each range to its own file ('1-2, 3-end'); no ranges = one file per page."""
    from pypdf import PdfReader, PdfWriter

    r = PdfReader(str(src))
    total = len(r.pages)
    rs = _ranges(ranges, total) if ranges else [(i, i) for i in range(1, total + 1)]
    out_dir.mkdir(parents=True, exist_ok=True)
    made = []
    for a, b in rs:
        w = PdfWriter()
        for i in range(a - 1, b):
            w.add_page(r.pages[i])
        name = out_dir / (f"{src.stem} p{a}.pdf" if a == b else f"{src.stem} p{a}-{b}.pdf")
        with open(name, "wb") as f:
            w.write(f)
        made.append(str(name))
    return {"files": made, "pages": total}


def text(src: Path, max_chars: int = 20000) -> str:
    from .. import docs

    try:
        return docs.extract(src)[:max_chars]
    except Exception:
        return _pypdf_text(src)[:max_chars]


def _pypdf_text(src: Path) -> str:
    from pypdf import PdfReader

    return "\n\n".join((p.extract_text() or "") for p in PdfReader(str(src)).pages)


def tables(src: Path, max_tables: int = 20) -> list[dict]:
    """Tables found in a PDF as {"page", "columns", "rows"} (pdfplumber when installed)."""
    try:
        import pdfplumber
    except Exception:
        return []
    found = []
    with pdfplumber.open(str(src)) as pdf:
        for n, page in enumerate(pdf.pages, 1):
            raw = [t for t in (page.extract_tables() or []) if t and max(len(r) for r in t) >= 2]
            if not raw:
                grid = _word_table(page)
                raw = [grid] if grid else []
            for t in raw:
                grid = [[(c or "").strip().replace("\n", " ") for c in row] for row in t if row and any((c or "").strip() for c in row)]
                if len(grid) >= 2 and len(grid[0]) >= 2:
                    found.append({"page": n, "columns": grid[0], "rows": grid[1:]})
                if len(found) >= max_tables:
                    return found
    return found


def _word_table(page) -> list[list[str]]:
    """A table with no ruling lines (most made-by-software PDFs): words grouped into lines, then a header line whose
    words set the columns, then the lines under it that fill at least two of those columns."""
    try:
        words = page.extract_words(keep_blank_chars=False, use_text_flow=False)
    except Exception:  # noqa: BLE001
        return []
    lines: list[list[dict]] = []
    for w in sorted(words, key=lambda w: (round(w["top"]), w["x0"])):
        if lines and abs(lines[-1][0]["top"] - w["top"]) <= 3:
            lines[-1].append(w)
        else:
            lines.append([w])
    best: list[list[str]] = []
    for i, head in enumerate(lines):
        head = sorted(head, key=lambda w: w["x0"])
        # header words that sit close together are one column name ("Unit price")
        cols: list[dict] = []
        for w in head:
            if cols and w["x0"] - cols[-1]["x1"] < 6:
                cols[-1] = {"text": cols[-1]["text"] + " " + w["text"], "x0": cols[-1]["x0"], "x1": w["x1"]}
            else:
                cols.append({"text": w["text"], "x0": w["x0"], "x1": w["x1"]})
        if len(cols) < 2 or not all(any(ch.isalpha() for ch in c["text"]) for c in cols):
            continue
        rows: list[list[str]] = []
        for ln in lines[i + 1:]:
            cells = [""] * len(cols)
            for w in sorted(ln, key=lambda w: w["x0"]):
                k = max((j for j, c in enumerate(cols) if c["x0"] <= w["x0"] + 4), default=0)
                cells[k] = (cells[k] + " " + w["text"]).strip()
            if sum(1 for c in cells if c) < 2:
                break
            rows.append(cells)
        if len(rows) >= 2 and len(rows) + 1 > len(best):
            best = [[c["text"] for c in cols]] + rows
    return best


def form_fields(src: Path) -> dict:
    from pypdf import PdfReader

    fields = PdfReader(str(src)).get_fields() or {}
    return {k: (v.get("/V") if isinstance(v, dict) else "") for k, v in fields.items()}


def fill_form(src: Path, out: Path, values: dict) -> dict:
    from pypdf import PdfReader, PdfWriter

    r = PdfReader(str(src))
    names = list((r.get_fields() or {}).keys())
    w = PdfWriter()
    w.append(r)
    lower = {n.lower(): n for n in names}
    mapped = {}
    unknown = []
    for k, v in (values or {}).items():
        name = k if k in names else lower.get(str(k).lower())
        if name:
            mapped[name] = "" if v is None else str(v)
        else:
            unknown.append(str(k))
    for page in w.pages:
        w.update_page_form_field_values(page, mapped, auto_regenerate=False)
    w.set_need_appearances_writer(True)
    out.parent.mkdir(parents=True, exist_ok=True)
    with open(out, "wb") as f:
        w.write(f)
    return {"path": str(out), "filled": sorted(mapped), "unknown": unknown, "fields": names}
