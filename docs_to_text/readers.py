"""Turn the bytes of one document into blocks of text, page by page where the format has pages."""
from __future__ import annotations

import csv
import io
import re
import threading
import zipfile
from dataclasses import dataclass, field
from datetime import datetime
from typing import Callable
from posixpath import dirname, join, normpath
from xml.etree import ElementTree

from PIL import Image
from selectolax.lexbor import LexborHTMLParser as HTMLParser

from . import ocr
from .blocks import clean, heading, item, para, pre, table, to_markdown, to_text

PDFIUM_LOCK = threading.Lock()          # PDFium is not thread-safe: one PDF operation at a time
MAX_TABLE_ROWS = 20_000                 # rows per sheet or CSV
FORMATS = ("pdf", "docx", "pptx", "xlsx", "csv", "html", "epub", "txt", "image")
BULLETS = ("•", "▪", "◦", "●", "○", "■", "□", "‣", "∙", "·", "–", "—", "-", "*", "", "", "➢", "►", "✓")
_ORDERED = re.compile(r"^(\(?\d{1,3}[.)]|\(?[a-z][.)])\s+\S")


class ReadProblem(Exception):
    def __init__(self, status: str, note: str) -> None:
        super().__init__(note)
        self.status, self.note = status, note


@dataclass
class Page:
    number: int
    blocks: list = field(default_factory=list)
    ocr: bool = False
    confidence: float | None = None

    @property
    def text(self) -> str:
        return to_text(self.blocks)


@dataclass
class Document:
    format: str
    pages: list[Page] = field(default_factory=list)       # a format with no pages has one Page numbered 1
    paged: bool = True                                     # False: the single Page is the whole document
    title: str | None = None
    author: str | None = None
    subject: str | None = None
    created: str | None = None
    modified: str | None = None
    page_count: int | None = None                          # pages, slides or sheets in the file
    notes: list[str] = field(default_factory=list)
    ocr_allowed: int = 0                                   # OCR pages the spending limit let through
    ocr_skipped: int = 0                                   # OCR pages left unread because of the spending limit
    ocr_skipped_kept: int = 0                              # of those, pages whose own text layer is still delivered

    @property
    def blocks(self) -> list:
        return [block for page in self.pages for block in page.blocks]

    @property
    def text(self) -> str:
        return "\n\n".join(page.text for page in self.pages if page.text).strip()

    @property
    def markdown(self) -> str:
        return to_markdown(self.blocks)

    @property
    def ocr_pages(self) -> list[Page]:
        return [page for page in self.pages if page.ocr and page.text]


@dataclass
class Options:
    ocr_mode: str = "auto"                 # auto: pages with no text layer and images; always; off
    languages: list[str] = field(default_factory=lambda: ["eng"])
    max_pages: int = 500
    dpi: int = 300
    # Asked before each OCR page; False means the buyer's spending limit can't pay for it, so it isn't read.
    ocr_allow: Callable[[], bool] | None = None

    def may_ocr(self) -> bool:
        return self.ocr_allow is None or bool(self.ocr_allow())


# ---------- what is this file? ----------

