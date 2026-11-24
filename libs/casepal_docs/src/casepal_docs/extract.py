"""Pages → words with pixel boxes → page text with exact character offsets per word.

* PDFs with a text layer: characters and boxes from pdfium.
* Scans (PDF without text, PNG, JPEG): OCR (Tesseract locally, Azure Document Intelligence when
  deployed — same ``OcrEngine`` interface).

Page text is assembled from the words (each NFC-normalised), so offsets in the text map exactly to
word boxes — which is how pseudonymised ranges become redaction boxes.
"""

from __future__ import annotations

import io
import unicodedata
from dataclasses import dataclass, field
from typing import Protocol

from PIL import Image, ImageOps

from casepal_docs.formats import MAX_PAGES, DocKind

RENDER_DPI = 150
_SCALE = RENDER_DPI / 72
MIN_TEXT_LAYER_CHARS = 20


@dataclass(frozen=True, slots=True)
class OcrWord:
    text: str
    box: tuple[int, int, int, int]  # x0, y0, x1, y1 in image pixels
    line: int  # words with the same line number belong to one line


@dataclass
class Word:
    text: str
    box: tuple[int, int, int, int]
    start: int = 0
    end: int = 0


@dataclass
class Page:
    number: int  # 1-based
    image: Image.Image
    words: list[Word]
    source: str  # text_layer | ocr
    text: str = field(default="")
    # Embedded pictures (logos, letterheads, signatures) — always blacked out on the redacted copy.
    image_boxes: list[tuple[int, int, int, int]] = field(default_factory=list)


class ExtractionError(Exception):
    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


class OcrEngine(Protocol):
    name: str

    def ocr(self, image: Image.Image) -> list[OcrWord]: ...


class TesseractOcr:
    name = "tesseract"

    def __init__(self, lang: str = "deu") -> None:
        self._lang = lang

    def ocr(self, image: Image.Image) -> list[OcrWord]:
        import pytesseract

        try:
            data = pytesseract.image_to_data(
                image, lang=self._lang, output_type=pytesseract.Output.DICT
            )
        except (pytesseract.TesseractNotFoundError, pytesseract.TesseractError) as exc:
            raise ExtractionError("ocr_unavailable") from exc
        words: list[OcrWord] = []
        for i, text in enumerate(data["text"]):
            if not str(text).strip():
                continue
            x, y, w, h = data["left"][i], data["top"][i], data["width"][i], data["height"][i]
            line = data["block_num"][i] * 10_000 + data["par_num"][i] * 100 + data["line_num"][i]
            words.append(OcrWord(str(text), (x, y, x + w, y + h), line))
        return words


def assemble(words: list[tuple[str, tuple[int, int, int, int], int]]) -> tuple[str, list[Word]]:
    """Build page text from (text, box, line) triples; returns text and words with offsets."""
    parts: list[str] = []
    out: list[Word] = []
    pos = 0
    previous_line: int | None = None
    for raw, box, line in words:
        text = unicodedata.normalize("NFC", raw)
        if not text:
            continue
        if previous_line is not None:
            sep = " " if line == previous_line else "\n"
            parts.append(sep)
            pos += 1
        out.append(Word(text, box, pos, pos + len(text)))
        parts.append(text)
        pos += len(text)
        previous_line = line
    return "".join(parts), out


def _text_layer_words(
    page: object, height_pt: float
) -> list[tuple[str, tuple[int, int, int, int], int]]:
    """Group pdfium characters into words; line breaks from vertical jumps."""
    textpage = page.get_textpage()  # type: ignore[attr-defined]
    words: list[tuple[str, tuple[int, int, int, int], int]] = []
    current = ""
    box: list[float] = []
    line = 0
    last_mid: float | None = None
    last_height = 0.0

    def flush() -> None:
        nonlocal current, box
        if current.strip():
            x0, y0, x1, y1 = box
            words.append(
                (
                    current,
                    (
                        int(x0 * _SCALE),
                        int((height_pt - y1) * _SCALE),
                        int(x1 * _SCALE) + 1,
                        int((height_pt - y0) * _SCALE) + 1,
                    ),
                    line,
                )
            )
        current, box = "", []

    for i in range(textpage.count_chars()):
        ch = textpage.get_text_range(i, 1)
        if not ch or ch.isspace():
            flush()
            continue
        left, bottom, right, top = textpage.get_charbox(i)
        if right <= left and top <= bottom:
            continue  # generated character without geometry
        mid = (top + bottom) / 2
        if last_mid is not None and abs(mid - last_mid) > max(last_height, top - bottom) * 0.6:
            flush()
            line += 1
        last_mid, last_height = mid, top - bottom
        current += ch
        box = (
            [left, bottom, right, top]
            if not box
            else [min(box[0], left), min(box[1], bottom), max(box[2], right), max(box[3], top)]
        )
    flush()
    return words


def _image_object_boxes(page: object, height_pt: float) -> list[tuple[int, int, int, int]]:
    import pypdfium2.raw as pdfium_c

    boxes: list[tuple[int, int, int, int]] = []
    for obj in page.get_objects(filter=[pdfium_c.FPDF_PAGEOBJ_IMAGE]):  # type: ignore[attr-defined]
        left, bottom, right, top = obj.get_bounds()  # pypdfium2 >= 5
        boxes.append(
            (
                int(left * _SCALE),
                int((height_pt - top) * _SCALE),
                int(right * _SCALE) + 1,
                int((height_pt - bottom) * _SCALE) + 1,
            )
        )
    return boxes


def load_pages(data: bytes, kind: DocKind, ocr: OcrEngine | None) -> list[Page]:
    pages: list[Page] = []
    if kind is DocKind.PDF:
        import pypdfium2 as pdfium

        try:
            pdf = pdfium.PdfDocument(data)
        except pdfium.PdfiumError as exc:
            raise ExtractionError("unreadable_pdf") from exc
        if len(pdf) > MAX_PAGES:
            raise ExtractionError("too_many_pages")
        for index in range(len(pdf)):
            page = pdf[index]
            height_pt = page.get_height()
            image = page.render(scale=_SCALE).to_pil().convert("RGB")
            words = _text_layer_words(page, height_pt)
            source = "text_layer"
            if sum(len(w[0]) for w in words) < MIN_TEXT_LAYER_CHARS:
                if ocr is None:
                    raise ExtractionError("ocr_unavailable")
                words = [(w.text, w.box, w.line) for w in ocr.ocr(image)]
                source = "ocr"
            text, placed = assemble(words)
            images = _image_object_boxes(page, height_pt) if source == "text_layer" else []
            pages.append(Page(index + 1, image, placed, source, text, images))
        return pages

    try:
        image = ImageOps.exif_transpose(Image.open(io.BytesIO(data))).convert("RGB")
    except Exception as exc:
        raise ExtractionError("unreadable_image") from exc
    if ocr is None:
        raise ExtractionError("ocr_unavailable")
    words = [(w.text, w.box, w.line) for w in ocr.ocr(image)]
    text, placed = assemble(words)
    return [Page(1, image, placed, "ocr", text)]
