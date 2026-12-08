"""The client's five documents for the demo case, dated by the timeline.

Everything is invented: people, company, addresses, numbers. The letter and two contracts are
rendered as photo or scan images so the upload goes through OCR, as a real client's phone pictures
would.
"""

from __future__ import annotations

import random
import re
from pathlib import Path

from .timeline import Timeline, de, month_name, weekday

FONT_DIRS = (Path("/usr/share/fonts/truetype/dejavu"), Path("/usr/share/fonts/dejavu"))

EMPLOYER = "Kranich Lager & Logistik GmbH"
EMPLOYER_ADDR = ["Hafenweg 12", "12345 Musterstadt"]
CLIENT = "Max Mustermann"
CLIENT_ADDR = ["Beispielweg 7", "12345 Musterstadt"]
CLIENT_EMAIL = "max.mustermann@example.com"
PERSONNEL_NO = "40817"

_LATIN1 = str.maketrans(
    {"„": '"', "“": '"', "”": '"', "–": "-", "—": "-", "…": "...", "€": "EUR", "’": "'"}
)


def generate(t: Timeline, out: Path) -> list[Path]:
    """The five client documents for the demo day. Documents of an earlier demo day (their
    names carry its dates) are removed; other files in ``out`` are left alone."""
    out.mkdir(parents=True, exist_ok=True)
    files = [
        _kuendigung(t, out),
        _arbeitsvertrag(t, out),
        _abmahnung(t, out),
        _gehaltsabrechnungen(t, out),
        _email_angebot(t, out),
    ]
    current = {f.name for f in files}
    for stale in out.iterdir():
        if _GENERATED.match(stale.name) and stale.name not in current:
            stale.unlink()
    return files


# names this generator writes ("05_Email_Aufhebungsangebot_2026-12-05.pdf")
_GENERATED = re.compile(
    r"^0[1-5]_(?:Kuendigungsschreiben|Arbeitsvertrag|Abmahnung|Gehaltsabrechnungen|Email)"
    r"[\w.-]*\.(?:pdf|jpg)$"
)


def eur(amount: float) -> str:
    return f"{amount:,.2f} €".replace(",", "X").replace(".", ",").replace("X", ".")


