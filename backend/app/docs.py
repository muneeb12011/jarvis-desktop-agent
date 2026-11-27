"""Read what is inside documents: PDF, Word, Excel, PowerPoint, OpenDocument, RTF and plain text.

Before this, read_file refused anything that wasn't plain text ("open it with open_path instead"), so
"what does my contract say about notice period?" or "find the invoice that mentions Ali" was impossible.

- Word/Excel/PowerPoint/OpenDocument are zip files of XML: read with the standard library, no packages.
- PDF uses pypdf when it is installed (requirements.txt) and falls back to a small built-in reader that
  handles the common case (text drawn with Tj/TJ in Flate-compressed streams).
- search() looks inside every document under a folder, newest first, with a time budget, and remembers
  extracted text per (path, size, mtime) so a second search over the same folder is fast.
"""

from __future__ import annotations

import html
import os
import re
import threading
import time
import zipfile
import zlib
from collections import OrderedDict
from dataclasses import dataclass
from pathlib import Path

TEXT_EXT = {
    ".txt", ".md", ".csv", ".tsv", ".log", ".json", ".xml", ".yaml", ".yml", ".ini", ".cfg", ".toml",
    ".py", ".js", ".ts", ".tsx", ".jsx", ".java", ".c", ".cpp", ".h", ".cs", ".go", ".rs", ".php", ".rb",
    ".html", ".htm", ".css", ".sql", ".sh", ".bat", ".ps1",
}
OFFICE_EXT = {".docx", ".xlsx", ".pptx", ".odt", ".ods", ".odp"}
DOC_EXT = TEXT_EXT | OFFICE_EXT | {".pdf", ".rtf"}

MAX_FILE_BYTES = 40 * 1024 * 1024
SKIP_DIRS = {
    "node_modules", ".git", "venv", ".venv", "__pycache__", "AppData", "$Recycle.Bin", "Windows",
    "Program Files", "Program Files (x86)", ".cache", "site-packages", "dist", "build",
}


class DocError(Exception):
    pass


# ------------------------------------------------------------------ extraction


def _xml_text(xml: str, para_tags: tuple[str, ...]) -> str:
    for tag in para_tags:
        xml = re.sub(rf"</{tag}>", "\n", xml)
    xml = re.sub(r"<w:tab/>|<a:tab/>|<text:tab/>", "\t", xml)
    xml = re.sub(r"<w:br/>|<a:br/>|<text:line-break/>", "\n", xml)
    text = re.sub(r"<[^>]+>", "", xml)
    text = html.unescape(text)
    return re.sub(r"\n{3,}", "\n\n", text).strip()


def _docx(z: zipfile.ZipFile) -> str:
    parts = ["word/document.xml"] + sorted(n for n in z.namelist() if re.match(r"word/(header|footer)\d*\.xml", n))
    out = []
    for name in parts:
        if name in z.namelist():
            out.append(_xml_text(z.read(name).decode("utf-8", "replace"), ("w:p",)))
    return "\n".join(t for t in out if t)


def _pptx(z: zipfile.ZipFile) -> str:
    slides = sorted(
        (n for n in z.namelist() if re.match(r"ppt/slides/slide\d+\.xml$", n)),
        key=lambda n: int(re.findall(r"\d+", n)[-1]),
    )
    out = []
    for i, name in enumerate(slides, 1):
        body = _xml_text(z.read(name).decode("utf-8", "replace"), ("a:p",))
        if body:
            out.append(f"[Slide {i}]\n{body}")
    return "\n\n".join(out)


def _xlsx(z: zipfile.ZipFile) -> str:
    names = z.namelist()
    shared: list[str] = []
    if "xl/sharedStrings.xml" in names:
        xml = z.read("xl/sharedStrings.xml").decode("utf-8", "replace")
        for si in re.findall(r"<si>(.*?)</si>", xml, re.S):
            shared.append(html.unescape(re.sub(r"<[^>]+>", "", si)))
    sheet_names = []
    if "xl/workbook.xml" in names:
        sheet_names = [html.unescape(n) for n in re.findall(r'<sheet [^>]*name="([^"]+)"', z.read("xl/workbook.xml").decode("utf-8", "replace"))]
    sheets = sorted(
        (n for n in names if re.match(r"xl/worksheets/sheet\d+\.xml$", n)),
        key=lambda n: int(re.findall(r"\d+", n)[-1]),
    )
    out = []
    for i, name in enumerate(sheets):
        xml = z.read(name).decode("utf-8", "replace")
        rows = []
        for row in re.findall(r"<row[^>]*>(.*?)</row>", xml, re.S):
            cells = []
            row = re.sub(r"<c\b[^>]*/>", "", row)  # empty cells
            for attrs, body in re.findall(r"<c\b([^>]*)>(.*?)</c>", row, re.S):
                v = re.search(r"<v>(.*?)</v>", body, re.S)
                inline = re.search(r"<t[^>]*>(.*?)</t>", body, re.S)
                if 't="s"' in attrs and v:
                    idx = int(v.group(1))
                    cells.append(shared[idx] if idx < len(shared) else "")
                elif inline:
                    cells.append(html.unescape(inline.group(1)))
                elif v:
                    cells.append(html.unescape(v.group(1)))
            if any(c.strip() for c in cells):
                rows.append("\t".join(cells))
        title = sheet_names[i] if i < len(sheet_names) else f"Sheet {i + 1}"
        if rows:
            out.append(f"[{title}]\n" + "\n".join(rows))
    return "\n\n".join(out)


