"""Custom Presidio recognisers for German identifiers and structures."""

from __future__ import annotations

import re

from presidio_analyzer import EntityRecognizer, Pattern, PatternRecognizer, RecognizerResult
from presidio_analyzer.nlp_engine import NlpArtifacts

from casepal_core.pii import EntityType

LANG = "de"
_UPPER = "A-ZÄÖÜ"
_LOWER = "a-zäöüß"


def _pattern(
    entity: EntityType, name: str, regex: str, score: float, context: list[str]
) -> PatternRecognizer:
    return PatternRecognizer(
        supported_entity=entity.value,
        patterns=[Pattern(name=name, regex=regex, score=score)],
        context=context,
        supported_language=LANG,
        name=f"casepal_{name}",
        # Presidio's default is case-insensitive; our patterns rely on capitalisation.
        global_regex_flags=re.DOTALL | re.MULTILINE,
    )


class LabelledValueRecognizer(EntityRecognizer):
    """Finds ``<label> <value>`` and reports only the value, e.g. "Personalnummer: P-4711"."""

    def __init__(self, entity: EntityType, label: str, value: str, score: float, name: str) -> None:
        # Only the label is case-insensitive; the value pattern keeps its capitalisation rules.
        self._regex = re.compile(rf"(?i:{label})\s*[:#]?\s*(?:(?i:ist)\s+)?(?P<value>{value})")
        self._score = score
        super().__init__(
            supported_entities=[entity.value], supported_language=LANG, name=f"casepal_{name}"
        )

    def load(self) -> None:
        pass

    def analyze(
        self, text: str, entities: list[str], nlp_artifacts: NlpArtifacts | None = None
    ) -> list[RecognizerResult]:
        return [
            RecognizerResult(
                entity_type=self.supported_entities[0],
                start=m.start("value"),
                end=m.end("value"),
                score=self._score,
            )
            for m in self._regex.finditer(text)
        ]


_STREET_SUFFIX = (
    "straße|strasse|str\\.|weg|gasse|allee|platz|ring|damm|ufer|chaussee|steig|pfad|stieg|kamp|"
    "twiete|markt|berg|feld|hof|garten|park|brücke|tor|graben|wall"
)
_LEGAL_FORM = (
    r"GmbH\s*&\s*Co\.\s*KG(?:aA)?|GmbH|gGmbH|AG\s*&\s*Co\.\s*KG|AG|SE|KGaA|KG|OHG|GbR|"
    r"UG(?:\s*\(haftungsbeschränkt\))?|e\.\s?K\.|e\.\s?V\.|mbH|Ltd\.?|Inc\.?|Sp\.\s?z\s?o\.\s?o\."
)


def german_recognizers() -> list[EntityRecognizer]:
    return [
        _pattern(
            EntityType.STEUER_ID,
            "steuer_id",
            r"\b\d{2}\s?\d{3}\s?\d{3}\s?\d{3}\b",
            0.45,
            ["steuer", "steuer-id", "steueridentifikationsnummer", "idnr", "identifikationsnummer"],
        ),
        _pattern(
            EntityType.SV_NUMMER,
            "sv_nummer",
            r"\b\d{2}\s?\d{6}\s?[A-Z]\s?\d{3}\b",
            0.6,
            ["sozialversicherung", "sozialversicherungsnummer", "rentenversicherungsnummer", "sv"],
        ),
        LabelledValueRecognizer(
            EntityType.PERSONALNUMMER,
            label=r"personal(?:nummer|nr\.?)|pers\.?\s?-?\s?nr\.?|mitarbeiter(?:nummer|-?nr\.?)|ma-?nr\.?",
            value=r"[A-Z0-9][A-Z0-9\-/]{2,19}",
            score=0.85,
            name="personalnummer",
        ),
        LabelledValueRecognizer(
            EntityType.OTHER_ID,
            label=r"kunden(?:nummer|nr\.?)|vertrags(?:nummer|nr\.?)|versicherten(?:nummer|nr\.?)|"
            r"ausweis(?:nummer|nr\.?)|pass(?:nummer|nr\.?)|aktenzeichen|az\.|geschäftszeichen",
            value=r"[A-Z0-9][A-Za-z0-9\-/ ]{2,24}[A-Za-z0-9]",
            score=0.8,
            name="labelled_id",
        ),
        _pattern(
            EntityType.KFZ_KENNZEICHEN,
            "kfz",
            rf"\b[{_UPPER}]{{1,3}}[-\s][A-Z]{{1,2}}\s?\d{{1,4}}[EH]?\b",
            0.5,
            ["kennzeichen", "kfz", "auto", "wagen", "fahrzeug", "dienstwagen"],
        ),
        _pattern(
            EntityType.AKTENZEICHEN,
            "aktenzeichen",
            r"\b\d{1,3}\s?[A-Z][A-Za-z]{0,3}\s?\d{1,5}/\d{2,4}\b",
            0.6,
            ["aktenzeichen", "az", "verfahren", "gericht"],
        ),
        _pattern(
            EntityType.ADDRESS,
            "street",
            rf"\b[{_UPPER}][{_LOWER}]+(?:[-\s][{_UPPER}][{_LOWER}]+)*(?:{_STREET_SUFFIX})\s+\d{{1,4}}\s?[a-zA-Z]?\b",
            0.7,
            ["wohne", "adresse", "anschrift", "straße"],
        ),
        _pattern(
            EntityType.ADDRESS,
            "plz_ort",
            # Postcode and town stand on one line: never across a line break ("40817⏎Eintritt").
            rf"\b\d{{5}}[ \t]+[{_UPPER}][{_LOWER}]+(?:[ \t-][{_UPPER}][{_LOWER}]+)?\b",
            0.6,
            ["plz", "wohne", "adresse"],
        ),
        _pattern(
            EntityType.ORGANISATION,
            "legal_form",
            rf"\b(?:[{_UPPER}0-9][\w&.\-]*\s+){{0,4}}[{_UPPER}0-9][\w&.\-]*\s+(?:{_LEGAL_FORM})(?![\w])",
            0.7,
            [],
        ),
        _pattern(
            EntityType.EMAIL,
            "email",
            # No TLD validation (Presidio's recogniser rejects unknown TLDs such as .example).
            r"\b[A-Za-z0-9._%+-]+@(?:[A-Za-z0-9-]+\.)+[A-Za-z]{2,24}\b",
            0.9,
            [],
        ),
        _pattern(
            EntityType.DOMAIN,
            "domain",
            r"\b(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+(?:de|com|net|org|eu|info|biz|pl|at|ch|io|example)\b",
            0.6,
            [],
        ),
        _pattern(
            EntityType.PHONE,
            "phone_de",
            r"(?<![\w+])(?:\+49|0049|0)\s?\(?[1-9]\d{1,4}\)?[\s/-]?\d{2,}(?:[\s-]?\d{2,})*",
            0.6,
            ["telefon", "tel", "handy", "mobil", "erreichbar", "nummer"],
        ),
    ]