def sniff(body: bytes, content_type: str = "", file_name: str = "") -> str:
    """The format, from the bytes first, then the server's type, then the file name. Unknown formats are named
    with a leading "unsupported:"."""
    head = body[:2048]
    name = file_name.lower()
    if b"%PDF-" in head[:1024]:
        return "pdf"
    if head.startswith(b"PK\x03\x04"):
        try:
            names = set(zipfile.ZipFile(io.BytesIO(body)).namelist())
        except zipfile.BadZipFile:
            return "unsupported:damaged zip file"
        if "word/document.xml" in names:
            return "docx"
        if "ppt/presentation.xml" in names:
            return "pptx"
        if "xl/workbook.xml" in names:
            return "xlsx"
        kind = ""
        if "mimetype" in names:
            try:
                kind = zipfile.ZipFile(io.BytesIO(body)).read("mimetype").decode("ascii", "ignore").strip()
            except Exception:
                kind = ""
        if kind == "application/epub+zip" or "META-INF/container.xml" in names and name.endswith(".epub"):
            return "epub"
        if "opendocument" in kind:
            return "unsupported:OpenDocument file (.odt, .ods, .odp); save it as .docx, .xlsx or .pptx"
        return "unsupported:zip archive"
    if head.startswith(b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"):
        return "unsupported:old Microsoft Office format (.doc, .xls or .ppt); save it as .docx, .xlsx or .pptx"
    if head.startswith((b"\x89PNG", b"\xff\xd8\xff", b"GIF8", b"II*\x00", b"MM\x00*", b"BM")) or \
            (head[:4] == b"RIFF" and head[8:12] == b"WEBP"):
        return "image"
    if head[4:12] in (b"ftypheic", b"ftypheix", b"ftypmif1", b"ftypavif"):
        return "unsupported:HEIC or AVIF photo; convert it to JPEG or PNG"
    if head.startswith(b"{\\rtf"):
        return "unsupported:RTF file; save it as .docx"
    if b"\x00" in head.replace(b"\x00\x00", b"")[:512] and not head.startswith((b"\xff\xfe", b"\xfe\xff")):
        return "unsupported:binary file of an unknown kind"
    lowered = head.lstrip().lower()
    if "html" in content_type or name.endswith((".html", ".htm", ".xhtml")) or \
            lowered.startswith((b"<!doctype html", b"<html", b"\xef\xbb\xbf<!doctype html")) or b"<html" in lowered[:300]:
        return "html"
    if "csv" in content_type or name.endswith(".csv") or "tab-separated" in content_type or name.endswith(".tsv"):
        return "csv"
    return "txt"


def decode(body: bytes, charset: str = "") -> str:
    if body.startswith(b"\xef\xbb\xbf"):
        return body[3:].decode("utf-8", "replace")
    if body.startswith((b"\xff\xfe", b"\xfe\xff")):
        return body.decode("utf-16", "replace")
    match = re.search(rb"<meta[^>]+charset\s*=\s*[\"']?\s*([\w\-]+)", body[:4096], re.I)
    for name in [charset, match.group(1).decode("ascii", "ignore") if match else "", "utf-8"]:
        if not name:
            continue
        try:
            return body.decode(name)
        except (LookupError, UnicodeDecodeError):
            continue
    return body.decode("cp1252", "replace")


# ---------- PDF ----------

def _pdf_date(value: str) -> str | None:
    match = re.match(r"D?:?(\d{4})(\d{2})?(\d{2})?(\d{2})?(\d{2})?(\d{2})?", value or "")
    if not match:
        return None
    parts = [int(p) if p else d for p, d in zip(match.groups(), (0, 1, 1, 0, 0, 0))]
    try:
        return datetime(*parts).strftime("%Y-%m-%dT%H:%M:%S") if parts[0] > 1900 else None
    except ValueError:
        return None


def _pdf_lines(textpage) -> list[dict]:
    """Visual lines of one page: text, biggest font size, and top and bottom edges."""
    import pypdfium2.raw as raw

    lines, chars, sizes, top, bottom = [], [], [], None, None
    count = textpage.count_chars()
    for index in range(count):
        code = raw.FPDFText_GetUnicode(textpage.raw, index)
        if code == 10 or code == 13:
            if code == 10 or index == count - 1:
                text = "".join(chars)
                if text.strip():
                    lines.append({"text": text, "size": max(sizes) if sizes else 0.0, "top": top, "bottom": bottom})
                chars, sizes, top, bottom = [], [], None, None
            continue
        if code == 2:                   # PDFium's mark for a hyphen that breaks a word at the line end
            chars.append("-")
            continue
        if code == 0 or code == 0xFFFE:
            continue
        char = chr(code)
        chars.append(char)
        if not char.isspace():
            sizes.append(round(raw.FPDFText_GetFontSize(textpage.raw, index), 1))
            try:
                left, low, right, high = textpage.get_charbox(index)
                top = high if top is None else max(top, high)
                bottom = low if bottom is None else min(bottom, low)
            except Exception:
                pass
    text = "".join(chars)
    if text.strip():
        lines.append({"text": text, "size": max(sizes) if sizes else 0.0, "top": top, "bottom": bottom})
    return lines


def _is_list_line(text: str) -> tuple[bool, bool, str]:
    stripped = text.strip()
    if stripped[:1] in BULLETS and len(stripped) > 2 and stripped[1:2].isspace():
        return True, False, stripped[1:].strip()
    if _ORDERED.match(stripped):
        return True, True, stripped
    return False, False, stripped


def _pdf_page_blocks(lines: list[dict], body_size: float, heading_sizes: list[float]) -> list:
    blocks: list = []
    current, list_item, previous = "", None, None

    def flush() -> None:
        nonlocal current, list_item
        if list_item is not None:
            blocks.append(item(list_item[0], 0, list_item[1]))
            list_item = None
        if current:
            blocks.append(para(current))
            current = ""

    for line in lines:
        text = clean(line["text"])
        if not text:
            continue
        size = line["size"]
        if heading_sizes and size in heading_sizes and len(text) <= 150 and any(c.isalpha() for c in text):
            flush()
            level = heading_sizes.index(size) + 1
            last = blocks[-1] if blocks else None
            if last is not None and last.kind == "h" and last.level == level and previous is not None \
                    and previous["size"] == size:
                last.text += " " + text                  # a heading set over two lines
            else:
                blocks.append(heading(text, level))
            previous = line
            continue
        gap = previous is not None and previous["size"] in heading_sizes
        if previous is not None and line["top"] is not None and previous["bottom"] is not None \
                and previous["top"] is not None:
            height = max(1.0, previous["top"] - previous["bottom"])
            gap = gap or (previous["bottom"] - line["top"]) > 0.7 * height or line["top"] > previous["top"] + height
        is_list, ordered, rest = _is_list_line(text)
        if is_list:
            flush()
            list_item = [rest, ordered]
        elif list_item is not None and not gap:
            list_item[0] = _join(list_item[0], text)
        else:
            if gap or list_item is not None:
                flush()
            current = _join(current, text) if current else text
        previous = line
    flush()
    return [block for block in blocks if block is not None]


def _join(left: str, right: str) -> str:
    if left.endswith("-") and right[:1].islower() and len(left) > 1 and left[-2].isalpha():
        return left[:-1] + right                         # a word broken over two lines
    return left + " " + right


def _heading_sizes(all_lines: list[list[dict]]) -> tuple[float, list[float]]:
    weights: dict[float, int] = {}
    for lines in all_lines:
        for line in lines:
            if line["size"]:
                weights[line["size"]] = weights.get(line["size"], 0) + len(line["text"].strip())
    if not weights:
        return 0.0, []
    body = max(weights, key=weights.get)
    total = sum(weights.values())
    candidates = sorted((size for size in weights if size >= body * 1.18 and weights[size] < 0.25 * total), reverse=True)
    return body, candidates[:4]


def _has_image(page) -> bool:
    import pypdfium2.raw as raw

    try:
        return any(True for _ in page.get_objects(filter=[raw.FPDF_PAGEOBJ_IMAGE], max_depth=3))
    except Exception:
        return True                   # unsure: let OCR look


def read_pdf(body: bytes, options: Options) -> Document:
    import pypdfium2 as pdfium

    with PDFIUM_LOCK:
        try:
            pdf = pdfium.PdfDocument(body)
        except pdfium.PdfiumError as exc:
            message = str(exc).lower()
            if "password" in message:
                raise ReadProblem("password-protected", "The PDF is protected by a password.")
            raise ReadProblem("damaged-file", "The PDF could not be opened; the file is damaged or not a real PDF.")
        try:
            meta = pdf.get_metadata_dict(skip_empty=True)
            total = len(pdf)
            todo = min(total, options.max_pages)
            all_lines, need_ocr = [], []
            for index in range(todo):
                page = pdf[index]
                textpage = page.get_textpage()
                lines = _pdf_lines(textpage)
                letters = sum(ch.isalnum() for line in lines for ch in line["text"])
                all_lines.append(lines)
                if options.ocr_mode == "always" or (options.ocr_mode == "auto" and letters < 20 and _has_image(page)):
                    need_ocr.append(index)
                textpage.close()
                page.close()
        finally:
            pdf.close()

    body_size, heading_sizes = _heading_sizes(all_lines)
    document = Document("pdf", title=clean(meta.get("Title", "")) or None, author=clean(meta.get("Author", "")) or None,
                        subject=clean(meta.get("Subject", "")) or None, created=_pdf_date(meta.get("CreationDate", "")),
                        modified=_pdf_date(meta.get("ModDate", "")), page_count=total)
    wanted = set(need_ocr)
    for index, lines in enumerate(all_lines):
        page = Page(index + 1, _pdf_page_blocks(lines, body_size, heading_sizes))
        if index in wanted:
            if document.ocr_skipped or not options.may_ocr():
                document.ocr_skipped += 1          # once the limit is hit, no later page is read either
                document.ocr_skipped_kept += bool(page.text.strip())
            else:
                document.ocr_allowed += 1
                _ocr_into(page, _render_pdf_page(body, index, options.dpi), options, document)
        document.pages.append(page)
    _note_skipped(document)
    if total > todo:
        document.notes.append(f"Only the first {todo} of {total} pages were read (your page limit).")
    return document


def _render_pdf_page(body: bytes, index: int, dpi: int) -> Image.Image:
    """One page at a time: a long scan never sits in memory all at once."""
    import pypdfium2 as pdfium

    with PDFIUM_LOCK:
        pdf = pdfium.PdfDocument(body)
        try:
            page = pdf[index]
            image = page.render(scale=dpi / 72, grayscale=True, may_draw_forms=True).to_pil()
            page.close()
        finally:
            pdf.close()
    return image


def _note_skipped(document: Document) -> None:
    if document.ocr_skipped:
        n, kept = document.ocr_skipped, document.ocr_skipped_kept
        note = (f"Your spending limit was reached: {n} page{'s' if n != 1 else ''} "
                f"{'were' if n != 1 else 'was'} not read with OCR and not charged.")
        if kept:
            note += (" Their own text layer is still included." if kept == n else
                     f" {kept} of them still {'gives' if kept == 1 else 'give'} their own text layer.")
        document.notes.append(note)


def _ocr_into(page: Page, image: Image.Image, options: Options, document: Document) -> None:
    result = ocr.read_image(image, options.languages)
    if result.error:
        if result.error not in document.notes:
            document.notes.append(result.error)
        return
    if result.text.strip() and (options.ocr_mode == "always" or len(result.text.strip()) > len(page.text.strip())):
        page.blocks = [para(text) for text in result.paragraphs]
        page.blocks = [block for block in page.blocks if block is not None]
        page.ocr, page.confidence = True, result.confidence


# ---------- Word ----------

def _core(properties) -> dict:
    def stamp(value):
        return value.strftime("%Y-%m-%dT%H:%M:%S") if isinstance(value, datetime) else None
    return {"title": clean(properties.title or "") or None, "author": clean(properties.author or "") or None,
            "subject": clean(properties.subject or "") or None, "created": stamp(properties.created),
            "modified": stamp(properties.modified)}


def read_docx(body: bytes, options: Options) -> Document:
    import docx
    from docx.table import Table
    from docx.text.paragraph import Paragraph

    try:
        word = docx.Document(io.BytesIO(body))
    except Exception:
        raise ReadProblem("damaged-file", "The Word file could not be opened; it is damaged or not a real .docx.")
    blocks: list = []
    for child in word.element.body.iterchildren():
        tag = child.tag.rsplit("}", 1)[-1]
        if tag == "p":
            paragraph = Paragraph(child, word)
            text = paragraph.text
            style = (paragraph.style.name if paragraph.style is not None else "") or ""
            lowered = style.lower()
            if lowered.startswith("heading") or lowered == "title":
                digits = re.findall(r"\d+", style)
                blocks.append(heading(text, int(digits[0]) if digits else 1))
            elif "list" in lowered or child.find(".//{*}numPr") is not None:
                level = child.find(".//{*}numPr/{*}ilvl")
                depth = int(level.get("{http://schemas.openxmlformats.org/wordprocessingml/2006/main}val", 0)) \
                    if level is not None else 0
                blocks.append(item(text, depth, "number" in lowered))
            else:
                blocks.append(para(text))
        elif tag == "tbl":
            grid = Table(child, word)
            rows = []
            for row in grid.rows:
                cells, seen = [], set()
                for cell in row.cells:
                    if id(cell._tc) in seen:       # a merged cell repeats; keep it once
                        continue
                    seen.add(id(cell._tc))
                    cells.append(cell.text)
                rows.append(cells)
            blocks.append(table(rows))
    meta = _core(word.core_properties)
    return Document("docx", [Page(1, [b for b in blocks if b is not None])], paged=False, **meta)


# ---------- PowerPoint ----------

def read_pptx(body: bytes, options: Options) -> Document:
    from pptx import Presentation

    try:
        deck = Presentation(io.BytesIO(body))
    except Exception:
        raise ReadProblem("damaged-file", "The PowerPoint file could not be opened; it is damaged or not a real .pptx.")
    document = Document("pptx", page_count=len(deck.slides), **_core(deck.core_properties))
    for number, slide in enumerate(deck.slides, start=1):
        if number > options.max_pages:
            document.notes.append(f"Only the first {options.max_pages} of {len(deck.slides)} slides were read.")
            break
        title_shape = slide.shapes.title
        title = clean(title_shape.text_frame.text) if title_shape is not None and title_shape.has_text_frame else ""
        blocks = [heading(f"Slide {number}" + (f": {title}" if title else ""), 2)]
        for shape in _shapes(slide.shapes):
            if title_shape is not None and shape.shape_id == title_shape.shape_id:
                continue
            if getattr(shape, "has_table", False) and shape.has_table:
                blocks.append(table([[cell.text for cell in row.cells] for row in shape.table.rows]))
            elif getattr(shape, "has_text_frame", False) and shape.has_text_frame:
                for paragraph in shape.text_frame.paragraphs:
                    text = "".join(run.text for run in paragraph.runs) or paragraph.text
                    if paragraph.level:
                        blocks.append(item(text, paragraph.level - 1))
                    else:
                        blocks.append(para(text))
        if slide.has_notes_slide and slide.notes_slide.notes_text_frame is not None:
            notes = clean(slide.notes_slide.notes_text_frame.text)
            if notes:
                blocks.append(para("Notes: " + notes))
        document.pages.append(Page(number, [b for b in blocks if b is not None]))
    return document


def _shapes(shapes):
    for shape in shapes:
        if shape.shape_type == 6:                       # a group: its shapes, in order
            yield from _shapes(shape.shapes)
        else:
            yield shape


# ---------- Excel and CSV ----------

def _cell(value) -> str:
    if value is None:
        return ""
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    if isinstance(value, datetime):
        return value.strftime("%Y-%m-%d %H:%M:%S").replace(" 00:00:00", "")
    return str(value)


def read_xlsx(body: bytes, options: Options) -> Document:
    import openpyxl

    try:
        book = openpyxl.load_workbook(io.BytesIO(body), read_only=True, data_only=True)
    except Exception:
        raise ReadProblem("damaged-file", "The Excel file could not be opened; it is damaged or not a real .xlsx.")
    try:
        props = book.properties
        meta = {"title": clean(props.title or "") or None, "author": clean(props.creator or "") or None,
                "subject": clean(props.subject or "") or None,
                "created": props.created.strftime("%Y-%m-%dT%H:%M:%S") if props.created else None,
                "modified": props.modified.strftime("%Y-%m-%dT%H:%M:%S") if props.modified else None}
        document = Document("xlsx", page_count=len(book.sheetnames), **meta)
        for number, sheet in enumerate(book.worksheets, start=1):
            if number > options.max_pages:
                document.notes.append(f"Only the first {options.max_pages} sheets were read.")
                break
            rows, cut = [], False
            for row in sheet.iter_rows(values_only=True):
                if len(rows) >= MAX_TABLE_ROWS:
                    cut = True
                    break
                rows.append([_cell(value) for value in row])
            blocks = [heading(f"Sheet: {sheet.title}", 2), table(rows)]
            if cut:
                document.notes.append(f"Sheet {sheet.title}: only the first {MAX_TABLE_ROWS} rows were read.")
            document.pages.append(Page(number, [b for b in blocks if b is not None]))
    finally:
        book.close()
    return document


def read_csv(body: bytes, options: Options, charset: str = "") -> Document:
    text = decode(body, charset)
    sample = text[:20_000]
    try:
        dialect = csv.Sniffer().sniff(sample, delimiters=",;\t|")
    except csv.Error:
        dialect = csv.excel
    rows, cut = [], False
    for row in csv.reader(io.StringIO(text), dialect):
        if len(rows) >= MAX_TABLE_ROWS:
            cut = True
            break
        rows.append(row)
    document = Document("csv", [Page(1, [b for b in [table(rows)] if b is not None])], paged=False)
    if cut:
        document.notes.append(f"Only the first {MAX_TABLE_ROWS} rows were read.")
    return document


# ---------- plain text ----------

def read_txt(body: bytes, options: Options, charset: str = "") -> Document:
    text = decode(body, charset).replace("\r\n", "\n").replace("\r", "\n")
    blocks = []
    for chunk in re.split(r"\n\s*\n", text):
        lines = [line for line in chunk.split("\n") if line.strip()]
        if not lines:
            continue
        first = lines[0].strip()
        if first.startswith("#") and len(lines) == 1:
            level = len(first) - len(first.lstrip("#"))
            blocks.append(heading(first.lstrip("#").strip(), level))
        elif all(_is_list_line(line)[0] for line in lines):
            blocks += [item(_is_list_line(line)[2], 0, _is_list_line(line)[1]) for line in lines]
        else:
            blocks.append(para(" ".join(line.strip() for line in lines)))
    return Document("txt", [Page(1, [b for b in blocks if b is not None])], paged=False)


# ---------- web pages and EPUB ----------

SKIP_TAGS = {"script", "style", "noscript", "template", "svg", "iframe", "form", "button", "select", "input",
             "nav", "footer", "aside", "head", "canvas", "dialog"}
BLOCK_TAGS = {"p", "div", "section", "article", "main", "header", "li", "ul", "ol", "table", "tr", "td", "th",
              "blockquote", "pre", "h1", "h2", "h3", "h4", "h5", "h6", "figure", "figcaption", "dl", "dt", "dd",
              "br", "hr", "body", "address", "details", "summary"}


NOISE = re.compile(r"(^|[-_ ])(nav|navbar|navigation|menu|breadcrumbs?|sidebar|footer|cookies?|consent|banner|"
                   r"language-list|languages|interlanguage|lang-list|langlist|toc|mw-editsection|noprint|headerlink|"
                   r"share|sharing|social|skip-link|related|printfooter|catlinks|mw-jump-link|vector-header|"
                   r"site-header|newsletter|advert|ads|sponsor)([-_ ]|$)", re.I)
NOISE_ROLES = {"navigation", "banner", "contentinfo", "search", "complementary", "menu", "menubar", "dialog"}


def _drop_noise(root) -> None:
    for node in root.css("[class], [id], [role], [aria-hidden]"):
        attributes = node.attributes
        if (attributes.get("role") or "").lower() in NOISE_ROLES or (attributes.get("aria-hidden") or "") == "true" \
                or NOISE.search(attributes.get("class") or "") or NOISE.search(attributes.get("id") or ""):
            try:
                node.decompose()
            except Exception:
                pass


def _inline_text(node) -> str:
    parts = []
    for child in node.iter(include_text=True):
        if child.tag == "-text":
            parts.append(child.text_content or "")
        elif child.tag in SKIP_TAGS:
            continue
        elif child.tag == "br":
            parts.append(" ")
        elif child.tag in BLOCK_TAGS:
            parts.append(" " + _inline_text(child) + " ")
        else:
            parts.append(_inline_text(child))
    return "".join(parts)


def _lists_inside(node):
    """The outermost lists inside node, at any depth (a list inside them is theirs to handle)."""
    for child in node.iter():
        if child.tag in ("ul", "ol"):
            yield child
        elif child.tag not in SKIP_TAGS:
            yield from _lists_inside(child)


def _html_blocks(node, blocks: list, depth: int = 0) -> None:
    buffer: list[str] = []

    def flush() -> None:
        if buffer:
            blocks.append(para("".join(buffer)))
            buffer.clear()

    for child in node.iter(include_text=True):
        tag = child.tag
        if tag == "-text":
            buffer.append(child.text_content or "")
        elif tag in SKIP_TAGS or tag == "-comment":
            continue
        elif tag in ("h1", "h2", "h3", "h4", "h5", "h6"):
            flush()
            blocks.append(heading(_inline_text(child), int(tag[1])))
        elif tag in ("ul", "ol"):
            flush()
            for entry in child.iter():
                if entry.tag != "li":
                    continue
                own = HTMLParser(entry.html).css_first("li")
                nested = [sub.html for sub in _lists_inside(own)]       # lists anywhere inside, not only children
                for sub in own.css("ul, ol"):
                    sub.decompose()
                blocks.append(item(_inline_text(own), depth, tag == "ol"))
                for sub in nested:
                    _html_blocks(HTMLParser(f"<div>{sub}</div>").css_first("div"), blocks, depth + 1)
        elif tag == "table":
            flush()
            rows = []
            for row in child.css("tr"):
                rows.append([_inline_text(cell) for cell in row.iter() if cell.tag in ("td", "th")])
            blocks.append(table(rows))
        elif tag == "pre":
            flush()
            blocks.append(pre(child.text(deep=True)))
        elif tag in BLOCK_TAGS:
            flush()
            _html_blocks(child, blocks, depth)
        else:
            buffer.append(_inline_text(child))
    flush()


def html_to_blocks(html: str) -> tuple[list, str | None]:
    tree = HTMLParser(html)
    title_node = tree.css_first("title")
    title = clean(title_node.text()) if title_node else None
    root = tree.css_first("main") or tree.css_first("article") or tree.css_first("[role=main]") \
        or tree.css_first("#content") or tree.body or tree.root
    blocks: list = []
    if root is not None:
        _drop_noise(root)
        _html_blocks(root, blocks)
    return [b for b in blocks if b is not None], title or None


def read_html(body: bytes, options: Options, charset: str = "") -> Document:
    blocks, title = html_to_blocks(decode(body, charset))
    meta = HTMLParser(decode(body[:200_000], charset))
    author = meta.css_first('meta[name="author"]')
    return Document("html", [Page(1, blocks)], paged=False, title=title,
                    author=clean(author.attributes.get("content") or "") or None if author else None)


def read_epub(body: bytes, options: Options) -> Document:
    book = zipfile.ZipFile(io.BytesIO(body))
    try:
        container = ElementTree.fromstring(book.read("META-INF/container.xml"))
        opf_path = container.find(".//{*}rootfile").get("full-path")
        opf = ElementTree.fromstring(book.read(opf_path))
    except Exception:
        raise ReadProblem("damaged-file", "The EPUB file could not be opened; it is damaged.")
    base = dirname(opf_path)
    manifest = {entry.get("id"): entry.get("href") for entry in opf.findall(".//{*}item")}
    spine = [manifest.get(ref.get("idref")) for ref in opf.findall(".//{*}itemref")]
    title = opf.find(".//{*}title")
    creator = opf.find(".//{*}creator")
    document = Document("epub", title=clean(title.text) if title is not None and title.text else None,
                        author=clean(creator.text) if creator is not None and creator.text else None,
                        page_count=len([s for s in spine if s]))
    for number, href in enumerate([s for s in spine if s], start=1):
        if number > options.max_pages:
            document.notes.append(f"Only the first {options.max_pages} chapters were read.")
            break
        try:
            html = book.read(normpath(join(base, href.split("#")[0]))).decode("utf-8", "replace")
        except KeyError:
            continue
        blocks, _ = html_to_blocks(html)
        document.pages.append(Page(number, blocks))
    return document


# ---------- images ----------

def read_image(body: bytes, options: Options) -> Document:
    try:
        image = Image.open(io.BytesIO(body))
        image.load()
    except Exception:
        raise ReadProblem("damaged-file", "The image could not be opened; it is damaged or in a format this tool "
                                          "does not read.")
    frames = getattr(image, "n_frames", 1) if image.format == "TIFF" else 1
    document = Document("image", page_count=frames)
    if options.ocr_mode == "off":
        document.notes.append("OCR is off, so images give no text.")
        return document
    for number in range(min(frames, options.max_pages)):
        if frames > 1:
            image.seek(number)
        page = Page(number + 1)
        if document.ocr_skipped or not options.may_ocr():
            document.ocr_skipped += 1
        else:
            document.ocr_allowed += 1
            _ocr_into(page, image.copy(), options, document)
        document.pages.append(page)
    _note_skipped(document)
    if frames > options.max_pages:
        document.notes.append(f"Only the first {options.max_pages} of {frames} pages were read.")
    return document


READERS = {"pdf": read_pdf, "docx": read_docx, "pptx": read_pptx, "xlsx": read_xlsx, "epub": read_epub,
           "image": read_image}
TEXT_READERS = {"csv": read_csv, "txt": read_txt, "html": read_html}


def read(kind: str, body: bytes, options: Options, charset: str = "") -> Document:
    if kind.startswith("unsupported:"):
        raise ReadProblem("unsupported-format", kind.split(":", 1)[1][:1].upper() + kind.split(":", 1)[1][1:] + ".")
    if kind in TEXT_READERS:
        return TEXT_READERS[kind](body, options, charset)
    return READERS[kind](body, options)

