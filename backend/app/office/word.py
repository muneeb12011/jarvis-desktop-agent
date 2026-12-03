"""
Word documents built natively with python-docx (OFFICE-SALES.md).

build(path, title, blocks)   a finished document from blocks (see office/__init__.py), with the business letterhead
fill_template(template, ...) a copy of the user's own .docx with every {{placeholder}} replaced (body, tables,
                             headers and footers; placeholders split across Word's formatting runs are handled)
read_blocks(path)            a .docx back as blocks (used to render a PDF when Word isn't installed)
"""

from __future__ import annotations

import logging
import re
from pathlib import Path

from . import business, normalize_rows, to_number

logger = logging.getLogger(__name__)
_PLACEHOLDER = re.compile(r"\{\{\s*([^{}]+?)\s*\}\}")
_BOLD = re.compile(r"\*\*(.+?)\*\*")


def available() -> bool:
    try:
        import docx  # noqa: F401

        return True
    except Exception:
        return False


def _runs(par, text: str, size=None, bold=False, color=None) -> None:
    from docx.shared import Pt, RGBColor

    parts = _BOLD.split(str(text or ""))
    for i, part in enumerate(parts):
        if not part:
            continue
        run = par.add_run(part)
        run.bold = bold or (i % 2 == 1)
        if size:
            run.font.size = Pt(size)
        if color:
            run.font.color.rgb = RGBColor.from_string(color)


def _letterhead(doc) -> None:
    from docx.enum.text import WD_ALIGN_PARAGRAPH
    from docx.shared import Cm

    p = business.profile()
    if not p.get("company"):
        return
    head = doc.sections[0].header
    par = head.paragraphs[0]
    logo = business.logo_path()
    if logo:
        try:
            par.add_run().add_picture(str(logo), height=Cm(1.4))
            par = head.add_paragraph()
        except Exception:
            logger.debug("logo not added", exc_info=True)
    _runs(par, p["company"], size=15, bold=True, color="111827")
    if p.get("tagline"):
        _runs(head.add_paragraph(), p["tagline"], size=9, color="6B7280")
    for line in business.header_lines():
        q = head.add_paragraph()
        _runs(q, line, size=8.5, color="6B7280")
    if p.get("footer"):
        f = doc.sections[0].footer.paragraphs[0]
        f.alignment = WD_ALIGN_PARAGRAPH.CENTER
        _runs(f, p["footer"], size=8, color="6B7280")


def _table(doc, block: dict) -> None:
    from docx.enum.text import WD_ALIGN_PARAGRAPH
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn

    cols = [str(c) for c in (block.get("columns") or [])]
    rows = normalize_rows(cols, block.get("rows") or [])
    if not cols:
        return
    t = doc.add_table(rows=1, cols=len(cols))
    t.style = "Table Grid"
    numeric = [all(to_number(r[j]) is not None for r in rows if str(r[j] or "").strip()) and any(str(r[j] or "").strip() for r in rows) for j in range(len(cols))]
    for j, c in enumerate(cols):
        cell = t.rows[0].cells[j]
        cell.text = ""
        _runs(cell.paragraphs[0], c, bold=True, color="FFFFFF")
        shade = OxmlElement("w:shd")
        shade.set(qn("w:val"), "clear")
        shade.set(qn("w:fill"), "1F2937")
        cell._tc.get_or_add_tcPr().append(shade)
    for r in rows:
        cells = t.add_row().cells
        for j, v in enumerate(r):
            cells[j].text = _fmt(v)
            if numeric[j]:
                cells[j].paragraphs[0].alignment = WD_ALIGN_PARAGRAPH.RIGHT
    totals = [c for c in (block.get("totals") or []) if c in cols]
    if totals and rows:
        cells = t.add_row().cells
        _runs(cells[0].paragraphs[0], "Total", bold=True)
        for c in totals:
            j = cols.index(c)
            s = sum(x for x in (to_number(r[j]) for r in rows) if x is not None)
            cells[j].text = ""
            _runs(cells[j].paragraphs[0], f"{s:,.2f}", bold=True)
            cells[j].paragraphs[0].alignment = WD_ALIGN_PARAGRAPH.RIGHT


def _fmt(v) -> str:
    if isinstance(v, float):
        return f"{v:,.2f}"
    return "" if v is None else str(v)


