"""Report views and exports (PDF, DOCX).

Stored reports are pseudonymised. ``reidentified`` replaces pseudonym tokens with real values for
the handling lawyer only (the vault audits the reveal). Assistants get the pseudonymised view.
"""

from __future__ import annotations

import io
from collections.abc import Iterator, Mapping
from datetime import date
from pathlib import Path
from typing import Any

from casepal_api.agent.reidentify import reidentify
from casepal_core.pii import TOKEN_PATTERN

STATUS_TEXT = {"verified": "verifiziert", "unverified": "nicht verifiziert"}
REASON_TEXT = {
    "found": "im Index gefunden",
    "not_in_index": "nicht im Index",
    "law_missing": "Gesetz nicht angegeben",
    "paragraph_missing": "Absatz nicht vorhanden",
    "not_in_sources": "nicht wortgleich in den Quellen",
}


def confidence_text(assessment: Mapping[str, Any]) -> str:
    """ "mittel (Modell: hoch – 1 Zitat nicht verifiziert)" when code lowered the rating."""
    shown = assessment["konfidenz"]
    model = assessment.get("konfidenz_modell") or shown
    if model == shown:
        return str(shown)
    reasons = "; ".join(assessment.get("konfidenz_gruende") or ())
    return f"{shown} (Modell: {model} – {reasons})"


FONT_DIRS = (Path("/usr/share/fonts/truetype/dejavu"), Path("/usr/share/fonts/dejavu"))


def tokens_in(content: Any) -> set[str]:
    found: set[str] = set()

    def walk(value: Any) -> None:
        if isinstance(value, str):
            found.update(TOKEN_PATTERN.findall(value))
        elif isinstance(value, Mapping):
            for v in value.values():
                walk(v)
        elif isinstance(value, list):
            for v in value:
                walk(v)

    walk(content)
    return found


def reidentified(content: Any, mapping: Mapping[str, str]) -> Any:
    if isinstance(content, str):
        return reidentify(content, mapping)
    if isinstance(content, Mapping):
        return {k: reidentified(v, mapping) for k, v in content.items()}
    if isinstance(content, list):
        return [reidentified(v, mapping) for v in content]
    return content


# ---- a neutral document model shared by PDF and DOCX ---------------------------------------


def blocks(report: Mapping[str, Any], view: str) -> Iterator[tuple[str, str]]:
    """(kind, text) with kind in title | h1 | h2 | p | small | item."""
    meta = report["meta"]
    yield "title", f"Analysebericht – Akte {meta['case_reference']}"
    yield (
        "small",
        (
            f"Erstellt {meta['generated_at'][:16].replace('T', ' ')} · "
            f"Vorlage {meta['template']} · "
            f"Modell {meta['model']} · Ansicht: "
            + ("Klarnamen (Anwältin/Anwalt)" if view == "real" else "pseudonymisiert")
        ),
    )
    for note in report["hinweise"]:
        yield "small", note

    yield "h1", "1. Zusammenfassung"
    for d in report["summary"]["fristen"]:
        flag = " – DRINGEND" if d["urgent"] else (" – ABGELAUFEN?" if d["expired"] else "")
        yield "item", f"{d['title']}: Fristende {d['end_text']}{flag} (zu bestätigen)"
    for p in report["summary"]["punkte"]:
        extra = f", {p['unverified']} nicht verifiziert" if p["unverified"] else ""
        yield "item", f"{p['title']}: {p['ergebnis'] or '–'} (Konfidenz {p['konfidenz']}{extra})"

    yield "h1", "2. Sachverhalt (Tatbestand)"
    t = report["tatbestand"]
    yield "h2", "Unstreitig (sicher angegeben, nicht widersprochen)"
    for e in t["unstreitig"]:
        yield "item", f"{e['label']}: {e['value']} [{e['source']}]"
    if not t["unstreitig"]:
        yield "p", "–"
    yield "h2", "Streitig oder ungeklärt"
    for e in t["streitig"]:
        yield "item", f"{e['label']}: {e['value']} [{e['source']}; {'; '.join(e['reasons'])}]"
    if not t["streitig"]:
        yield "p", "–"
    if t.get("laut_unterlagen"):  # reports before ADR-0025 have none
        yield "h2", "Laut Unterlagen (Darstellung der Unterlage, nicht bewertet)"
        for e in t["laut_unterlagen"]:
            yield "item", f"{e['label']}: {e['value']} [{e['source']}]"
    if t["fragen_mandant"]:
        yield "h2", "Fragen der Mandantschaft an die Kanzlei"
        for e in t["fragen_mandant"]:
            yield "item", e["value"]

    yield "h1", "3. Rechtliche Würdigung"
    for i, a in enumerate(report["wuerdigung"], start=1):
        yield "h2", f"3.{i} {a['title']} (Konfidenz: {confidence_text(a)})"
        if a["status"] != "ok":
            yield "small", "Keine strukturierte Antwort des Modells."
        for label, key in (
            ("Obersatz", "obersatz"),
            ("Voraussetzungen", "voraussetzungen"),
            ("Subsumtion", "subsumtion"),
            ("Ergebnis", "ergebnis"),
            ("Offene Fragen", "offene_fragen"),
        ):
            if a.get(key):
                yield "p", f"{label}: {a[key]}"
        for c in a["citations"]:
            mark = "✓" if c["status"] == "verified" else "✗"
            stand = f", Stand {c['version_date']}" if c.get("version_date") else ""
            yield (
                "small",
                (
                    f"{mark} {c['display']} – {STATUS_TEXT[c['status']]} "
                    f"({REASON_TEXT.get(c['reason'], c['reason'])}{stand})"
                ),
            )
        apart = a.get("entscheidungen_ungeprueft") or []
        if apart:
            yield (
                "small",
                "Vom Modell zusätzlich genannt, nicht im Index und daher aus dem Text entfernt "
                "(ungeprüft – vor Verwendung selbst nachprüfen):",
            )
            for e in apart:
                yield "small", f"? {e['raw']}"

    yield "h1", "4. Fristen und Risiken"
    for d in report["fristen"]:
        yield "h2", f"{d['title']}: {d['end_text']}"
        yield "p", f"Grundlage: {d['basis']}. {d['note']}"
        for step in d["steps"]:
            yield "item", step
        for w in d["warnings"]:
            yield "item", f"Achtung: {w}"
    if not report["fristen"]:
        yield "p", "Kein Zugangsdatum erfasst – Klagefrist nicht berechenbar."
    for r in report["risiken"]:
        yield "item", f"{r['text']} ({r['basis']})"

    yield "h1", "5. Lücken"
    for g in report["luecken"]:
        yield "item", g["text"]
    yield "h2", "Nicht abgedeckt"
    for n in report["nicht_abgedeckt"]:
        yield "item", n

    yield "h1", "6. Quellen"
    stichtag = report.get("stichtag")  # absent in reports from before the Fassung check
    if stichtag:
        when = stichtag["date"] or "nicht erfasst"
        yield (
            "small",
            (
                f"Gesetze in der am Stichtag geltenden Fassung, soweit gespeichert, sonst in der "
                f"aktuellen. Stichtag ({stichtag['label']}): {when}. "
                "Markierte Gesetze wurden kurz vor oder nach dem Stichtag geändert (siehe Lücken)."
            ),
        )
    for s in report["quellen"]:
        date_text = s.get("version_date") and f"Stand {s['version_date']}"
        date_text = date_text or (s.get("decision_date") and f"vom {s['decision_date']}") or ""
        if s.get("valid_to"):  # a superseded version, the one in force on the Stichtag
            until = date.fromisoformat(s["valid_to"]).strftime("%d.%m.%Y")
            date_text = f"{date_text}, Fassung bis {until}"
        check = " – Fassung zum Stichtag prüfen" if s.get("fassung") else ""
        yield "item", f"{s['citation']} – {s['title']} ({date_text}){check}"
        yield "small", s["url"]
        if s.get("attribution"):
            yield "small", s["attribution"]

    yield "h1", "7. Gesprächsverlauf"
    for m in report["transkript"]:
        who = "Mandantschaft" if m["sender"] == "client" else "Assistent"
        text = m["text"] if m["text"] is not None else "[zur Prüfung zurückgehalten]"
        yield "p", f"{who}: {text}"