def _doc(letterhead: bool = True):  # type: ignore[no-untyped-def]
    from fpdf import FPDF

    font_dir = next((d for d in FONT_DIRS if (d / "DejaVuSans.ttf").is_file()), None)

    class Doc(FPDF):
        def __init__(self) -> None:
            super().__init__(format="A4")
            if font_dir is not None:
                self.add_font("S", "", str(font_dir / "DejaVuSans.ttf"))
                self.add_font("S", "B", str(font_dir / "DejaVuSans-Bold.ttf"))
                oblique = font_dir / "DejaVuSans-Oblique.ttf"
                self.add_font(
                    "S", "I", str(oblique if oblique.exists() else font_dir / "DejaVuSans.ttf")
                )
            self.set_margins(22, 18, 20)
            self.set_auto_page_break(True, 22)

        def set_font(self, family: str | None = None, style: str = "", size: float = 0) -> None:  # type: ignore[override]
            if family == "S" and font_dir is None:
                family = "Helvetica"
            super().set_font(family, style, size)

        def normalize_text(self, text: str) -> str:
            if font_dir is None:  # core font: Latin-1 only
                text = text.translate(_LATIN1).encode("latin-1", "replace").decode("latin-1")
            return str(super().normalize_text(text))

        def header(self) -> None:
            if not letterhead:
                return
            self.set_font("S", "B", 13)
            self.set_text_color(20, 60, 110)
            self.cell(0, 6, EMPLOYER, new_x="LMARGIN", new_y="NEXT")
            self.set_font("S", "", 8)
            self.set_text_color(90, 90, 90)
            self.cell(
                0,
                4,
                " · ".join(EMPLOYER_ADDR)
                + " · Tel. 0123 456780 · personal@kranich-logistik.example",
                new_x="LMARGIN",
                new_y="NEXT",
            )
            self.set_draw_color(20, 60, 110)
            self.line(22, self.get_y() + 1, 190, self.get_y() + 1)
            self.ln(8)
            self.set_text_color(0, 0, 0)

        def footer(self) -> None:
            if not letterhead:
                return
            self.set_y(-15)
            self.set_font("S", "", 7)
            self.set_text_color(120, 120, 120)
            self.cell(
                0,
                4,
                f"{EMPLOYER} · Amtsgericht Musterstadt HRB 00000 · Geschäftsführer: "
                f"Jens Hartmann   —   Seite {self.page_no()}",
                align="C",
            )
            self.set_text_color(0, 0, 0)

        def p(self, text: str, size: float = 10, style: str = "", gap: float = 2.5) -> None:
            self.set_font("S", style, size)
            self.multi_cell(0, size * 0.5, text, new_x="LMARGIN", new_y="NEXT")
            self.ln(gap)

        def address_block(self, lines: list[str]) -> None:
            self.set_font("S", "", 7)
            self.set_text_color(110, 110, 110)
            self.cell(
                0, 4, f"{EMPLOYER} · {' · '.join(EMPLOYER_ADDR)}", new_x="LMARGIN", new_y="NEXT"
            )
            self.set_text_color(0, 0, 0)
            self.set_font("S", "", 10)
            for line in lines:
                self.cell(0, 5, line, new_x="LMARGIN", new_y="NEXT")
            self.ln(8)

        def dateline(self, day_text: str) -> None:
            self.set_font("S", "", 10)
            self.cell(0, 5, f"Musterstadt, {day_text}", align="R", new_x="LMARGIN", new_y="NEXT")
            self.ln(4)

        def signature(self, name: str, role: str, prefix: str = "") -> None:
            self.ln(4)
            self.set_font("S", "I", 15)
            self.set_text_color(25, 40, 120)
            self.cell(0, 9, name.split()[-1] if prefix else name, new_x="LMARGIN", new_y="NEXT")
            self.set_text_color(0, 0, 0)
            self.set_font("S", "", 10)
            self.cell(0, 5, f"{prefix}{name}", new_x="LMARGIN", new_y="NEXT")
            self.cell(0, 5, role, new_x="LMARGIN", new_y="NEXT")

        def two_signatures(self, left: str) -> None:
            y = self.get_y()
            self.set_font("S", "I", 15)
            self.set_text_color(25, 40, 120)
            self.text(24, y + 8, "J. Hartmann")
            self.text(120, y + 8, "M. Mustermann")
            self.set_text_color(0, 0, 0)
            self.set_font("S", "", 9)
            self.text(24, y + 16, left)
            self.text(120, y + 16, "Arbeitnehmer")

    return Doc()


def _kuendigung(t: Timeline, out: Path) -> Path:
    d = _doc()
    d.add_page()
    d.address_block(["Herrn", CLIENT, *CLIENT_ADDR])
    d.dateline(de(t.letter))
    d.p(f"Kündigung Ihres Arbeitsverhältnisses – Personalnummer {PERSONNEL_NO}", 11, "B", 4)
    d.p("Sehr geehrter Herr Mustermann,")
    d.p(
        "hiermit kündigen wir das mit Ihnen bestehende Arbeitsverhältnis ordentlich und fristgerecht "
        f"zum {de(t.notice_stated)}, hilfsweise zum nächstmöglichen Termin."
    )
    d.p(
        "Die Kündigung erfolgt aus dringenden betrieblichen Gründen. Im Zuge der Neuorganisation des "
        "Schichtmodells im Lager Musterstadt werden die Früh- und Spätschicht ab dem "
        f"{de(t.merge)} unter einer gemeinsamen Schichtleitung zusammengeführt. Die Stelle des "
        "Schichtleiters Spätschicht entfällt damit ersatzlos."
    )
    d.p("Der Betriebsrat wurde vor Ausspruch der Kündigung ordnungsgemäß angehört.")
    d.p(
        "Wir weisen Sie darauf hin, dass Sie verpflichtet sind, sich spätestens drei Monate vor "
        "Beendigung des Arbeitsverhältnisses bzw. innerhalb von drei Tagen nach Kenntnis des "
        "Beendigungszeitpunkts persönlich bei der Agentur für Arbeit arbeitsuchend zu melden "
        "(§ 38 Abs. 1 SGB III). Andernfalls kann eine Sperrzeit eintreten."
    )
    d.p(
        f"Ihren restlichen Urlaub für {t.zugang.year} (9 Tage) bitten wir bis zum "
        "Beendigungszeitpunkt zu nehmen. Firmeneigentum (Transponder, Sicherheitsschuhe, Scanner "
        "MDE-07) geben Sie bitte spätestens am letzten Arbeitstag bei Herrn Weber (Lagerleitung) ab."
    )
    d.p("Für Ihren weiteren beruflichen Weg wünschen wir Ihnen alles Gute.")
    d.p("Mit freundlichen Grüßen")
    d.signature("Claudia Sommer", "Teamleiterin Personal", prefix="i. A. ")
    return _save_scan(d, out / "01_Kuendigungsschreiben_Foto.jpg", photo=True)


