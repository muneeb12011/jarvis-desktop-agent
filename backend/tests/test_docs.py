"""Reading and searching inside documents without any extra packages."""

import zipfile
import zlib

from app import docs
from app.tools.docs_tools import search_documents
from app.tools.files import read_file


def _zip(path, files):
    with zipfile.ZipFile(path, "w") as z:
        for name, body in files.items():
            z.writestr(name, body)
    return path


def make_docx(path, *paras):
    body = "".join(f"<w:p><w:r><w:t>{p}</w:t></w:r></w:p>" for p in paras)
    return _zip(path, {"word/document.xml": f'<w:document xmlns:w="x"><w:body>{body}</w:body></w:document>'})


def make_pdf(path, text):
    content = zlib.compress(f"BT /F1 12 Tf 72 712 Td ({text}) Tj T* (Second line) Tj ET".encode())
    data = (b"%PDF-1.4\n1 0 obj << /Length " + str(len(content)).encode() + b" /Filter /FlateDecode >>\nstream\n"
            + content + b"\nendstream\nendobj\n%%EOF")
    path.write_bytes(data)
    return path


def test_docx_text(tmp_path):
    p = make_docx(tmp_path / "a.docx", "Notice period is 30 days.", "Salary &amp; benefits")
    text = docs.extract(p)
    assert "Notice period is 30 days." in text and "Salary & benefits" in text


def test_xlsx_with_shared_strings_and_empty_cells(tmp_path):
    p = _zip(tmp_path / "b.xlsx", {
        "xl/workbook.xml": '<workbook><sheets><sheet name="Invoices" sheetId="1"/></sheets></workbook>',
        "xl/sharedStrings.xml": "<sst><si><t>Client</t></si><si><t>Ali Traders</t></si></sst>",
        "xl/worksheets/sheet1.xml": '<worksheet><sheetData><row r="1"><c r="A1" t="s"><v>0</v></c><c r="B1"/>'
        '<c r="C1"><v>42</v></c></row><row r="2"><c r="A2" t="s"><v>1</v></c></row></sheetData></worksheet>',
    })
    text = docs.extract(p)
    assert "[Invoices]" in text and "Client\t42" in text and "Ali Traders" in text


def test_pptx_slides_in_order(tmp_path):
    p = _zip(tmp_path / "c.pptx", {
        "ppt/slides/slide2.xml": "<p:sld><a:p><a:r><a:t>Second</a:t></a:r></a:p></p:sld>",
        "ppt/slides/slide10.xml": "<p:sld><a:p><a:r><a:t>Tenth</a:t></a:r></a:p></p:sld>",
        "ppt/slides/slide1.xml": "<p:sld><a:p><a:r><a:t>First</a:t></a:r></a:p></p:sld>",
    })
    text = docs.extract(p)
    assert text.index("First") < text.index("Second") < text.index("Tenth")


def test_pdf_builtin_reader(tmp_path):
    p = make_pdf(tmp_path / "d.pdf", "Invoice for Ali \\(paid\\)")
    text = docs.extract(p)
    assert "Invoice for Ali (paid)" in text and "Second line" in text


def test_pdf_without_text_is_explained(tmp_path):
    p = tmp_path / "scan.pdf"
    p.write_bytes(b"%PDF-1.4\n%%EOF")
    try:
        docs.extract(p)
        raise AssertionError("expected DocError")
    except docs.DocError as e:
        assert "scan" in str(e)


def test_read_file_reads_documents_and_pages_through(tmp_path):
    p = make_docx(tmp_path / "long.docx", "x" * 1200, "the end")
    first = read_file(str(p), max_chars=500)
    assert "start=500" in first
    rest = read_file(str(p), max_chars=5000, start=500)
    assert "the end" in rest


def test_search_documents_ranks_and_snippets(tmp_path):
    make_docx(tmp_path / "contract.docx", "The notice period is 30 days for both parties.")
    make_pdf(tmp_path / "invoice.pdf", "Invoice for Ali Traders")
    (tmp_path / "notes.txt").write_text("nothing to see")
    out = search_documents('"notice period"', folder=str(tmp_path))
    assert "contract.docx" in out and "notice period is 30 days" in out
    assert "invoice.pdf" not in out
    out = search_documents("ali", folder=str(tmp_path), kind="pdf")
    assert "invoice.pdf" in out
    assert "No documents" in search_documents("zebra", folder=str(tmp_path))
