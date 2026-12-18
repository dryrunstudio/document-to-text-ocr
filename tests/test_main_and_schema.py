"""Input cleaning, rows, size limits, and the files Apify reads, kept in step with the code."""
import json
from pathlib import Path

import jsonschema

from docs_to_text import main as m
from docs_to_text import ocr
from docs_to_text.net import Download, file_name_of, looks_blocked
from docs_to_text.readers import Document, Options, Page
from docs_to_text.blocks import para

ROOT = Path(__file__).resolve().parent.parent
DATASET = json.loads((ROOT / ".actor/dataset_schema.json").read_text(encoding="utf-8"))
INPUT = json.loads((ROOT / ".actor/input_schema.json").read_text(encoding="utf-8"))
ACTOR = json.loads((ROOT / ".actor/actor.json").read_text(encoding="utf-8"))
OUTPUT = json.loads((ROOT / ".actor/output_schema.json").read_text(encoding="utf-8"))


def _document(ocr_page: bool = True) -> Document:
    pages = [Page(1, [para("First page.")]), Page(2, [para("Scanned page.")], ocr=ocr_page, confidence=90.0)]
    return Document("pdf", pages, title="Report", page_count=5, notes=["Only the first 2 of 5 pages were read."])


def _download() -> Download:
    return Download("https://example.com/report.pdf", 200, b"%PDF-1.7 ...", "application/pdf", "", "report.pdf")


def test_every_row_fits_the_dataset_schema():
    described = set(DATASET["fields"]["properties"])
    free = m.base_row("example.com/x.pdf", "not-found", "No file.")
    assert set(free) == described == set(m.FIELDS)
    jsonschema.validate(free, DATASET["fields"])
    paid = m.document_row("example.com/report.pdf", _download(), "pdf", _document(), Options(), True, True, True)
    assert set(paid) == described
    jsonschema.validate(paid, DATASET["fields"])
    for view in DATASET["views"].values():
        assert set(view["transformation"]["fields"]) <= described
        assert set(view["display"]["properties"]) == set(view["transformation"]["fields"])


def test_document_row_counts_and_notes():
    row = m.document_row("example.com/report.pdf", _download(), "pdf", _document(), Options(languages=["eng", "fra"]),
                         True, True, True)
    assert row["status"] == "read" and row["format"] == "pdf" and row["fileName"] == "report.pdf"
    assert row["pageCount"] == 5 and row["pagesRead"] == 2 and row["ocrPages"] == 1 and row["ocrConfidence"] == 90.0
    assert row["text"] == "First page.\n\nScanned page." and row["wordCount"] == 4
    assert row["pages"] == [{"page": 1, "text": "First page.", "ocr": False}, {"page": 2, "text": "Scanned page.", "ocr": True}]
    assert "first 2 of 5" in row["note"] and "1 page was read with OCR (eng+fra)" in row["note"]
    assert row["documentKey"] == m.document_row("https://www.example.com/report.pdf", _download(), "pdf",
                                                _document(), Options(), True, True, True)["documentKey"]
    slim = m.document_row("example.com/report.pdf", _download(), "pdf", _document(False), Options(), False, False, False)
    assert slim["text"] is None and slim["markdown"] is None and slim["pages"] == [] and slim["ocrPages"] == 0
    assert slim["wordCount"] == 4


def test_documents_without_pages_leave_page_fields_empty():
    word = Document("docx", [Page(1, [para("Hello")])], paged=False)
    row = m.document_row("example.com/a.docx", _download(), "docx", word, Options(), True, True, True)
    assert row["pageCount"] is None and row["pagesRead"] is None and row["pages"] == []


def test_huge_rows_are_cut_to_fit():
    big = "word " * 1_200_000                                   # 6 MB of text, twice over with the Markdown
    document = Document("txt", [Page(1, [para(big)])], paged=False)
    row = m.document_row("example.com/big.txt", _download(), "txt", document, Options(), True, True, True)
    assert len(json.dumps(row, ensure_ascii=False).encode("utf-8")) <= m.MAX_ROW_BYTES
    assert row["truncated"] and "cut short" in row["note"]
    small = m.document_row("example.com/a.pdf", _download(), "pdf", _document(), Options(), True, True, True)
    assert not small["truncated"]


def test_statuses_and_languages_are_all_described():
    text = DATASET["fields"]["properties"]["status"]["description"]
    assert all(status in text for status in m.STATUSES)
    languages = INPUT["properties"]["ocrLanguages"]["items"]
    assert languages["enum"] == list(ocr.LANGUAGES) and languages["enumTitles"] == list(ocr.LANGUAGES.values())


def test_input_schema_matches_the_code():
    assert INPUT["required"] == ["documents"] and INPUT["schemaVersion"] == 1
    assert set(INPUT["properties"]) == {"documents", "ocrMode", "ocrLanguages", "includeText", "includeMarkdown",
                                        "includePages", "maxPagesPerDocument", "maxFileSizeMb", "respectRobotsTxt",
                                        "maxConcurrency"}
    for name, spec in INPUT["properties"].items():
        assert {"title", "type", "description"} <= set(spec), name
    assert INPUT["properties"]["ocrMode"]["enum"] == ["auto", "always", "off"]
    assert m.EVENT == "document" and m.OCR_EVENT == "ocr-page"
    assert ACTOR["name"] == "document-to-text-ocr" and ACTOR["defaultMemoryMbytes"] == 1024
    assert OUTPUT["properties"]["results"]["template"] == "{{links.apiDefaultDatasetUrl}}/items"


def test_clean_inputs_and_addresses():
    items, repeats = m.clean_inputs(["example.com/a.pdf", "https://www.EXAMPLE.com/a.pdf/", "example.com/A.pdf",
                                     "example.org/1.pdf\nexample.org/2.pdf", {"url": "example.net/x.docx"}, "", None])
    assert items == ["example.com/a.pdf", "example.com/A.pdf", "example.org/1.pdf", "example.org/2.pdf",
                     "example.net/x.docx"] and repeats == 1
    assert m.to_url("example.com/a.pdf") == "https://example.com/a.pdf"
    assert m.to_url("http://example.com/a.pdf") == "http://example.com/a.pdf"
    assert m.to_url("https://www.dropbox.com/s/abc/file.pdf?dl=0") == "https://www.dropbox.com/s/abc/file.pdf?dl=1"
    assert m.to_url("ftp://example.com/a.pdf") is None and m.to_url("just words") is None
    assert m.to_url("file:///etc/passwd") is None


def test_download_helpers():
    assert file_name_of("https://example.com/files/Annual%20Report.pdf?x=1") == "Annual Report.pdf"
    assert file_name_of("https://example.com/get?id=1", 'attachment; filename="q3.xlsx"') == "q3.xlsx"
    assert looks_blocked(403, "application/pdf", b"%PDF")
    assert not looks_blocked(200, "application/pdf", b"%PDF-1.7 verify you are human")
    assert looks_blocked(200, "text/html", b"<html><title>Just a moment...</title></html>")
