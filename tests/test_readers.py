"""Each format reader, on small documents made in the test."""
import io

import pytest

from docs_to_text import ocr, readers
from docs_to_text.readers import Options, ReadProblem, read, sniff

from . import samples


def test_sniff_by_bytes_then_type_then_name():
    assert sniff(samples.pdf_bytes()) == "pdf"
    assert sniff(samples.docx_bytes()) == "docx"
    assert sniff(samples.pptx_bytes()) == "pptx"
    assert sniff(samples.xlsx_bytes()) == "xlsx"
    assert sniff(samples.epub_bytes()) == "epub"
    assert sniff(samples.png_bytes()) == "image"
    assert sniff(b"<!DOCTYPE html><html><body>x</body></html>") == "html"
    assert sniff(b"a,b\n1,2\n", "text/csv") == "csv"
    assert sniff(b"a;b\n1;2\n", "application/octet-stream", "prices.csv") == "csv"
    assert sniff(b"Just some words.\n", "text/plain") == "txt"
    assert sniff(b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + b"\x00" * 100).startswith("unsupported:old Microsoft")
    assert sniff(b"PK\x03\x04garbage").startswith("unsupported:")
    assert sniff(b"{\\rtf1 hello}").startswith("unsupported:RTF")
    assert sniff(b"\x00\x01\x02\x03binary\x00\x00stuff").startswith("unsupported:binary")


def test_pdf_text_headings_lists_metadata_and_blank_page(monkeypatch):
    monkeypatch.setattr(ocr, "tesseract_path", lambda: "")
    document = read("pdf", samples.pdf_bytes(), Options())
    assert document.page_count == 4 and len(document.pages) == 4
    assert document.title == "Quarterly Report" and document.author == "Example Corp"
    assert document.created and document.created[:2] == "20"
    markdown = document.markdown
    assert markdown.startswith("# Quarterly Report")
    assert "## Next steps" in markdown
    assert "- Open the Lisbon office" in markdown and "- Hire a support lead" in markdown
    assert "Sales grew in every region this quarter. The team opened two new offices" in markdown
    assert "Second page text" in document.pages[1].text
    assert document.pages[3].text == "" and not document.pages[3].ocr
    assert "OCR engine not available" in document.notes          # the scanned page asked for OCR


def test_pdf_page_limit():
    document = read("pdf", samples.pdf_bytes(), Options(ocr_mode="off", max_pages=1))
    assert len(document.pages) == 1 and document.page_count == 4
    assert any("first 1 of 4 pages" in note for note in document.notes)


def test_pdf_with_password_and_damaged_pdf():
    with pytest.raises(ReadProblem) as problem:
        read("pdf", samples.pdf_bytes(password="secret"), Options(ocr_mode="off"))
    assert problem.value.status == "password-protected"
    with pytest.raises(ReadProblem) as problem:
        read("pdf", b"%PDF-1.7\nnot really a pdf", Options(ocr_mode="off"))
    assert problem.value.status == "damaged-file"


def test_pdf_ocr_fills_pages_without_text(monkeypatch):
    calls = []

    def fake(image, languages):
        calls.append((image.size, tuple(languages)))
        return ocr.OcrResult("Scanned words here", ["Scanned words here"], 91.5)

    monkeypatch.setattr(ocr, "read_image", fake)
    document = read("pdf", samples.pdf_bytes(), Options(languages=["eng", "deu"]))
    assert len(calls) == 1 and calls[0][1] == ("eng", "deu")
    assert calls[0][0][0] > 2000                          # rendered near 300 dpi (A4 is 2480 px wide)
    page = document.pages[2]
    assert page.ocr and page.confidence == 91.5 and page.text == "Scanned words here"
    assert [p.number for p in document.ocr_pages] == [3]
    calls.clear()
    document = read("pdf", samples.pdf_bytes(), Options(ocr_mode="always"))
    assert len(calls) == 4 and len(document.ocr_pages) == 4


def test_docx_headings_lists_table_and_properties():
    document = read("docx", samples.docx_bytes(), Options())
    assert not document.paged and document.title == "Meeting notes" and document.author == "Example Team"
    markdown = document.markdown
    assert "# Meeting notes" in markdown and "## Actions" in markdown
    assert "- Send the invitations\n- Book the room" in markdown
    assert "| Owner | Task |" in markdown and "| Ana | Budget |" in markdown
    assert "Owner\tTask" in document.text


def test_pptx_slides_levels_tables_and_notes():
    document = read("pptx", samples.pptx_bytes(), Options())
    assert document.page_count == 2 and [p.number for p in document.pages] == [1, 2]
    first = document.pages[0]
    assert first.blocks[0].text == "Slide 1: Roadmap"
    markdown = document.markdown
    assert "Ship the beta" in markdown and "- Collect feedback" in markdown and "Notes: Mention the dates." in markdown
    assert "| Quarter | Revenue |" in markdown and "| Q1 | 120 |" in markdown


def test_xlsx_sheets_as_tables():
    document = read("xlsx", samples.xlsx_bytes(), Options())
    assert document.page_count == 2
    assert "## Sheet: Prices" in document.markdown and "| Coffee | 2.5 |" in document.markdown
    assert "| Tea | 2 |" in document.markdown


def test_csv_txt_and_html():
    document = read("csv", "name;city\nAna;Lisbon\nBo;Oslo\n".encode("utf-8"), Options())
    assert "| name | city |" in document.markdown and "| Bo | Oslo |" in document.markdown
    document = read("txt", "# Title\n\nFirst para\nwraps here.\n\n- a\n- b\n".encode("utf-8"), Options())
    assert document.markdown == "# Title\n\nFirst para wraps here.\n\n- a\n- b\n"
    document = read("html", "<html><head><title>Page</title><meta name=author content='Kim'></head><body>"
                            "<nav>skip me</nav><article><h2>Hello</h2><p>Body text.</p></article></body></html>".encode(),
                    Options(), "utf-8")
    assert document.title == "Page" and document.author == "Kim"
    assert document.markdown == "## Hello\n\nBody text.\n" and "skip me" not in document.text


