"""The presenter's sheet: what the client types, and what the lawyer's report should show.

Generated next to the documents, so every date matches the demo day. Synthetic data only.
"""

from __future__ import annotations

from datetime import date, timedelta

from casepal_legal.deadlines import ReceiptInfo, klagefrist

from .documents import CLIENT, CLIENT_EMAIL, EMPLOYER, eur
from .timeline import Timeline, de, month_name, weekday


def handout(t: Timeline) -> str:
    deadline = klagefrist(ReceiptInfo(text=de(t.zugang)), None, t.today)
    if deadline is None:  # cannot happen: the receipt date was formatted by de()
        raise ValueError("receipt date not understood")
    first, second = t.incidents
    br_week_end = t.br_informed + timedelta(days=7)  # §§ 187, 188 BGB
    return f"""# CasePal demo case: Kündigung {CLIENT} (SYNTHETIC DATA ONLY)

Demo day: {weekday(t.today)}, {de(t.today)}. All people, companies, addresses and numbers are invented.

## Cast

| Person | Role |
|---|---|
| {CLIENT} (married, 2 children) | Client, Schichtleiter Spätschicht since {de(t.promotion)}, employed since {de(t.start)} |
| {EMPLOYER}, Musterstadt | Employer, about 120 employees at the site, has a Betriebsrat |
| Jens Hartmann | Geschäftsführer, sent the severance offer |
| Claudia Sommer | Teamleiterin Personal, signed the dismissal "i. A." |
| Frank Weber | Lagerleiter, issued the Abmahnung |
| Kevin Becker (29, single, since {t.colleague_since}) | Colleague, gets the merged shift lead role |
| Aylin Yilmaz | Betriebsrat member |

Client e-mail on the case: {CLIENT_EMAIL}

## Documents to upload (in `documents/`)

Drag several at once onto the drop area: CasePal names each one by its content and files it
under the matching item. The item in the table is where each one lands.

| File | Checklist item |
|---|---|
| `01_Kuendigungsschreiben_Foto.jpg` | Kündigungsschreiben (phone photo, goes through OCR) |
| `02_Arbeitsvertrag_mit_Nachtrag_Scan.pdf` | Arbeitsvertrag mit Änderungen (scan, 2 pages) |
| `03_Abmahnung_{t.abmahnung.isoformat()}.pdf` | Abmahnungen (scan) |
| `04_Gehaltsabrechnungen.pdf` | Letzte drei Gehaltsabrechnungen |
| `05_Email_Aufhebungsangebot_{t.offer_sent.isoformat()}.pdf` | Sonstiger Schriftverkehr |

## 1. First message (paste into the intake chat)

> Hallo, ich habe vor gut zwei Wochen die Kündigung bekommen und weiß nicht, was ich jetzt machen soll.
> Ich arbeite seit {_month_year(t.start)} bei der {EMPLOYER} in Musterstadt, seit
> {t.promotion.year} als Schichtleiter in der Spätschicht. Der Brief lag am {weekday(t.zugang)},
> {de(t.zugang)}, in meinem Briefkasten, datiert ist er auf den {de(t.letter)}. Da steht, dass
> meine Stelle wegen einer Neuorganisation wegfällt und dass mir zum {de(t.notice_stated)}
> gekündigt wird. Komisch finde ich, dass mein Kollege Herr Becker, der erst seit
> {t.colleague_since} da ist, die neue gemeinsame Schichtleitung bekommt. Jetzt hat mir der Chef
> auch noch per E-Mail einen Aufhebungsvertrag mit Abfindung angeboten, den ich bis
> {weekday(t.offer_deadline)} unterschreiben soll. Was kann ich tun?

## 2. Answers to the assistant's follow-up questions

| Topic | Answer |
|---|---|
| Zugang | Lag am {weekday(t.zugang)}, {de(t.zugang)}, abends im Briefkasten, normaler Brief, kein Einschreiben. |
| Form | Schriftlich auf Papier, Original mit Unterschrift. |
| Unterschrift | Unterschrieben von Frau Sommer, Teamleiterin Personal, mit „i. A.“. Eine Vollmacht lag nicht bei. |
| Art | Ordentliche Kündigung zum {de(t.notice_stated)}, „hilfsweise zum nächstmöglichen Termin“. |
| Beschäftigt seit | Seit {de(t.start)}, keine Unterbrechung. |
| Betriebsgröße | Am Standort ungefähr 120 Leute, mit Teilzeit und Azubis. |
| Betriebsrat | Ja. Frau Yilmaz vom Betriebsrat hat gesagt, er wurde erst am {weekday(t.br_informed)}, {de(t.br_informed)}, informiert und hat noch gar nicht Stellung genommen. |
| Gründe | Betriebsbedingt: Früh- und Spätschicht werden zusammengelegt, meine Stelle als Schichtleiter Spätschicht fällt weg. |
| Abmahnungen | Ja, eine vom {de(t.abmahnung)} wegen verspäteter Schichtübergabe. Ich habe nur den Empfang unterschrieben. |
| Sonderkündigungsschutz | Nein, nichts davon. |
| Vertrag | Unbefristet, Vollzeit, Probezeit längst vorbei. |
| Gehalt | 3.450 € brutto plus 180 € Schichtleiterzulage, manchmal Überstunden. |
| Abfindungsangebot | Ja, per E-Mail vom {de(t.offer_sent)}: Aufhebungsvertrag zum {de(t.notice_stated)}, {eur(t.severance)} Abfindung, Zeugnis „gut“, Freistellung ab {de(t.release_from)}. Muss bis {weekday(t.offer_deadline)}, {de(t.offer_deadline)}, 12 Uhr unterschrieben sein. Noch nichts unterschrieben. |
| Arbeitsuchend gemeldet | Nein, noch nicht. |
| Sonstiges | Ich bin verheiratet und habe zwei Kinder (6 und 9). Gleichzeitig wurde intern eine Stelle „Teamleitung Wareneingang“ ausgeschrieben, auf die mich niemand angesprochen hat. |

Answer "Weiß ich nicht" once (for example, the exact headcount) to show how gaps are handled.

## 3. What the lawyer's report should show

| Issue | Planted | Expected |
|---|---|---|
| Klagefrist | Zugang {de(t.zugang)} | Three weeks (§ 4 KSchG) end **{weekday(deadline.end)}, {de(deadline.end)}**, {deadline.remaining_days} days left; computed by code, not the model |
| Betriebsrat | Told {de(t.br_informed)}, letter dated {de(t.letter)}, no statement | The week of § 102 Abs. 2 BetrVG ran until {de(br_week_end)}: hearing possibly incomplete, dismissal void (§ 102 Abs. 1 S. 3 BetrVG) |
| Kündigungsfrist | "zum {de(t.notice_stated)}" after {t.years_of_service} years | § 622 Abs. 2 Nr. 2 BGB: two months to the end of a month, so **{de(t.notice_correct)}**; the "hilfsweise" clause saves the dismissal, the date is wrong |
| Sozialauswahl | Merged role goes to Becker (29, single, since {t.colleague_since}) | Social selection looks faulty; the vacant "Teamleitung Wareneingang" is an alternative position |
| Vollmacht | "i. A." signature, no power of attorney attached | § 174 BGB rejection must be immediate; probably too late now |
| Abfindung | {eur(t.severance)} = 0,5 × {t.years_of_service} × {eur(t.monthly)} | Matches the § 1a KSchG level; an Aufhebungsvertrag risks a Sperrzeit (§ 159 SGB III); **the offer expires before the Klagefrist** |
| Abmahnung | {de(t.abmahnung)}, handovers on {de(first)} and {de(second)} | Not the stated reason; relevant only if the employer changes its case |

## 4. Pseudonymisation: never sent to the model in the clear

Claudia Sommer, Jens Hartmann, Frank Weber, Kevin Becker, Aylin Yilmaz, the employer's name, the
addresses, the e-mail addresses, the IBAN, the Steuer-ID, the SV-Nummer and Personalnummer 40817.
"""


def _month_year(day: date) -> str:
    return f"{month_name(day.month)} {day.year}"