def _odf(z: zipfile.ZipFile) -> str:
    return _xml_text(z.read("content.xml").decode("utf-8", "replace"), ("text:p", "text:h", "table:table-row"))


def _office(p: Path) -> str:
    try:
        with zipfile.ZipFile(p) as z:
            ext = p.suffix.lower()
            if ext == ".docx":
                return _docx(z)
            if ext == ".pptx":
                return _pptx(z)
            if ext == ".xlsx":
                return _xlsx(z)
            return _odf(z)
    except (zipfile.BadZipFile, KeyError) as e:
        raise DocError(f"{p.name} looks damaged or password-protected ({e}).") from e


def _rtf(raw: str) -> str:
    raw = re.sub(r"\\par[d]?\b", "\n", raw)
    raw = re.sub(r"\\'([0-9a-f]{2})", lambda m: bytes.fromhex(m.group(1)).decode("latin-1"), raw)
    raw = re.sub(r"\\[a-z]+-?\d* ?|[{}]", "", raw)
    return re.sub(r"\n{3,}", "\n\n", raw).strip()


# --- PDF

_PDF_STRING = re.compile(rb"\((?:\\.|[^\\)])*\)|<[0-9A-Fa-f\s]+>")


def _pdf_unescape(s: bytes) -> str:
    if s.startswith(b"<"):
        hexs = re.sub(rb"\s", b"", s[1:-1])
        if len(hexs) % 2:
            hexs += b"0"
        data = bytes.fromhex(hexs.decode())
        if data[:2] == b"\xfe\xff" or (len(data) % 2 == 0 and data[::2].count(0) > len(data) // 4):
            return data.decode("utf-16-be", "ignore")
        return data.decode("latin-1")
    body = s[1:-1]
    out = bytearray()
    i = 0
    esc = {b"n": b"\n", b"r": b"\r", b"t": b"\t", b"b": b"\b", b"f": b"\f", b"(": b"(", b")": b")", b"\\": b"\\"}
    while i < len(body):
        c = body[i:i + 1]
        if c == b"\\" and i + 1 < len(body):
            n = body[i + 1:i + 2]
            if n in esc:
                out += esc[n]
                i += 2
                continue
            m = re.match(rb"[0-7]{1,3}", body[i + 1:i + 4])
            if m:
                out.append(int(m.group(0), 8) & 0xFF)
                i += 1 + len(m.group(0))
                continue
            i += 2
            continue
        out += c
        i += 1
    if out[:2] == b"\xfe\xff":
        return bytes(out[2:]).decode("utf-16-be", "ignore")
    return bytes(out).decode("latin-1")


def _pdf_fallback(data: bytes) -> str:
    """Good enough for most PDFs made by Word, browsers and printers. Scanned PDFs have no text at all."""
    chunks = []
    for m in re.finditer(rb"stream\r?\n(.*?)\r?\nendstream", data, re.S):
        raw = m.group(1)
        try:
            raw = zlib.decompress(raw)
        except zlib.error:
            pass
        if b"BT" not in raw:
            continue
        for bt in re.findall(rb"BT(.*?)ET", raw, re.S):
            line = []
            for tok in re.finditer(rb"\[(.*?)\]\s*TJ|(\((?:\\.|[^\\)])*\)|<[0-9A-Fa-f\s]+>)\s*(?:Tj|'|\")|(T\*|Td|TD)", bt, re.S):
                if tok.group(1) is not None:
                    line.append("".join(_pdf_unescape(s) for s in _PDF_STRING.findall(tok.group(1))))
                elif tok.group(2) is not None:
                    line.append(_pdf_unescape(tok.group(2)))
                else:
                    line.append("\n")
            text = "".join(line).strip()
            if text:
                chunks.append(text)
    text = "\n".join(chunks)
    return re.sub(r"[ \t]+", " ", re.sub(r"\n{3,}", "\n\n", text)).strip()


def _pdf(p: Path) -> str:
    try:
        from pypdf import PdfReader  # type: ignore[import-not-found]
    except Exception:
        PdfReader = None  # noqa: N806
    if PdfReader is not None:
        try:
            reader = PdfReader(str(p))
            if reader.is_encrypted:
                try:
                    reader.decrypt("")
                except Exception as e:
                    raise DocError(f"{p.name} is password-protected.") from e
            pages = []
            for i, page in enumerate(reader.pages, 1):
                t = (page.extract_text() or "").strip()
                if t:
                    pages.append(f"[Page {i}]\n{t}")
            if pages:
                return "\n\n".join(pages)
        except DocError:
            raise
        except Exception:
            pass  # fall through to the built-in reader
    data = p.read_bytes()
    if b"/Encrypt" in data[:4096] or b"/Encrypt" in data[-4096:]:
        raise DocError(f"{p.name} is encrypted; I can't read its text.")
    return _pdf_fallback(data)


def extract(path: str | Path) -> str:
    p = Path(path)
    if not p.is_file():
        raise DocError(f"No such file: {p}")
    size = p.stat().st_size
    if size > MAX_FILE_BYTES:
        raise DocError(f"{p.name} is {size // (1024 * 1024)} MB; too big to read.")
    ext = p.suffix.lower()
    if ext == ".pdf":
        text = _pdf(p)
        if not text:
            raise DocError(f"{p.name} has no text layer (it's probably a scan). Open it and ask me to read the screen.")
        return text
    if ext in OFFICE_EXT:
        return _office(p)
    if ext == ".rtf":
        return _rtf(p.read_text("latin-1", errors="replace"))
    if ext == ".doc" or ext == ".xls" or ext == ".ppt":
        raise DocError(f"{p.name} is an old Office format. Save it as {ext}x and I can read it.")
    return p.read_text("utf-8", errors="replace")


def is_document(path: str | Path) -> bool:
    return Path(path).suffix.lower() in DOC_EXT


# ------------------------------------------------------------------ search


@dataclass
class Hit:
    path: Path
    mtime: float
    score: int
    snippets: list[str]


_cache: OrderedDict[tuple[str, int, float], str] = OrderedDict()
_cache_lock = threading.Lock()
_CACHE_MAX = 400


def _cached_text(p: Path, st: os.stat_result) -> str:
    key = (str(p), st.st_size, st.st_mtime)
    with _cache_lock:
        if key in _cache:
            _cache.move_to_end(key)
            return _cache[key]
    try:
        text = extract(p)
    except Exception:
        text = ""
    with _cache_lock:
        _cache[key] = text
        while len(_cache) > _CACHE_MAX:
            _cache.popitem(last=False)
    return text


def _terms(query: str) -> list[str]:
    quoted = re.findall(r'"([^"]+)"', query)
    rest = re.sub(r'"[^"]+"', " ", query)
    stop = {"the", "a", "an", "of", "in", "on", "for", "to", "and", "or", "is", "my", "me", "that", "with", "about", "which", "file", "document"}
    words = [w for w in re.findall(r"[\w@.'-]{2,}", rest.lower()) if w not in stop]
    return [q.lower() for q in quoted] + words


def _snippets(text: str, terms: list[str], n: int = 2, width: int = 90) -> list[str]:
    low = text.lower()
    out: list[str] = []
    for t in terms:
        i = low.find(t)
        if i < 0:
            continue
        a, b = max(0, i - width), min(len(text), i + len(t) + width)
        snip = " ".join(text[a:b].split())
        if not any(snip[:40] in s for s in out):
            out.append(("..." if a else "") + snip + ("..." if b < len(text) else ""))
        if len(out) >= n:
            break
    return out


def search(query: str, roots: list[Path], limit: int = 8, budget_s: float = 12.0,
           exts: set[str] | None = None) -> tuple[list[Hit], bool]:
    """Return (hits best first, finished_in_time)."""
    terms = _terms(query)
    if not terms:
        return [], True
    exts = exts or DOC_EXT
    files: list[tuple[float, Path, os.stat_result]] = []
    deadline = time.monotonic() + budget_s
    for root in roots:
        if not root.is_dir():
            continue
        for dirpath, dirnames, filenames in os.walk(root):
            dirnames[:] = [d for d in dirnames if d not in SKIP_DIRS and not d.startswith(".")]
            for name in filenames:
                if Path(name).suffix.lower() not in exts:
                    continue
                fp = Path(dirpath) / name
                try:
                    st = fp.stat()
                except OSError:
                    continue
                if st.st_size <= MAX_FILE_BYTES:
                    files.append((st.st_mtime, fp, st))
            if len(files) > 20000 or time.monotonic() > deadline:
                break
    files.sort(key=lambda x: x[0], reverse=True)

    hits: list[Hit] = []
    complete = True
    for mtime, fp, st in files:
        if time.monotonic() > deadline:
            complete = False
            break
        name_low = fp.name.lower()
        text = _cached_text(fp, st)
        low = text.lower()
        score = 0
        for t in terms:
            if t in name_low:
                score += 5
            c = low.count(t)
            if c:
                score += 3 + min(c, 10)
        if score and all(t in low or t in name_low for t in terms):
            score += 10  # every word present
        if score:
            hits.append(Hit(fp, mtime, score, _snippets(text, terms)))
    hits.sort(key=lambda h: (h.score, h.mtime), reverse=True)
    return hits[: max(1, limit)], complete