def _arbeitsvertrag(t: Timeline, out: Path) -> Path:
    d = _doc(letterhead=False)
    d.add_page()
    d.p("ARBEITSVERTRAG", 15, "B", 4)
    d.p(
        f"zwischen der {EMPLOYER}, {', '.join(EMPLOYER_ADDR)}, vertreten durch den Geschäftsführer "
        "Jens Hartmann – nachfolgend „Arbeitgeber“ –"
    )
    d.p(
        f"und Herrn {CLIENT}, geb. 04.06.1985, {', '.join(CLIENT_ADDR)} – nachfolgend "
        "„Arbeitnehmer“ –",
        gap=5,
    )
    clauses = [
        (
            "§ 1 Beginn, Tätigkeit",
            f"Das Arbeitsverhältnis beginnt am {de(t.start)} und wird auf unbestimmte Zeit geschlossen. "
            "Der Arbeitnehmer wird als Fachkraft für Lagerlogistik im Lager Musterstadt eingestellt. Der "
            "Arbeitgeber kann dem Arbeitnehmer andere zumutbare Tätigkeiten zuweisen, die seinen "
            "Fähigkeiten entsprechen.",
        ),
        (
            "§ 2 Probezeit",
            "Die ersten sechs Monate gelten als Probezeit. Während der Probezeit kann das "
            "Arbeitsverhältnis mit einer Frist von zwei Wochen gekündigt werden.",
        ),
        (
            "§ 3 Arbeitszeit",
            "Die regelmäßige wöchentliche Arbeitszeit beträgt 40 Stunden. Der Arbeitnehmer ist zur Arbeit "
            "im Zwei-Schicht-Betrieb (Früh-/Spätschicht) verpflichtet. Die Einteilung erfolgt nach "
            "Schichtplan.",
        ),
        (
            "§ 4 Vergütung",
            "Der Arbeitnehmer erhält ein monatliches Bruttogehalt von 2.650,00 €, zahlbar jeweils zum "
            "Monatsende. Für Spätschichten wird eine Zulage nach der jeweils gültigen "
            "Betriebsvereinbarung gezahlt.",
        ),
        (
            "§ 5 Urlaub",
            "Der Arbeitnehmer hat Anspruch auf 28 Arbeitstage Erholungsurlaub im Kalenderjahr.",
        ),
        (
            "§ 6 Arbeitsverhinderung",
            "Der Arbeitnehmer ist verpflichtet, dem Arbeitgeber jede Arbeitsverhinderung und ihre "
            "voraussichtliche Dauer unverzüglich mitzuteilen.",
        ),
        (
            "§ 7 Kündigung",
            "Nach Ablauf der Probezeit gelten die gesetzlichen Kündigungsfristen. Eine Verlängerung der "
            "Kündigungsfrist für den Arbeitgeber gilt in gleicher Weise für den Arbeitnehmer. Die "
            "Kündigung bedarf der Schriftform.",
        ),
        (
            "§ 8 Ausschlussfristen",
            "Ansprüche aus dem Arbeitsverhältnis verfallen, wenn sie nicht innerhalb von drei Monaten nach "
            "Fälligkeit in Textform gegenüber der anderen Vertragspartei geltend gemacht werden. Dies gilt "
            "nicht für Ansprüche aus Vorsatz, auf den gesetzlichen Mindestlohn sowie bei Verletzung von "
            "Leben, Körper oder Gesundheit.",
        ),
        (
            "§ 9 Schlussbestimmungen",
            "Änderungen und Ergänzungen dieses Vertrages bedürfen der Textform. Sollte eine Bestimmung "
            "unwirksam sein, bleibt die Wirksamkeit der übrigen Bestimmungen unberührt.",
        ),
    ]
    for title, text in clauses:
        d.p(title, 10.5, "B", 1)
        d.p(text, gap=3.5)
    d.ln(4)
    d.p(f"Musterstadt, {de(t.contract_signed)}")
    d.two_signatures("Arbeitgeber (Jens Hartmann, Geschäftsführer)")

    d.add_page()  # the promotion to shift lead
    d.p(f"NACHTRAG ZUM ARBEITSVERTRAG VOM {de(t.contract_signed)}", 13, "B", 4)
    d.p(f"zwischen der {EMPLOYER} und Herrn {CLIENT}", gap=5)
    d.p(
        f"1. Mit Wirkung zum {de(t.promotion)} übernimmt der Arbeitnehmer die Funktion des "
        "Schichtleiters Spätschicht im Lager Musterstadt. Er führt ein Team von derzeit 14 "
        "Mitarbeitenden."
    )
    d.p(
        f"2. Das monatliche Bruttogehalt beträgt ab dem {de(t.promotion)} 3.450,00 €. Zusätzlich "
        "wird eine feste Schichtleiterzulage von 180,00 € brutto monatlich gezahlt."
    )
    d.p(
        f"3. Im Übrigen gelten die Bestimmungen des Arbeitsvertrages vom {de(t.contract_signed)} "
        "unverändert fort.",
        gap=6,
    )
    d.p(f"Musterstadt, {de(t.promotion_signed)}")
    d.two_signatures("Arbeitgeber")
    return _save_scan(d, out / "02_Arbeitsvertrag_mit_Nachtrag_Scan.pdf", photo=False, pages=True)


