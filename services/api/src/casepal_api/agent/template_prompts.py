"""Turns case-type templates (config files) into trusted static prompts at startup.

Only text from ``config/templates`` is registered here — never case data (architecture test).
"""

from __future__ import annotations

from casepal_api.templates import EXTRA_FACT_KEYS, CaseTemplate, TemplateRegistry
from casepal_core.prompts import PromptRegistry

CERTAINTIES = ("sicher", "vermutet", "unbekannt")
# Where a fact came from, shown to the model beside it: the person's own account or a document
# (a document's statement, often the employer's, never replaces the person's account).
FACT_SOURCES = {
    "message": "Person",
    "client_correction": "Person (Korrektur)",
    "document": "Unterlage",
}
CLIENT_SOURCES = frozenset({"message", "client_correction"})

_EXTRA_LABELS = {
    "sonstiges": "Sonstige Information, die zu keinem anderen Punkt passt",
    "rechtsfrage_mandant": (
        "Rechtliche Frage der Mandantin/des Mandanten an die Kanzlei (nicht beantworten)"
    ),
}


def _template_text(t: CaseTemplate) -> str:
    lines = [
        "",
        f"## Vorlage: {t.title.get('de', t.id)}",
        "",
        "Zu klärende Punkte (Schlüssel – Frage – Hinweis; * = Pflicht):",
    ]
    for f in t.facts:
        star = "*" if f.required else " "
        # a follow-up: asked only once the person's answer to the earlier point calls for it
        when = f" (Nachfrage zu `{f.ask_if.fact}`, nur wenn zutreffend)" if f.ask_if else ""
        lines.append(f"- {star} `{f.key}`{when} – {f.label} – {f.hint}")
    for key in EXTRA_FACT_KEYS:
        lines.append(f"-   `{key}` – {_EXTRA_LABELS[key]}")
    lines += ["", "Unterlagen (Schlüssel – Bezeichnung – Zweck):"]
    for d in t.documents:
        lines.append(f"- `{d.key}` – {d.label} – {d.reason}")
    lines += [
        "",
        f"Höchstens {t.max_questions_per_turn} Fragen pro Nachricht.",
        "",
    ]
    return "\n".join(lines)


def register_all(registry: PromptRegistry, templates: TemplateRegistry) -> None:
    for c in CERTAINTIES:
        registry.register_static(f"certainty/{c}", c)
    for kind, label in FACT_SOURCES.items():
        registry.register_static(f"fact_source/{kind}", label)
    for t in templates.all():
        registry.register_static(f"template/{t.id}", _template_text(t))
        for key in t.fact_keys:
            registry.register_static(f"fact_key/{t.id}/{key}", key)
        for d in t.documents:
            registry.register_static(f"doc/{t.id}/{d.key}", f"- {d.key}: {d.label}\n")
            registry.register_static(f"doc_label/{t.id}/{d.key}", f"Unterlage: {d.label}\n")
        for dt in t.document_types:
            registry.register_static(f"doc_type/{t.id}/{dt.key}", f"- {dt.label}\n")
    registry.register_static("doc_label/other", "Unterlage: sonstiges Dokument\n")
    registry.register_static("doc_type/other", "- sonstiges Dokument\n")
