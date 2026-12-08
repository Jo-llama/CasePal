"""The confidence shown to the lawyer is capped by code, not left to the model alone."""

from pathlib import Path

import pytest

from casepal_api.analysis.confidence import cap_confidence, open_facts
from casepal_api.templates import TemplateRegistry
from casepal_legal.catalogue import IssueCatalogue

ROOT = Path(__file__).resolve().parents[3]
LABELS = {"zugang_datum": "Zugang der Kündigung", "betriebsrat_anhoerung": "Anhörung des BR"}


def test_open_facts_are_missing_unknown_or_only_presumed() -> None:
    certainties = {
        "zugang_datum": ["sicher"],
        "gruende": ["vermutet"],
        "betriebsrat_anhoerung": ["unbekannt"],
        "abmahnungen": ["vermutet", "sicher"],
    }
    needed = ("zugang_datum", "gruende", "betriebsrat_anhoerung", "abmahnungen", "betriebsgroesse")
    assert open_facts(needed, certainties, LABELS) == [
        "gruende nur vermutet",
        "Anhörung des BR unbekannt",
        "betriebsgroesse fehlt",
    ]


@pytest.mark.parametrize(
    ("model", "unverified", "removed", "facts", "expected"),
    [
        ("hoch", 0, 0, [], ("hoch", [])),
        ("hoch", 1, 0, [], ("mittel", ["1 Zitat nicht verifiziert"])),
        ("hoch", 2, 0, [], ("mittel", ["2 Zitate nicht verifiziert"])),
        ("hoch", 0, 1, [], ("mittel", ["1 Entscheidung ohne Beleg entfernt"])),
        ("hoch", 0, 0, ["X unbekannt"], ("mittel", ["X unbekannt"])),
        # the model's own lower rating stands; the reasons are kept
        ("niedrig", 1, 0, [], ("niedrig", ["1 Zitat nicht verifiziert"])),
        (
            "mittel",
            0,
            2,
            ["Y fehlt"],
            ("mittel", ["2 Entscheidungen ohne Beleg entfernt", "Y fehlt"]),
        ),
    ],
)
def test_the_confidence_is_capped_with_its_reasons(
    model: str, unverified: int, removed: int, facts: list[str], expected: tuple[str, list[str]]
) -> None:
    assert (
        cap_confidence(model, unverified=unverified, removed=removed, open_facts=facts) == expected
    )


def test_every_fact_an_issue_needs_is_a_point_of_its_template() -> None:
    templates = TemplateRegistry(ROOT / "config" / "templates")
    for path in (ROOT / "config" / "legal" / "issues").glob("*.yaml"):
        catalogue = IssueCatalogue.load(path)
        template = templates.get(catalogue.template)
        assert template is not None, catalogue.template
        keys = set(template.fact_keys)
        for issue in catalogue.issues:
            assert set(issue.needed_facts) <= keys, issue.key