def _abmahnung(t: Timeline, out: Path) -> Path:
    first, second = t.incidents
    d = _doc()
    d.add_page()
    d.address_block(["Herrn", CLIENT, "– persönlich übergeben –"])
    d.dateline(de(t.abmahnung))
    d.p("Abmahnung", 12, "B", 4)
    d.p("Sehr geehrter Herr Mustermann,")
    d.p("wir müssen Sie wegen folgenden Fehlverhaltens abmahnen:")
    d.p(
        f"Am {de(first)} und am {de(second)} haben Sie die Schichtübergabe an die Frühschicht nicht "
        "ordnungsgemäß durchgeführt. Das Übergabeprotokoll wurde an beiden Tagen erst mit einer "
        "Verspätung von ca. 40 Minuten bzw. 25 Minuten im System hinterlegt. Offene Sendungen der "
        "Spätschicht waren dadurch für die Frühschicht nicht rechtzeitig erkennbar; zwei Touren "
        "verließen das Lager verspätet."
    )
    d.p(
        "Als Schichtleiter sind Sie verpflichtet, die Übergabe bis spätestens 22:15 Uhr vollständig "
        "zu dokumentieren (Arbeitsanweisung AA-Lager-03)."
    )
    d.p(
        "Wir fordern Sie auf, Ihre arbeitsvertraglichen Pflichten künftig ordnungsgemäß zu erfüllen. "
        "Im Wiederholungsfall müssen Sie mit arbeitsrechtlichen Konsequenzen bis hin zur Kündigung "
        "Ihres Arbeitsverhältnisses rechnen."
    )
    d.p("Eine Kopie dieses Schreibens wird zu Ihrer Personalakte genommen.")
    d.p("Mit freundlichen Grüßen")
    d.signature("Frank Weber", "Lagerleiter")
    d.ln(6)
    d.p(
        f"Erhalten am: {de(t.abmahnung)}      Unterschrift Arbeitnehmer: ____________________ "
        "(Empfang bestätigt, nicht Inhalt)",
        9,
    )
    return _save_scan(d, out / f"03_Abmahnung_{t.abmahnung.isoformat()}.pdf", photo=False)


