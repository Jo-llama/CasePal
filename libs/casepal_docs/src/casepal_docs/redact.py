"""Visual redaction: black boxes over every word that overlaps a pseudonymised range, then the
pages are written as an image-only PDF (no text layer, no metadata from the original)."""

from __future__ import annotations

import io
from collections.abc import Sequence

from PIL import Image, ImageDraw

from casepal_docs.extract import RENDER_DPI, Page

PADDING = 3


def redact_page(page: Page, ranges: Sequence[tuple[int, int]]) -> Image.Image:
    image = page.image.copy()
    draw = ImageDraw.Draw(image)
    for word in page.words:
        if any(word.start < end and start < word.end for start, end in ranges):
            x0, y0, x1, y1 = word.box
            draw.rectangle((x0 - PADDING, y0 - PADDING, x1 + PADDING, y1 + PADDING), fill="black")
    for box in page.image_boxes:  # logos, letterheads, signatures
        draw.rectangle(box, fill="black")
    return image


def images_to_pdf(images: Sequence[Image.Image]) -> bytes:
    if not images:
        raise ValueError("no pages")
    buffer = io.BytesIO()
    first, *rest = [img.convert("RGB") for img in images]
    first.save(buffer, format="PDF", save_all=True, append_images=rest, resolution=RENDER_DPI)
    return buffer.getvalue()
