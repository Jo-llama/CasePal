"""Synthetic test documents (fpdf2 text-layer PDFs, Pillow images). Synthetic data only."""

from __future__ import annotations

import shutil
from collections.abc import Callable

import pytest

LETTER_LINES = [
    "Quellwind Logistik Nord GmbH - Hafenstraße 12 - 20457 Hamburg",
    "Frau Jolanthe Brückner-Hasselbach, Fliederweg 17a, 21079 Hamburg",
    "Personalnummer: P-47110815",
    "Kündigung Ihres Arbeitsverhältnisses",
    "hiermit kündigen wir das Arbeitsverhältnis ordentlich zum 31.01.2027.",
    "Hamburg, den 31.10.2026",
    "Detlef Ommerborn, Niederlassungsleitung",
]


def make_pdf(lines: list[str]) -> bytes:
    from fpdf import FPDF

    pdf = FPDF(format="A4")
    pdf.add_page()
    pdf.set_font("Helvetica", size=12)
    for line in lines:
        pdf.cell(0, 10, line, new_x="LMARGIN", new_y="NEXT")
    return bytes(pdf.output())


@pytest.fixture
def letter_pdf() -> bytes:
    return make_pdf(LETTER_LINES)


@pytest.fixture
def pdf_factory() -> Callable[[list[str]], bytes]:
    return make_pdf


requires_tesseract = pytest.mark.skipif(
    shutil.which("tesseract") is None, reason="tesseract not installed (runs in CI)"
)