def _payslip(d, t: Timeline, year: int, month: int, overtime_h: float) -> None:  # type: ignore[no-untyped-def]
    base, allowance = 3450.00, 180.00
    overtime = round(overtime_h * 24.50, 2)
    gross = base + allowance + overtime
    tax = round(286.50 + overtime * 0.18, 2)
    kv, rv, av, pv = (round(gross * r, 2) for r in (0.0855, 0.093, 0.013, 0.0145))
    net = round(gross - tax - kv - rv - av - pv, 2)

    d.add_page()
    d.p(f"Entgeltabrechnung {month_name(month)} {year}", 13, "B", 3)
    d.set_font("S", "", 9)
    info = [
        ("Name", CLIENT),
        ("Personalnummer", PERSONNEL_NO),
        ("Eintritt", de(t.start)),
        ("Tätigkeit", "Schichtleiter Spätschicht"),
        ("Steuerklasse / Kinderfreibeträge", "III / 2,0"),
        ("Konfession", "–"),
        ("Krankenkasse", "Musterkasse (Zusatzbeitrag 2,5 %)"),
        ("Steuer-ID", "00 000 000 000 (synthetisch)"),
        ("SV-Nummer", "00 040685 M 000 (synthetisch)"),
    ]
    for key, value in info:
        d.cell(70, 5, key)
        d.cell(0, 5, value, new_x="LMARGIN", new_y="NEXT")
    d.ln(4)
    rows = [("Grundgehalt", base), ("Schichtleiterzulage", allowance)]
    if overtime:
        hours = f"{overtime_h:g}".replace(".", ",")
        rows.append((f"Mehrarbeit {hours} Std. à 24,50 €", overtime))
    d.set_font("S", "B", 9)
    d.cell(120, 6, "Bezüge", border="B")
    d.cell(0, 6, "Betrag", border="B", align="R", new_x="LMARGIN", new_y="NEXT")
    d.set_font("S", "", 9)
    for key, amount in rows:
        d.cell(120, 5.5, key)
        d.cell(0, 5.5, eur(amount), align="R", new_x="LMARGIN", new_y="NEXT")
    d.set_font("S", "B", 9)
    d.cell(120, 6, "Gesamtbrutto", border="T")
    d.cell(0, 6, eur(gross), border="T", align="R", new_x="LMARGIN", new_y="NEXT")
    d.ln(3)
    d.cell(120, 6, "Abzüge", border="B")
    d.cell(0, 6, "", border="B", new_x="LMARGIN", new_y="NEXT")
    d.set_font("S", "", 9)
    for key, amount in [
        ("Lohnsteuer", tax),
        ("Solidaritätszuschlag", 0.0),
        ("Kirchensteuer", 0.0),
        ("Krankenversicherung AN", kv),
        ("Rentenversicherung AN", rv),
        ("Arbeitslosenversicherung AN", av),
        ("Pflegeversicherung AN", pv),
    ]:
        d.cell(120, 5.5, key)
        d.cell(0, 5.5, eur(amount), align="R", new_x="LMARGIN", new_y="NEXT")
    d.set_font("S", "B", 10)
    d.cell(120, 7, "Auszahlungsbetrag", border="T")
    d.cell(0, 7, eur(net), border="T", align="R", new_x="LMARGIN", new_y="NEXT")
    d.ln(3)
    d.set_font("S", "", 8)
    d.cell(
        0,
        5,
        "Überweisung auf IBAN DE89 3704 0044 0532 0130 00 (Beispiel-IBAN)",
        new_x="LMARGIN",
        new_y="NEXT",
    )
    d.cell(0, 5, "Resturlaub: 9 Tage", new_x="LMARGIN", new_y="NEXT")


def _gehaltsabrechnungen(t: Timeline, out: Path) -> Path:
    d = _doc()
    for (year, month), overtime in zip(t.payslips, (0, 6, 11.5), strict=True):
        _payslip(d, t, year, month, overtime)
    path = out / "04_Gehaltsabrechnungen.pdf"
    d.output(str(path))
    return path


