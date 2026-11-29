"""Extraction, redaction, scanning and processing of synthetic documents."""

from __future__ import annotations

import io
import re
import socket
import threading
from collections.abc import Callable

import pypdfium2 as pdfium
import pytest
from PIL import Image

from casepal_core.pii import Accepted, FailClosed
from casepal_docs import crypto
from casepal_docs.extract import ExtractionError, load_pages
from casepal_docs.formats import DocKind, sniff
from casepal_docs.processor import DocumentProcessor
from casepal_docs.redact import images_to_pdf, redact_page
from casepal_docs.scanner import EICAR, ClamAVScanner, ScanVerdict, StubScanner

from .conftest import requires_tesseract


def test_sniff_by_content() -> None:
    assert sniff(b"%PDF-1.7 ...") is DocKind.PDF
    assert sniff(b"\x89PNG\r\n\x1a\n...") is DocKind.PNG
    assert sniff(b"\xff\xd8\xff\xe0...") is DocKind.JPEG
    assert sniff(b"MZ\x90\x00 an exe named brief.pdf") is None


def test_document_encryption_is_bound_to_the_document() -> None:
    key = crypto.new_document_key()
    blob = crypto.encrypt(key, b"Inhalt", "case-1|doc-1")
    assert crypto.decrypt(key, blob, "case-1|doc-1") == b"Inhalt"
    with pytest.raises(Exception):  # noqa: B017, PT011 - InvalidTag
        crypto.decrypt(key, blob, "case-1|doc-2")


def test_text_layer_words_and_offsets(letter_pdf: bytes) -> None:
    (page,) = load_pages(letter_pdf, DocKind.PDF, ocr=None)
    assert page.source == "text_layer"
    assert "Detlef Ommerborn, Niederlassungsleitung" in page.text
    assert "Jolanthe Brückner-Hasselbach" in page.text  # NFC umlauts
    assert page.text.count("\n") >= 6  # one line per PDF line
    width, height = page.image.size
    for w in page.words:
        assert page.text[w.start : w.end] == w.text
        x0, y0, x1, y1 = w.box
        assert 0 <= x0 < x1 <= width + 2
        assert 0 <= y0 < y1 <= height + 2


def _dark_fraction(image: Image.Image, box: tuple[int, int, int, int]) -> float:
    histogram = image.crop(box).convert("L").histogram()
    return sum(histogram[:40]) / sum(histogram)


def test_redaction_blacks_out_exactly_the_marked_words(letter_pdf: bytes) -> None:
    (page,) = load_pages(letter_pdf, DocKind.PDF, ocr=None)
    start = page.text.index("Ommerborn")
    redacted = redact_page(page, [(start, start + len("Ommerborn"))])
    target = next(w for w in page.words if w.text.startswith("Ommerborn"))
    other = next(w for w in page.words if w.text == "Niederlassungsleitung")
    assert _dark_fraction(redacted, target.box) > 0.95
    assert _dark_fraction(redacted, other.box) < 0.5


def test_redacted_pdf_has_no_text_layer(letter_pdf: bytes) -> None:
    (page,) = load_pages(letter_pdf, DocKind.PDF, ocr=None)
    pdf = pdfium.PdfDocument(images_to_pdf([redact_page(page, [(0, len(page.text))])]))
    assert len(pdf) == 1
    assert pdf[0].get_textpage().count_chars() == 0
    assert "Ommerborn" not in images_to_pdf([page.image]).decode("latin-1")


def test_embedded_pictures_are_blacked_out(tmp_path: object) -> None:
    from fpdf import FPDF

    logo = Image.new("RGB", (120, 60), (200, 30, 30))  # a red "letterhead logo"
    buffer = io.BytesIO()
    logo.save(buffer, format="PNG")
    pdf = FPDF(format="A4")
    pdf.add_page()
    pdf.image(io.BytesIO(buffer.getvalue()), x=20, y=20, w=40)
    pdf.set_font("Helvetica", size=12)
    pdf.set_y(60)
    pdf.cell(
        0, 10, "Kündigung Ihres Arbeitsverhältnisses zum 31.01.2027", new_x="LMARGIN", new_y="NEXT"
    )
    (page,) = load_pages(bytes(pdf.output()), DocKind.PDF, ocr=None)
    (box,) = page.image_boxes
    assert _dark_fraction(page.image, box) < 0.1  # red, not black
    assert _dark_fraction(redact_page(page, []), box) > 0.95


def test_stub_scanner_flags_eicar() -> None:
    assert StubScanner().scan(b"%PDF " + EICAR) is ScanVerdict.INFECTED
    assert StubScanner().scan(b"%PDF harmless") is ScanVerdict.CLEAN