# ---- PDF -----------------------------------------------------------------------------------

_FALLBACK = str.maketrans({"„": '"', "“": '"', "”": '"', "–": "-", "—": "-", "…": "...",
                           "✓": "+", "✗": "x", "→": "->", "’": "'"})  # fmt: skip


def to_pdf(report: Mapping[str, Any], view: str) -> bytes:
    from fpdf import FPDF

    pdf = FPDF(format="A4")
    pdf.set_auto_page_break(auto=True, margin=15)
    pdf.set_creator("CasePal")
    font_dir = next((d for d in FONT_DIRS if (d / "DejaVuSans.ttf").is_file()), None)
    unicode_font = font_dir is not None
    if font_dir is not None:
        pdf.add_font("body", "", str(font_dir / "DejaVuSans.ttf"))
        pdf.add_font("body", "B", str(font_dir / "DejaVuSans-Bold.ttf"))
    family = "body" if unicode_font else "Helvetica"

    def fix(text: str) -> str:
        if unicode_font:
            return text
        # core font: Latin-1 only
        return text.translate(_FALLBACK).encode("latin-1", "replace").decode("latin-1")

    pdf.add_page()
    styles = {
        "title": ("B", 15, 4),
        "h1": ("B", 12.5, 3),
        "h2": ("B", 10.5, 2),
        "p": ("", 9.5, 1),
        "item": ("", 9.5, 0.5),
        "small": ("", 8, 0.5),
    }
    for kind, text in blocks(report, view):
        style, size, gap = styles[kind]
        pdf.set_font(family, style, size)
        if kind in ("h1", "title"):
            pdf.ln(gap)
        content = f"• {text}" if kind == "item" else text
        pdf.multi_cell(0, size * 0.5, fix(content), align="L", new_x="LMARGIN", new_y="NEXT")
        pdf.ln(gap)
    return bytes(pdf.output())


# ---- DOCX ----------------------------------------------------------------------------------


def to_docx(report: Mapping[str, Any], view: str) -> bytes:
    from docx import Document
    from docx.shared import Pt

    doc = Document()
    doc.core_properties.author = "CasePal"
    doc.core_properties.title = f"Analysebericht {report['meta']['case_reference']}"
    for kind, text in blocks(report, view):
        if kind == "title":
            doc.add_heading(text, level=0)
        elif kind == "h1":
            doc.add_heading(text, level=1)
        elif kind == "h2":
            doc.add_heading(text, level=2)
        elif kind == "item":
            doc.add_paragraph(text, style="List Bullet")
        else:
            paragraph = doc.add_paragraph()
            run = paragraph.add_run(text)
            if kind == "small":
                run.font.size = Pt(8)
    buffer = io.BytesIO()
    doc.save(buffer)
    return buffer.getvalue()