def _email_angebot(t: Timeline, out: Path) -> Path:
    sent, deadline = t.offer_sent, t.offer_deadline
    d = _doc(letterhead=False)
    d.add_page()
    d.set_font("S", "", 8)
    d.set_text_color(110, 110, 110)
    d.cell(
        0, 4, f"Ausdruck aus dem Webmail-Postfach · {de(sent)} 18:42", new_x="LMARGIN", new_y="NEXT"
    )
    d.set_text_color(0, 0, 0)
    d.ln(3)
    for key, value in [
        ("Von:", "Jens Hartmann <j.hartmann@kranich-logistik.example>"),
        ("An:", CLIENT_EMAIL),
        ("Cc:", "Claudia Sommer <c.sommer@kranich-logistik.example>"),
        ("Datum:", f"{weekday(sent)}, {sent.day}. {month_name(sent.month)} {sent.year}, 17:05"),
        ("Betreff:", "Ihr Ausscheiden – Angebot einer einvernehmlichen Lösung"),
        ("Anhang:", "Aufhebungsvertrag_Mustermann_Entwurf.pdf (148 KB)"),
    ]:
        d.set_font("S", "B", 9.5)
        d.cell(20, 5.5, key)
        d.set_font("S", "", 9.5)
        d.cell(0, 5.5, value, new_x="LMARGIN", new_y="NEXT")
    d.line(22, d.get_y() + 2, 190, d.get_y() + 2)
    d.ln(6)
    body = [
        "Hallo Herr Mustermann,",
        f"wie heute Mittag kurz besprochen, möchten wir Ihnen nach über {_words(t.years_of_service)} "
        "Jahren eine faire Lösung anbieten, damit wir beide einen langen Streit vermeiden.",
        "Wir bieten Ihnen an, das Arbeitsverhältnis einvernehmlich durch Aufhebungsvertrag zum "
        f"{de(t.notice_stated)} zu beenden. Sie erhalten eine Abfindung von {eur(t.severance)} "
        "brutto (0,5 Monatsgehälter je Beschäftigungsjahr), ein wohlwollendes Zeugnis mit der Note "
        f"„gut“ und werden ab dem {de(t.release_from)} unter Fortzahlung der Vergütung von der Arbeit "
        f"freigestellt. Die Kündigung vom {de(t.letter)} wäre damit gegenstandslos.",
        "Bitte haben Sie Verständnis, dass dieses Angebot nur gilt, wenn Sie den unterschriebenen "
        f"Vertrag bis {weekday(deadline)}, {de(deadline)}, 12:00 Uhr bei Frau Sommer abgeben. Danach "
        "ist das Angebot hinfällig. Eine Klage würde aus unserer Sicht nur Zeit und Geld kosten – an "
        "der Neuorganisation ändert sie nichts.",
        "Zu Ihrer Frage wegen Herrn Becker: Die neue gemeinsame Schichtleitung übernimmt Herr Becker, "
        "weil er das neue Lagerverwaltungssystem bereits aus seiner vorherigen Firma kennt.",
        f"Viele Grüße\nJens Hartmann\nGeschäftsführer\n{EMPLOYER}",
    ]
    for para in body:
        d.p(para, 10, gap=3.5)
    d.ln(4)
    d.set_font("S", "I", 9)
    d.set_text_color(90, 90, 90)
    d.multi_cell(
        0,
        4.5,
        f"> Am {de(sent)} um 13:12 schrieb {CLIENT}:\n> Sehr geehrter Herr Hartmann, ich verstehe "
        f"nicht, warum meine Stelle wegfällt, wenn Herr Becker (seit {t.colleague_since} bei uns) "
        f"Schichtleiter bleibt. Ich habe zwei Kinder und bin seit {t.start.year} im Betrieb. "
        "Außerdem hat mir Frau Yilmaz vom Betriebsrat gesagt, dass der Betriebsrat erst am "
        f"{t.br_informed.strftime('%d.%m.')} informiert wurde. Ich möchte das bitte schriftlich "
        f"erklärt bekommen.\n> {CLIENT}",
        new_x="LMARGIN",
        new_y="NEXT",
    )
    path = out / f"05_Email_Aufhebungsangebot_{sent.isoformat()}.pdf"
    d.output(str(path))
    return path


def _words(n: int) -> str:
    return {6: "sechs", 7: "sieben", 8: "acht"}.get(n, str(n))


def _save_scan(d, path: Path, photo: bool, pages: bool = False) -> Path:  # type: ignore[no-untyped-def]
    """Render pages to images with scan or photo artefacts, so the upload exercises OCR."""
    import pypdfium2 as pdfium
    from PIL import Image, ImageFilter

    pdf = pdfium.PdfDocument(bytes(d.output()))
    rng = random.Random(path.name)  # noqa: S311  (a repeatable page tilt, not a secret)
    images = []
    for page in pdf:
        img = page.render(scale=200 / 72).to_pil().convert("L")
        img = img.rotate(
            rng.uniform(-1.2, 1.2), expand=False, fillcolor=255, resample=Image.Resampling.BICUBIC
        )
        noise = Image.effect_noise(img.size, 12).convert("L")
        img = Image.blend(img, noise, 0.06).filter(ImageFilter.GaussianBlur(0.5))
        if photo:  # warm paper tint and a darker corner, like a phone photo
            w, h = img.size
            red = img.point(lambda v: min(255, v + 4))
            blue = img.point(lambda v: int(v * 0.93))
            rgb = Image.merge("RGB", (red, img, blue))
            shade = Image.linear_gradient("L").resize((w, h)).point(lambda v: 255 - v // 6)
            img = Image.composite(rgb, Image.new("RGB", (w, h), (70, 65, 55)), shade)
        images.append(img.convert("RGB"))
    pdf.close()
    if path.suffix == ".pdf":
        images[0].save(
            path, save_all=pages, append_images=images[1:] if pages else [], resolution=200
        )
    else:
        images[0].save(path, quality=72)
    return path
