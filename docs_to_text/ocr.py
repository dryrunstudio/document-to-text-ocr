"""OCR with Tesseract, the open-source engine, run on the Actor's own server (no outside service sees the files)."""
from __future__ import annotations

import io
import os
import shutil
import subprocess
from dataclasses import dataclass, field
from functools import lru_cache

from PIL import Image, ImageOps

LANGUAGES = {                    # Tesseract code: name shown to buyers. The Dockerfile installs exactly these.
    "eng": "English", "deu": "German", "fra": "French", "spa": "Spanish", "ita": "Italian", "por": "Portuguese",
    "nld": "Dutch", "pol": "Polish", "ces": "Czech", "slk": "Slovak", "hun": "Hungarian", "ron": "Romanian",
    "swe": "Swedish", "dan": "Danish", "nor": "Norwegian", "fin": "Finnish", "est": "Estonian", "lav": "Latvian",
    "lit": "Lithuanian", "slv": "Slovenian", "hrv": "Croatian", "srp": "Serbian", "bul": "Bulgarian",
    "ell": "Greek", "tur": "Turkish", "rus": "Russian", "ukr": "Ukrainian", "ara": "Arabic", "heb": "Hebrew",
    "hin": "Hindi", "ind": "Indonesian", "msa": "Malay", "vie": "Vietnamese", "tha": "Thai",
    "chi_sim": "Chinese (simplified)", "chi_tra": "Chinese (traditional)", "jpn": "Japanese", "kor": "Korean",
}
MAX_SIDE = 4200                  # pixels; larger images are scaled down (Tesseract gains nothing past ~300 dpi)
MIN_WIDTH = 1000                 # smaller images are scaled up, which helps Tesseract with small print
PAGE_TIMEOUT = 180               # seconds for one page


@dataclass
class OcrResult:
    text: str = ""
    paragraphs: list[str] = field(default_factory=list)
    confidence: float | None = None          # 0-100, the mean of Tesseract's word confidences
    error: str = ""


@lru_cache(maxsize=1)
def tesseract_path() -> str:
    return shutil.which("tesseract") or ""


@lru_cache(maxsize=1)
def installed_languages() -> frozenset[str]:
    if not tesseract_path():
        return frozenset()
    try:
        done = subprocess.run([tesseract_path(), "--list-langs"], capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.SubprocessError):
        return frozenset()
    lines = (done.stdout + done.stderr).splitlines()
    return frozenset(line.strip() for line in lines if line.strip() and " " not in line.strip() and ":" not in line)


def _profile_score(small: Image.Image, angle: float) -> float:
    """How sharply text lines stand out when the page is turned by angle: the spread of the row darkness."""
    turned = small.rotate(angle, resample=Image.NEAREST, expand=True, fillcolor=0)
    rows = list(turned.resize((1, turned.height), Image.BOX).tobytes())
    mean = sum(rows) / len(rows)
    return sum((value - mean) ** 2 for value in rows) / len(rows)


def skew_angle(image: Image.Image, limit: float = 15.0) -> float:
    """The small turn (in degrees) that makes the text lines level, or 0 when the page is already level
    or has too little text to tell. Photos and scans taken at a slight angle are read far better upright."""
    small = image.copy()
    small.thumbnail((800, 800))
    # ink white on black, so the turned-in corners add nothing
    ink = small.point(lambda value: 255 if value < 140 else 0)
    share = ink.resize((1, 1), Image.BOX).tobytes()[0] / 255
    if not 0.005 < share < 0.5:
        return 0.0
    scores = {angle: _profile_score(ink, angle) for angle in range(-int(limit), int(limit) + 1)}
    best = max(scores, key=scores.get)
    fine = {best + step / 4: _profile_score(ink, best + step / 4) for step in range(-3, 4)}
    angle = max(fine, key=fine.get)
    level = scores[0]
    if abs(angle) < 0.75 or fine[angle] < level * 1.25:
        return 0.0
    return float(angle)


def prepare(image: Image.Image) -> Image.Image:
    """Upright, grey, at a size Tesseract reads well."""
    try:
        image = ImageOps.exif_transpose(image)
    except Exception:
        pass
    if image.mode in ("RGBA", "LA", "P"):
        background = Image.new("RGB", image.size, "white")
        background.paste(image.convert("RGBA"), mask=image.convert("RGBA").split()[-1])
        image = background
    image = image.convert("L")
    width, height = image.size
    if max(width, height) > MAX_SIDE:
        scale = MAX_SIDE / max(width, height)
        image = image.resize((max(1, int(width * scale)), max(1, int(height * scale))), Image.LANCZOS)
    elif width < MIN_WIDTH and width * 2 <= MAX_SIDE and height * 2 <= MAX_SIDE:
        image = image.resize((width * 2, height * 2), Image.LANCZOS)
    angle = skew_angle(image)
    if angle:
        image = image.rotate(angle, resample=Image.BICUBIC, expand=True, fillcolor=255)
    return image


def parse_tsv(tsv: str) -> OcrResult:
    """Tesseract's TSV: one row per word, with block, paragraph and line numbers and a confidence."""
    paragraphs: dict[tuple, dict[tuple, list[str]]] = {}
    confidences = []
    for row in tsv.splitlines()[1:]:
        parts = row.split("\t")
        if len(parts) < 12 or parts[0] != "5":
            continue
        word = parts[11].strip()
        if not word:
            continue
        try:
            confidence = float(parts[10])
        except ValueError:
            confidence = -1
        if confidence >= 0:
            confidences.append(confidence)
        key = (int(parts[1]), int(parts[2]), int(parts[3]))
        paragraphs.setdefault(key, {}).setdefault(key + (int(parts[4]),), []).append(word)
    texts = []
    for lines in paragraphs.values():
        joined = " ".join(" ".join(words) for words in lines.values()).strip()
        if joined:
            texts.append(joined)
    confidence = round(sum(confidences) / len(confidences), 1) if confidences else None
    return OcrResult("\n\n".join(texts), texts, confidence)


def read_image(image: Image.Image, languages: list[str]) -> OcrResult:
    if not tesseract_path():
        return OcrResult(error="OCR engine not available")
    buffer = io.BytesIO()
    prepare(image).save(buffer, format="PNG")
    env = {**os.environ, "OMP_THREAD_LIMIT": "1"}
    try:
        done = subprocess.run([tesseract_path(), "stdin", "stdout", "-l", "+".join(languages), "--psm", "3",
                               "-c", "tessedit_do_invert=0", "tsv"],
                              input=buffer.getvalue(), capture_output=True, timeout=PAGE_TIMEOUT, env=env)
    except subprocess.TimeoutExpired:
        return OcrResult(error=f"OCR stopped after {PAGE_TIMEOUT} seconds on one page")
    except OSError as exc:
        return OcrResult(error=f"OCR engine failed ({type(exc).__name__})")
    if done.returncode != 0:
        message = done.stderr.decode("utf-8", "ignore").strip().splitlines()
        return OcrResult(error="OCR engine failed" + (f": {message[-1][:200]}" if message else ""))
    return parse_tsv(done.stdout.decode("utf-8", "replace"))
