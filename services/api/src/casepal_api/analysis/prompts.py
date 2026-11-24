"""Registers the issue catalogue (config files) as trusted static prompts at startup.

Only text from ``config/legal/issues`` is registered here — never case data (architecture test).
"""

from __future__ import annotations

from collections.abc import Iterable

from casepal_core.prompts import PromptRegistry
from casepal_legal.catalogue import Issue, IssueCatalogue


def issue_prompt_name(template: str, issue: Issue) -> str:
    return f"issue/{template}/{issue.key}"


def _issue_text(issue: Issue) -> str:
    norms = ", ".join(n.raw for n in issue.norms)
    return (
        f"\n\n## Prüfungspunkt: {issue.title}\n"
        f"Prüfungsfrage: {issue.question}\n"
        f"Ausgangsnormen: {norms}\n"
    )


def register_catalogues(registry: PromptRegistry, catalogues: Iterable[IssueCatalogue]) -> None:
    for catalogue in catalogues:
        for issue in catalogue.issues:
            registry.register_static(
                issue_prompt_name(catalogue.template, issue), _issue_text(issue)
            )
