"""The Konfidenz shown for an issue: the model's rating, capped by what code can see.

The model rates its own assessment (hoch / mittel / niedrig). That rating is uncalibrated and
blind to the citation check, so code caps it at "mittel" when a citation failed the check, a
decision without a source was removed, or a fact the issue rests on is missing, unknown or only
presumed, and keeps the reasons so the lawyer sees why (ADR-0011).
"""

from collections.abc import Mapping, Sequence

ORDER = ("niedrig", "mittel", "hoch")
CAP = "mittel"


def _count(n: int, one: str, many: str) -> str:
    return f"{n} {one if n == 1 else many}"


def open_facts(
    needed: Sequence[str],
    certainties: Mapping[str, Sequence[str]],
    labels: Mapping[str, str],
) -> list[str]:
    """Needed facts that are missing, only unknown, or only presumed, as short reasons."""
    out: list[str] = []
    for key in needed:
        label = labels.get(key, key)
        found = certainties.get(key, ())
        if not found:
            out.append(f"{label} fehlt")
        elif all(c == "unbekannt" for c in found):
            out.append(f"{label} unbekannt")
        elif "sicher" not in found:
            out.append(f"{label} nur vermutet")
    return out


def cap_confidence(
    model: str, *, unverified: int, removed: int, open_facts: Sequence[str]
) -> tuple[str, list[str]]:
    """The capped rating and the reasons for it (kept even where the model rated lower)."""
    reasons: list[str] = []
    if unverified:
        reasons.append(_count(unverified, "Zitat", "Zitate") + " nicht verifiziert")
    if removed:
        reasons.append(_count(removed, "Entscheidung", "Entscheidungen") + " ohne Beleg entfernt")
    reasons += open_facts
    if reasons and ORDER.index(model) > ORDER.index(CAP):
        return CAP, reasons
    return model, reasons
