"""
Sales reports from a batch or a sheet (OFFICE-SALES.md): Excel with the data, a summary by customer / product /
salesperson with live formulas and a chart, plus a PDF or Word summary with the headline numbers. The numbers in the
summary text are computed here in code (totals, counts, the biggest groups and their share), never written by a
model, so they always match the sheet.
"""

from __future__ import annotations

import datetime as dt
from pathlib import Path

from .. import dataentry
from ..office import business, guess_type, out_path, to_number
from . import batches


def load(source: str) -> tuple[str, list[str], list[list[str]]]:
    """(name, columns, rows) from a batch id ('last' = newest) or a file / pasted table."""
    src = (source or "last").strip()
    if src in ("last", "latest") or (src.startswith("b") and "-" in src and len(src) < 20 and "\\" not in src and "/" not in src):
        try:
            b = batches.get(src)
            cols, rows = batches.table(b)
            return b["name"], cols, rows
        except KeyError:
            pass
    from ..platform_utils import resolve_path

    t = dataentry.load(src, resolve=resolve_path)
    return Path(t.origin).stem if t.origin not in ("text", "records") else "records", t.headers, t.rows


def figures(cols: list[str], rows: list[list[str]], by: str, sums: list[str]) -> dict:
    j = cols.index(by)
    groups: dict[str, dict] = {}
    totals = {s: 0.0 for s in sums}
    for r in rows:
        key = (r[j] if j < len(r) else "").strip() or "(blank)"
        g = groups.setdefault(key, {"count": 0, **{s: 0.0 for s in sums}})
        g["count"] += 1
        for s in sums:
            k = cols.index(s)
            n = to_number(r[k] if k < len(r) else "") or 0.0
            g[s] += n
            totals[s] += n
    main = sums[0] if sums else None
    order = sorted(groups.items(), key=lambda kv: -(kv[1][main] if main else kv[1]["count"]))
    return {"groups": order, "totals": totals, "count": len(rows), "main": main}


def build(source: str = "last", by: str = "", sums: list[str] | None = None, title: str = "", excel: str = "",
          pdf: str = "", docx: str = "", top: int = 10) -> dict:
    name, cols, rows = load(source)
    if not cols or not rows:
        raise ValueError("There are no rows to report on.")
    kinds = {c: guess_type(c, [r[i] if i < len(r) else "" for r in rows]) for i, c in enumerate(cols)}
    sums = [s for s in (sums or []) if s in cols] or [c for c in cols if kinds[c] == "money"][:2] or \
        [c for c in cols if kinds[c] in ("number", "int")][:1]
    if not by or by not in cols:
        by = next((c for c in cols if dataentry._canon(c) in ("customer", "name", "company", "client", "product", "item")), "") \
            or next((c for c in cols if kinds[c] == "text"), cols[0])
    title = title or f"{name} report {dt.date.today():%d %b %Y}"
    fig = figures(cols, rows, by, sums)
    sym = business.profile().get("currency_symbol", "")
    money = (lambda v: business.money(v, sym)) if sums and kinds.get(sums[0]) == "money" else (lambda v: f"{v:,.2f}")
    lines = [f"{fig['count']} rows"]
    for s in sums:
        lines.append(f"total {s}: {money(fig['totals'][s])}")
    if fig["groups"]:
        k, g = fig["groups"][0]
        share = (g[fig["main"]] / fig["totals"][fig["main"]] * 100) if fig["main"] and fig["totals"][fig["main"]] else 0
        lines.append(f"biggest {by}: {k}" + (f" ({money(g[fig['main']])}, {share:.0f}%)" if fig["main"] else f" ({g['count']} rows)"))
    headline = "; ".join(lines) + "."
    made: list[str] = []
    if excel or not (pdf or docx):
        from ..office import excel as xl

        p = out_path(excel or title, ".xlsx")
        xl.build(p, [{"name": "Data", "columns": [{"name": c, "type": kinds[c]} for c in cols], "rows": rows,
                      "totals": sums, "summary": {"by": by, "sum": sums, "count": True, "sheet": f"By {by}"},
                      "chart": {"type": "bar", "title": f"{sums[0] if sums else 'Rows'} by {by}"}}])
        made.append(str(p))
    blocks = [
        {"type": "paragraph", "text": f"**{headline}**"},
        {"type": "heading", "text": f"By {by}", "level": 2},
        {"type": "table", "columns": [by] + [f"Total {s}" for s in sums] + ["Count"] + (["Share"] if fig["main"] else []),
         "rows": [[k] + [money(g[s]) for s in sums] + [str(g["count"])]
                  + ([f"{(g[fig['main']] / fig['totals'][fig['main']] * 100) if fig['totals'][fig['main']] else 0:.1f}%"] if fig["main"] else [])
                  for k, g in fig["groups"][:top]]},
    ]
    if len(fig["groups"]) > top:
        blocks.append({"type": "note", "text": f"Top {top} of {len(fig['groups'])}. The full list is in the Excel file."})
    if pdf:
        from ..office import pdf as pdfmod

        made.append(pdfmod.build(out_path(pdf, ".pdf"), title, blocks)["path"])
    if docx:
        from ..office import word

        made.append(word.build(out_path(docx, ".docx"), title, blocks)["path"])
    return {"title": title, "files": made, "headline": headline, "by": by, "sums": sums,
            "groups": [{by: k, **{s: round(g[s], 2) for s in sums}, "count": g["count"]} for k, g in fig["groups"][:top]]}