def test_text_decoding():
    assert readers.decode("café".encode("cp1252")) == "café"
    assert readers.decode("\ufeffcafé".encode("utf-8")) == "café"
    assert readers.decode("café".encode("utf-16")) == "café"
    assert readers.decode(b'<meta charset="iso-8859-2">\xb9', "") .endswith("š")


def test_epub_chapters_in_spine_order():
    document = read("epub", samples.epub_bytes(), Options())
    assert document.title == "A Small Book" and document.author == "Jo Writer" and document.page_count == 2
    assert document.markdown == "# Chapter One\n\nIt began on a Monday.\n\n# Chapter Two\n\nIt ended on a Friday.\n"


def test_images_go_to_ocr_or_say_why_not(monkeypatch):
    monkeypatch.setattr(ocr, "read_image", lambda image, languages: ocr.OcrResult("Hello OCR", ["Hello OCR"], 88.0))
    document = read("image", samples.png_bytes(), Options())
    assert document.text == "Hello OCR" and document.ocr_pages and document.page_count == 1
    document = read("image", samples.png_bytes(), Options(ocr_mode="off"))
    assert document.text == "" and "OCR is off" in document.notes[0]
    with pytest.raises(ReadProblem) as problem:
        read("image", b"\x89PNG broken", Options())
    assert problem.value.status == "damaged-file"


def test_unsupported_formats_say_what_to_do():
    with pytest.raises(ReadProblem) as problem:
        read(sniff(b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + b"\x00" * 64), b"", Options())
    assert problem.value.status == "unsupported-format" and ".docx" in problem.value.note


def test_html_leaves_out_menus_and_language_lists():
    page = (b'<html><head><title>T</title></head><body><nav><a>Home</a></nav>'
            b'<div id="content"><div class="interlanguage-link"><ul><li>Deutsch</li></ul></div>'
            b'<h1>Real title</h1><p>Body text.</p><div role="navigation"><ul><li>Next</li></ul></div></div>'
            b'<footer>Copyright</footer></body></html>')
    markdown = read("html", page, Options()).markdown
    assert "# Real title" in markdown and "Body text." in markdown
    assert "Deutsch" not in markdown and "Home" not in markdown and "Next" not in markdown and "Copyright" not in markdown


def test_opendocument_is_named():
    import zipfile
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("mimetype", "application/vnd.oasis.opendocument.text")
        archive.writestr("content.xml", "<x/>")
    assert sniff(buffer.getvalue(), "", "a.odt").startswith("unsupported:OpenDocument")


def test_html_lists_nested_inside_other_tags_are_kept():
    page = (b"<html><body><main><ol><li><a>Office A</a><details><summary>Agencies</summary><div>"
            b"<ul><li>Agency one</li><li>Agency two<ul><li>Unit x</li></ul></li></ul></div></details></li>"
            b"<li>Office B</li></ol></main></body></html>")
    markdown = read("html", page, Options()).markdown
    assert "1. Office A Agencies" in markdown
    assert "  - Agency one" in markdown and "  - Agency two" in markdown and "    - Unit x" in markdown
    assert markdown.count("Unit x") == 1 and "1. Office B" in markdown


def test_ocr_stops_at_the_spending_limit_in_the_middle_of_a_scan(monkeypatch):
    calls, allowed = [], iter([True, True, False, True])

    def fake(image, languages):
        calls.append(image.size)
        return ocr.OcrResult("Scanned words", ["Scanned words"], 90.0)

    monkeypatch.setattr(ocr, "read_image", fake)
    document = read("pdf", samples.pdf_bytes(), Options(ocr_mode="always", ocr_allow=lambda: next(allowed)))
    assert len(calls) == 2                                   # pages 1 and 2; nothing after the first "no"
    assert document.ocr_allowed == 2 and document.ocr_skipped == 2
    assert [p.number for p in document.ocr_pages] == [1, 2]
    assert "Your spending limit was reached: 2 pages were not read with OCR and not charged." in document.notes
    assert "Second page text" not in document.text or document.pages[1].ocr   # page 2 is the OCR text now
    assert document.pages[3].text == ""                       # the page the limit stopped stays unread


def test_images_ask_before_each_ocr_page(monkeypatch):
    monkeypatch.setattr(ocr, "read_image", lambda image, languages: ocr.OcrResult("Words", ["Words"], 90.0))
    document = read("image", samples.png_bytes(), Options(ocr_allow=lambda: False))
    assert document.ocr_skipped == 1 and not document.ocr_pages and document.text == ""
    assert any(note == "Your spending limit was reached: 1 page was not read with OCR and not charged."
               for note in document.notes)


def test_skipped_pages_keep_their_own_text_layer(monkeypatch):
    allowed = iter([True, False, False, False])
    monkeypatch.setattr(ocr, "read_image", lambda image, languages: ocr.OcrResult("Scanned", ["Scanned"], 90.0))
    document = read("pdf", samples.pdf_bytes(), Options(ocr_mode="always", ocr_allow=lambda: next(allowed)))
    assert document.ocr_skipped == 3 and document.ocr_skipped_kept == 1     # page 2 has text; 3 and 4 do not
    assert "Second page text" in document.pages[1].text
    assert any(note.endswith("1 of them still gives their own text layer.") for note in document.notes)
