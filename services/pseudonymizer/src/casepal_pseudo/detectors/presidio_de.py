"""Presidio with a German spaCy model plus casepal's German recognisers."""

from __future__ import annotations

from presidio_analyzer import AnalyzerEngine, RecognizerRegistry
from presidio_analyzer.nlp_engine import NlpEngineProvider
from presidio_analyzer.predefined_recognizers import (
    EmailRecognizer,
    IbanRecognizer,
    PhoneRecognizer,
    SpacyRecognizer,
    UrlRecognizer,
)

from casepal_core.pii import EntityType
from casepal_pseudo.detectors.base import DetectedSpan, DetectorUnavailable
from casepal_pseudo.detectors.recognizers import LANG, german_recognizers

_MAP: dict[str, EntityType | None] = {
    "PERSON": EntityType.PERSON,
    "LOCATION": EntityType.LOCATION,
    "ORGANISATION": EntityType.ORGANISATION,
    "EMAIL_ADDRESS": EntityType.EMAIL,
    "IBAN_CODE": EntityType.IBAN,
    "PHONE_NUMBER": EntityType.PHONE,
    "URL": EntityType.DOMAIN,
    **{e.value: e for e in EntityType},
}


class PresidioDetector:
    name = "presidio"

    def __init__(self, model: str = "de_core_news_lg", score_threshold: float = 0.35) -> None:
        self._threshold = score_threshold
        try:
            provider = NlpEngineProvider(
                nlp_configuration={
                    "nlp_engine_name": "spacy",
                    "models": [{"lang_code": LANG, "model_name": model}],
                    "ner_model_configuration": {
                        "model_to_presidio_entity_mapping": {
                            "PER": "PERSON",
                            "LOC": "LOCATION",
                            "ORG": "ORGANISATION",
                        },
                        "labels_to_ignore": ["MISC"],
                        "low_confidence_score_multiplier": 0.4,
                        "low_score_entity_names": [],
                    },
                }
            )
            registry = RecognizerRegistry(supported_languages=[LANG])
            registry.add_recognizer(
                SpacyRecognizer(
                    supported_language=LANG,
                    supported_entities=["PERSON", "LOCATION", "ORGANISATION"],
                )
            )
            registry.add_recognizer(EmailRecognizer(supported_language=LANG))
            registry.add_recognizer(IbanRecognizer(supported_language=LANG))
            registry.add_recognizer(UrlRecognizer(supported_language=LANG))
            registry.add_recognizer(
                PhoneRecognizer(supported_language=LANG, supported_regions=("DE", "AT", "CH", "PL"))
            )
            for recognizer in german_recognizers():
                registry.add_recognizer(recognizer)
            self._engine = AnalyzerEngine(
                nlp_engine=provider.create_engine(), registry=registry, supported_languages=[LANG]
            )
        except Exception as exc:  # model missing, config error
            raise DetectorUnavailable(self.name, type(exc).__name__) from None

    def detect(self, text: str) -> list[DetectedSpan]:
        try:
            results = self._engine.analyze(
                text=text, language=LANG, score_threshold=self._threshold
            )
        except Exception as exc:
            raise DetectorUnavailable(self.name, type(exc).__name__) from None
        spans: list[DetectedSpan] = []
        for r in results:
            mapped = _MAP.get(r.entity_type, EntityType.OTHER_ID)
            spans.append(
                DetectedSpan(r.start, r.end, mapped, r.entity_type, self.name, float(r.score))
            )
        return spans
