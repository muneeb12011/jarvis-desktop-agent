"""Search inside your documents: "find the invoice that mentions Ali", "which PDF has my passport number"."""

from __future__ import annotations

import datetime as dt

from .. import docs
from ..platform_utils import resolve_path
from . import tool

DEFAULT_ROOTS = ("documents", "desktop", "downloads")

_KINDS = {
    "pdf": {".pdf"},
    "word": {".docx", ".odt", ".rtf"},
    "excel": {".xlsx", ".ods", ".csv"},
    "powerpoint": {".pptx", ".odp"},
    "text": docs.TEXT_EXT,
}


@tool(
    "search_documents",
    "Search INSIDE documents (PDF, Word, Excel, PowerPoint, text, code) for words or a phrase, not just file "
    "names. Looks in Documents, Desktop and Downloads unless you give a folder. Returns the best matching "
    "files with the lines that matched. Then use read_file to read one.",
    {
        "query": {"type": "string", "description": 'Words to find; put an exact phrase in quotes, e.g. "notice period"'},
        "folder": {"type": "string", "description": "Optional folder, e.g. 'D:/clients' or 'downloads'"},
        "kind": {"type": "string", "enum": ["any", "pdf", "word", "excel", "powerpoint", "text"]},
        "limit": {"type": "integer"},
    },
    ["query"],
    category="files",
)
def search_documents(query: str, folder: str = "", kind: str = "any", limit: int = 8) -> str:
    roots = [resolve_path(folder)] if folder else [resolve_path(r) for r in DEFAULT_ROOTS]
    roots = [r for r in roots if r.is_dir()]
    if not roots:
        return f"I couldn't find the folder {folder!r}." if folder else "I couldn't find your Documents, Desktop or Downloads folders."
    exts = _KINDS.get((kind or "any").lower())
    hits, complete = docs.search(query, roots, limit=max(1, min(int(limit or 8), 25)), exts=exts)
    where = ", ".join(str(r) for r in roots)
    if not hits:
        tail = "" if complete else " (I ran out of time before checking every file; give me a narrower folder)"
        return f"No documents in {where} mention {query!r}{tail}."
    lines = [f"Documents mentioning {query!r} (best first):"]
    for h in hits:
        when = dt.datetime.fromtimestamp(h.mtime).strftime("%Y-%m-%d")
        lines.append(f"- {h.path}  ({when})")
        for s in h.snippets:
            lines.append(f"    > {s}")
    if not complete:
        lines.append("(Stopped early to stay quick: older files weren't all checked. Name a folder to go deeper.)")
    return "\n".join(lines)
