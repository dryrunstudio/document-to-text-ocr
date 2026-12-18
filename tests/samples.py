"""Small documents made on the fly, so the tests need no files and no network."""
import io

from PIL import Image, ImageDraw


def pdf_bytes(password: str = "") -> bytes:
    from fpdf import FPDF

    pdf = FPDF()
    pdf.set_title("Quarterly Report")
    pdf.set_author("Example Corp")
    pdf.add_page()
    pdf.set_font("Helvetica", size=24)
    pdf.cell(0, 14, "Quarterly Report", new_x="LMARGIN", new_y="NEXT")
    pdf.set_font("Helvetica", size=11)
    pdf.multi_cell(0, 6, "Sales grew in every region this quarter. The team opened two new offices and hired "
                         "twelve people across sales and support.")
    pdf.ln(6)
    pdf.set_font("Helvetica", size=16)
    pdf.cell(0, 10, "Next steps", new_x="LMARGIN", new_y="NEXT")
    pdf.set_font("Helvetica", size=11)
    pdf.cell(0, 6, "- Open the Lisbon office", new_x="LMARGIN", new_y="NEXT")
    pdf.cell(0, 6, "- Hire a support lead", new_x="LMARGIN", new_y="NEXT")
    pdf.add_page()
    pdf.multi_cell(0, 6, "Second page text with the closing remarks of the report.")
    pdf.add_page()                                  # a scanned page: one picture, no text layer
    from PIL import Image
    pdf.image(Image.new("L", (400, 560), 235), x=10, y=10, w=190)
    pdf.add_page()                                  # a blank page: nothing to read, nothing to OCR
    if password:
        pdf.set_encryption(owner_password=password, user_password=password)
    return bytes(pdf.output())


def docx_bytes() -> bytes:
    import docx

    word = docx.Document()
    word.core_properties.title = "Meeting notes"
    word.core_properties.author = "Example Team"
    word.add_heading("Meeting notes", level=1)
    word.add_paragraph("We agreed on the launch date.")
    word.add_heading("Actions", level=2)
    word.add_paragraph("Send the invitations", style="List Bullet")
    word.add_paragraph("Book the room", style="List Bullet")
    grid = word.add_table(rows=2, cols=2)
    grid.cell(0, 0).text, grid.cell(0, 1).text = "Owner", "Task"
    grid.cell(1, 0).text, grid.cell(1, 1).text = "Ana", "Budget"
    buffer = io.BytesIO()
    word.save(buffer)
    return buffer.getvalue()


def pptx_bytes() -> bytes:
    from pptx import Presentation

    deck = Presentation()
    slide = deck.slides.add_slide(deck.slide_layouts[1])
    slide.shapes.title.text = "Roadmap"
    frame = slide.placeholders[1].text_frame
    frame.text = "Ship the beta"
    sub = frame.add_paragraph()
    sub.text = "Collect feedback"
    sub.level = 1
    slide.notes_slide.notes_text_frame.text = "Mention the dates."
    second = deck.slides.add_slide(deck.slide_layouts[5])
    second.shapes.title.text = "Numbers"
    shape = second.shapes.add_table(2, 2, 0, 0, 3_000_000, 1_000_000)
    shape.table.cell(0, 0).text, shape.table.cell(0, 1).text = "Quarter", "Revenue"
    shape.table.cell(1, 0).text, shape.table.cell(1, 1).text = "Q1", "120"
    buffer = io.BytesIO()
    deck.save(buffer)
    return buffer.getvalue()


def xlsx_bytes() -> bytes:
    import openpyxl

    book = openpyxl.Workbook()
    sheet = book.active
    sheet.title = "Prices"
    sheet.append(["Item", "Price"])
    sheet.append(["Coffee", 2.5])
    sheet.append(["Tea", 2])
    other = book.create_sheet("Empty")
    other.append([None])
    buffer = io.BytesIO()
    book.save(buffer)
    return buffer.getvalue()


def png_bytes() -> bytes:
    image = Image.new("RGB", (400, 120), "white")
    ImageDraw.Draw(image).text((10, 40), "Hello OCR", fill="black")
    buffer = io.BytesIO()
    image.save(buffer, format="PNG")
    return buffer.getvalue()


def epub_bytes() -> bytes:
    import zipfile

    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as book:
        book.writestr("mimetype", "application/epub+zip")
        book.writestr("META-INF/container.xml", '<?xml version="1.0"?><container xmlns="urn:oasis:names:tc:opendocument:'
                      'xmlns:container" version="1.0"><rootfiles><rootfile full-path="OEBPS/content.opf" '
                      'media-type="application/oebps-package+xml"/></rootfiles></container>')
        book.writestr("OEBPS/content.opf", '<?xml version="1.0"?><package xmlns="http://www.idpf.org/2007/opf" '
                      'version="3.0"><metadata xmlns:dc="http://purl.org/dc/elements/1.1/"><dc:title>A Small Book'
                      '</dc:title><dc:creator>Jo Writer</dc:creator></metadata><manifest><item id="c1" href="c1.xhtml" '
                      'media-type="application/xhtml+xml"/><item id="c2" href="text/c2.xhtml" '
                      'media-type="application/xhtml+xml"/></manifest><spine><itemref idref="c1"/><itemref idref="c2"/>'
                      '</spine></package>')
        book.writestr("OEBPS/c1.xhtml", "<html><body><h1>Chapter One</h1><p>It began on a Monday.</p></body></html>")
        book.writestr("OEBPS/text/c2.xhtml", "<html><body><h1>Chapter Two</h1><p>It ended on a Friday.</p></body></html>")
    return buffer.getvalue()