def test_clamav_protocol_against_a_fake_daemon() -> None:
    server = socket.socket()
    server.bind(("127.0.0.1", 0))
    server.listen(4)
    port = server.getsockname()[1]

    def serve() -> None:
        for _ in range(2):
            conn, _ = server.accept()
            with conn:
                data = b""
                while not data.endswith(b"\x00\x00\x00\x00"):
                    data += conn.recv(65536)
                reply = b"stream: Eicar-Signature FOUND\0" if EICAR in data else b"stream: OK\0"
                conn.sendall(reply)

    threading.Thread(target=serve, daemon=True).start()
    scanner = ClamAVScanner("127.0.0.1", port)
    assert scanner.scan(b"%PDF harmless") is ScanVerdict.CLEAN
    assert scanner.scan(EICAR) is ScanVerdict.INFECTED
    server.close()
    assert ClamAVScanner("127.0.0.1", 1, timeout=1).scan(b"x") is ScanVerdict.ERROR


def _fake_pseudonymise(names: list[str]) -> Callable[[str, str], object]:
    async def run(case_id: str, text: str) -> Accepted | FailClosed:
        if "UNSICHER" in text:
            return FailClosed("residual_pii")
        ranges = [(m.start(), m.end()) for n in names for m in re.finditer(re.escape(n), text)]
        out = text
        for n in names:
            out = out.replace(n, "[PERSON_1]")
        return Accepted(out, case_id, "r", redactions=tuple(sorted(ranges)))

    return run


async def test_processor_ready(letter_pdf: bytes) -> None:
    processor = DocumentProcessor(StubScanner(), None, _fake_pseudonymise(["Ommerborn"]))  # type: ignore[arg-type]
    result = await processor.process("case-1", letter_pdf)
    assert result.status == "ready"
    (page,) = result.pages
    assert page.content is not None
    assert "Ommerborn" not in page.content.text
    assert result.redacted_pdf is not None
    assert pdfium.PdfDocument(result.redacted_pdf)[0].get_textpage().count_chars() == 0


@pytest.mark.parametrize(
    ("data", "status", "reason"),
    [
        (b"%PDF-1.4 " + EICAR, "infected", "malware"),
        (b"just text", "rejected", "unsupported_type"),
        (b"%PDF-1.4 broken", "rejected", "unreadable_pdf"),
    ],
)
async def test_processor_rejections(data: bytes, status: str, reason: str) -> None:
    processor = DocumentProcessor(StubScanner(), None, _fake_pseudonymise([]))  # type: ignore[arg-type]
    result = await processor.process("case-1", data)
    assert (result.status, result.reason) == (status, reason)
    assert result.pages == []


async def test_processor_fails_closed_on_a_page(pdf_factory: Callable[[list[str]], bytes]) -> None:
    processor = DocumentProcessor(StubScanner(), None, _fake_pseudonymise([]))  # type: ignore[arg-type]
    result = await processor.process("case-1", pdf_factory(["Seite mit UNSICHER Inhalt"]))
    assert (result.status, result.reason, result.failed_page) == (
        "blocked_review",
        "residual_pii",
        1,
    )
    assert result.redacted_pdf is None


async def test_scan_without_ocr_goes_to_review() -> None:
    buffer = io.BytesIO()
    Image.new("RGB", (200, 100), "white").save(buffer, format="PNG")
    processor = DocumentProcessor(StubScanner(), None, _fake_pseudonymise([]))  # type: ignore[arg-type]
    result = await processor.process("case-1", buffer.getvalue())
    assert (result.status, result.reason) == ("blocked_review", "ocr_unavailable")


@requires_tesseract
def test_tesseract_reads_a_scan(letter_pdf: bytes) -> None:
    from casepal_docs.extract import TesseractOcr

    (page,) = load_pages(letter_pdf, DocKind.PDF, ocr=None)
    buffer = io.BytesIO()
    page.image.save(buffer, format="PNG")
    (scan,) = load_pages(buffer.getvalue(), DocKind.PNG, ocr=TesseractOcr())
    assert scan.source == "ocr"
    assert "Ommerborn" in scan.text
    for w in scan.words:
        assert scan.text[w.start : w.end] == w.text


def test_missing_ocr_is_reported() -> None:
    buffer = io.BytesIO()
    Image.new("RGB", (10, 10)).save(buffer, format="PNG")
    with pytest.raises(ExtractionError, match="ocr_unavailable"):
        load_pages(buffer.getvalue(), DocKind.PNG, ocr=None)