def build(path: Path, title: str = "", blocks: list[dict] | None = None, letterhead: bool = True, subtitle: str = "") -> dict:
    path = Path(path)
    from docx import Document
    from docx.shared import Cm, Pt

    doc = Document()
    st = doc.styles["Normal"]
    st.font.name = "Calibri"
    st.font.size = Pt(10.5)
    for s in doc.sections:
        s.left_margin = s.right_margin = Cm(2.2)
        s.top_margin = Cm(2.0)
    if letterhead:
        _letterhead(doc)
    if title:
        doc.add_heading(title, level=0)
    if subtitle:
        _runs(doc.add_paragraph(), subtitle, color="6B7280")
    counts: dict[str, int] = {}
    for b in blocks or []:
        if not isinstance(b, dict):
            continue
        kind = str(b.get("type") or "paragraph")
        counts[kind] = counts.get(kind, 0) + 1
        if kind == "heading":
            doc.add_heading(str(b.get("text", "")), level=max(1, min(int(b.get("level", 1) or 1), 3)))
        elif kind in ("bullets", "numbered"):
            style = "List Bullet" if kind == "bullets" else "List Number"
            for item in b.get("items") or []:
                _runs(doc.add_paragraph(style=style), str(item))
        elif kind == "table":
            _table(doc, b)
            doc.add_paragraph()
        elif kind == "kv":
            items = b.get("items") or {}
            pairs = items.items() if isinstance(items, dict) else [tuple(x)[:2] for x in items if isinstance(x, (list, tuple)) and len(x) >= 2]
            for k, v in pairs:
                par = doc.add_paragraph()
                _runs(par, f"{k}: ", bold=True)
                _runs(par, str(v))
        elif kind == "image":
            from ..platform_utils import resolve_path

            p = resolve_path(str(b.get("path", "")))
            if p.is_file():
                doc.add_picture(str(p), width=Cm(float(b.get("width_cm") or 14)))
        elif kind == "page_break":
            doc.add_page_break()
        elif kind == "signature":
            doc.add_paragraph()
            doc.add_paragraph("_" * 28)
            name = b.get("name") or business.profile().get("signature", "")
            if name:
                _runs(doc.add_paragraph(), str(name), bold=True)
            if b.get("title"):
                doc.add_paragraph(str(b["title"]))
        elif kind == "note":
            _runs(doc.add_paragraph(), str(b.get("text", "")), size=9, color="6B7280")
        else:
            _runs(doc.add_paragraph(), str(b.get("text", "")))
    path.parent.mkdir(parents=True, exist_ok=True)
    doc.save(path)
    return {"path": str(path), "blocks": counts}


# ------------------------------------------------------------------ templates


def _replace_in_paragraph(par, values: dict, missing: set[str]) -> int:
    """Replace {{key}} even when Word split it over several runs: the text is rebuilt into the first run."""
    full = "".join(r.text for r in par.runs)
    if "{{" not in full:
        return 0
    n = 0

    def sub(m: re.Match) -> str:
        nonlocal n
        key = m.group(1).strip()
        for k, v in values.items():
            if str(k).strip().lower() == key.lower():
                n += 1
                return "" if v is None else str(v)
        missing.add(key)
        return m.group(0)

    new = _PLACEHOLDER.sub(sub, full)
    if n and par.runs:
        par.runs[0].text = new
        for r in par.runs[1:]:
            r.text = ""
    return n


def _paragraphs(doc):
    yield from doc.paragraphs
    for t in doc.tables:
        for row in t.rows:
            for cell in row.cells:
                yield from cell.paragraphs
    for s in doc.sections:
        for part in (s.header, s.footer):
            yield from part.paragraphs
            for t in part.tables:
                for row in t.rows:
                    for cell in row.cells:
                        yield from cell.paragraphs


def placeholders(template: Path) -> list[str]:
    from docx import Document

    doc = Document(str(template))
    found: list[str] = []
    for par in _paragraphs(doc):
        for m in _PLACEHOLDER.finditer("".join(r.text for r in par.runs)):
            if m.group(1).strip() not in found:
                found.append(m.group(1).strip())
    return found


def fill_template(template: Path, out: Path, values: dict) -> dict:
    from docx import Document

    doc = Document(str(template))
    missing: set[str] = set()
    n = sum(_replace_in_paragraph(p, values, missing) for p in _paragraphs(doc))
    out.parent.mkdir(parents=True, exist_ok=True)
    doc.save(out)
    return {"path": str(out), "replaced": n, "missing": sorted(missing)}


def read_blocks(path: Path) -> tuple[str, list[dict]]:
    """A .docx as (title, blocks): headings, paragraphs, lists and tables, in order."""
    from docx import Document

    doc = Document(str(path))
    blocks: list[dict] = []
    title = ""
    body = doc.element.body
    tables = iter(doc.tables)
    pars = {p._p: p for p in doc.paragraphs}
    for child in body.iterchildren():
        tag = child.tag.rsplit("}", 1)[-1]
        if tag == "p" and child in pars:
            p = pars[child]
            text = p.text.strip()
            if not text:
                continue
            style = (p.style.name or "").lower() if p.style is not None else ""
            if style == "title" and not title:
                title = text
            elif style.startswith("heading"):
                lvl = int(re.sub(r"\D", "", style) or 1)
                blocks.append({"type": "heading", "text": text, "level": lvl})
            elif "list" in style:
                kind = "numbered" if "number" in style else "bullets"
                if blocks and blocks[-1]["type"] == kind:
                    blocks[-1]["items"].append(text)
                else:
                    blocks.append({"type": kind, "items": [text]})
            else:
                blocks.append({"type": "paragraph", "text": text})
        elif tag == "tbl":
            t = next(tables, None)
            if t is None:
                continue
            grid = [[c.text.strip() for c in r.cells] for r in t.rows]
            if grid:
                blocks.append({"type": "table", "columns": grid[0], "rows": grid[1:]})
    return title, blocks
