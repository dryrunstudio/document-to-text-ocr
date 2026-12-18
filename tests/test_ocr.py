"""Tesseract's output parsed into paragraphs, images prepared, and a missing engine reported."""
from PIL import Image

from docs_to_text import ocr

TSV = "\t".join(["level", "page_num", "block_num", "par_num", "line_num", "word_num", "left", "top", "width",
                 "height", "conf", "text"]) + "\n" + "\n".join("\t".join(map(str, row)) for row in [
    (1, 1, 0, 0, 0, 0, 0, 0, 800, 600, -1, ""),
    (5, 1, 1, 1, 1, 1, 10, 10, 50, 20, 96.2, "Invoice"),
    (5, 1, 1, 1, 1, 2, 70, 10, 50, 20, 93.8, "2041"),
    (5, 1, 1, 1, 2, 1, 10, 40, 50, 20, 90.0, "Due"),
    (5, 1, 1, 1, 2, 2, 70, 40, 50, 20, 88.0, "today"),
    (4, 1, 2, 1, 1, 0, 10, 90, 300, 20, -1, ""),
    (5, 1, 2, 1, 1, 1, 10, 90, 50, 20, 80.0, "Total:"),
    (5, 1, 2, 1, 1, 2, 70, 90, 50, 20, -1, " "),
    (5, 1, 2, 1, 1, 3, 130, 90, 50, 20, 70.0, "€120"),
])


def test_tsv_becomes_paragraphs_with_a_mean_confidence():
    result = ocr.parse_tsv(TSV)
    assert result.paragraphs == ["Invoice 2041 Due today", "Total: €120"]
    assert result.text == "Invoice 2041 Due today\n\nTotal: €120"
    assert result.confidence == round((96.2 + 93.8 + 90 + 88 + 80 + 70) / 6, 1)
    assert ocr.parse_tsv("level\tx\n").text == "" and ocr.parse_tsv("").confidence is None


def test_prepare_makes_grey_upright_images_of_a_readable_size():
    small = ocr.prepare(Image.new("RGBA", (300, 100), (255, 255, 255, 0)))
    assert small.mode == "L" and small.size == (600, 200)
    huge = ocr.prepare(Image.new("RGB", (9000, 3000), "white"))
    assert max(huge.size) == ocr.MAX_SIDE and huge.mode == "L"
    normal = ocr.prepare(Image.new("RGB", (2480, 3508), "white"))
    assert normal.size == (2480, 3508)


def test_missing_engine_is_reported_not_raised(monkeypatch):
    monkeypatch.setattr(ocr, "tesseract_path", lambda: "")
    result = ocr.read_image(Image.new("RGB", (50, 50), "white"), ["eng"])
    assert result.error == "OCR engine not available" and result.text == ""


def test_languages_are_named_and_in_the_dockerfile():
    from pathlib import Path

    dockerfile = (Path(__file__).resolve().parent.parent / "Dockerfile").read_text(encoding="utf-8")
    for code in ocr.LANGUAGES:
        assert f"tesseract-ocr-{code.replace('_', '-')}" in dockerfile, code


def test_pages_at_an_angle_are_turned_level():
    from PIL import ImageDraw

    page = Image.new("L", (1400, 1000), 255)
    draw = ImageDraw.Draw(page)
    for line in range(22):
        draw.text((120, 80 + line * 38), "The quick brown fox jumps over the lazy dog " * 2, fill=0, font_size=26)
    assert ocr.skew_angle(page) == 0.0
    turned = page.rotate(8, resample=Image.BICUBIC, expand=True, fillcolor=255)
    angle = ocr.skew_angle(turned)
    assert abs(angle + 8) <= 0.5
    assert ocr.skew_angle(ocr.prepare(turned)) == 0.0
    assert ocr.skew_angle(Image.new("L", (800, 600), 255)) == 0.0       # nothing on the page
