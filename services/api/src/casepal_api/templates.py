"""Case-type templates from config/templates/*.yaml (config, not code)."""

from __future__ import annotations

import re
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

from casepal_legal.catalogue import Trigger

# Always available in every template, so the agent keeps exactly two tools (brief §3).
EXTRA_FACT_KEYS = ("sonstiges", "rechtsfrage_mandant")


def _templates_dir() -> Path:
    here = Path(__file__).resolve()
    for parent in here.parents:
        if (parent / "config" / "templates").is_dir():
            return parent / "config" / "templates"
    return Path("/app/config/templates")


@dataclass(frozen=True)
class FactSpec:
    key: str
    required: bool
    label: str
    hint: str
    short: str = ""  # label in the lawyer's report ("Zugang der Kündigung")
    # a follow-up: asked (and, if required, required) only once a client's answer meets this
    ask_if: Trigger | None = None
    # document types (document_types keys) whose statement on this point settles it: the
    # document itself shows it (the letter its signer), so the client is not asked again
    settled_by: tuple[str, ...] = ()

    @property
    def report_label(self) -> str:
        return self.short or self.label


@dataclass(frozen=True)
class DocumentSpec:
    key: str
    label: str
    reason: str


@dataclass(frozen=True)
class DocumentTypeSpec:
    """A generic name for an uploaded document ("Abmahnung"), found by ``pattern`` in its
    pseudonymised text. Never derived from the file name, never from the model."""

    key: str
    label: str
    pattern: re.Pattern[str]
    checklist: str | None = None
    fallback: bool = False


@dataclass(frozen=True)
class CaseTemplate:
    id: str
    version: int
    area_of_law: str
    title: dict[str, str]
    facts: tuple[FactSpec, ...]
    documents: tuple[DocumentSpec, ...]
    max_rounds: int
    max_questions_per_turn: int
    document_types: tuple[DocumentTypeSpec, ...] = ()

    @property
    def fact_keys(self) -> tuple[str, ...]:
        return tuple(f.key for f in self.facts) + EXTRA_FACT_KEYS

    @property
    def required_keys(self) -> tuple[str, ...]:
        """Points required in every case (follow-ups only once triggered: ``open_points``)."""
        return tuple(f.key for f in self.facts if f.required and f.ask_if is None)

    def open_points(
        self, answered: Collection[str], values: Mapping[str, Sequence[str]]
    ) -> list[str]:
        """Required points not yet answered, in template order: the points required in every
        case and the follow-ups whose condition the client's answers (``values``; answers the
        client did not know left out) meet. Decided by code, never by the model (ADR-0027)."""
        return [
            f.key
            for f in self.facts
            if f.required
            and f.key not in answered
            and (f.ask_if is None or f.ask_if.matches(values))
        ]

    def fact(self, key: str) -> FactSpec | None:
        return next((f for f in self.facts if f.key == key), None)

    def document(self, key: str) -> DocumentSpec | None:
        return next((d for d in self.documents if d.key == key), None)

    def document_type(self, key: str) -> DocumentTypeSpec | None:
        return next((t for t in self.document_types if t.key == key), None)

    def classify(self, text: str) -> DocumentTypeSpec | None:
        """The type whose pattern occurs first in ``text``; form-only (fallback) types count
        only if no other type occurs."""
        for fallback in (False, True):
            hits = [
                (m.start(), i, t)
                for i, t in enumerate(self.document_types)
                if t.fallback is fallback and (m := t.pattern.search(text))
            ]
            if hits:
                return min(hits, key=lambda h: (h[0], h[1]))[2]
        return None


def _trigger(entry: dict[str, Any]) -> Trigger:
    unless = entry.get("unless")
    return Trigger(
        str(entry["fact"]),
        re.compile(str(entry["pattern"]), re.IGNORECASE),
        re.compile(str(unless), re.IGNORECASE) if unless else None,
    )


def _parse(data: dict[str, Any]) -> CaseTemplate:
    limits = data.get("limits", {})
    return CaseTemplate(
        id=str(data["id"]),
        version=int(data["version"]),
        area_of_law=str(data["area_of_law"]),
        title=dict(data["title"]),
        facts=tuple(
            FactSpec(
                str(f["key"]),
                bool(f.get("required", False)),
                str(f["label"]),
                str(f.get("hint", "")),
                str(f.get("short", "")),
                _trigger(f["ask_if"]) if f.get("ask_if") else None,
                tuple(str(k) for k in f.get("settled_by", ())),
            )
            for f in data.get("facts", [])
        ),
        documents=tuple(
            DocumentSpec(str(d["key"]), str(d["label"]), str(d["reason"]))
            for d in data.get("documents", [])
        ),
        max_rounds=int(limits.get("max_rounds", 12)),
        max_questions_per_turn=int(limits.get("max_questions_per_turn", 2)),
        document_types=tuple(
            DocumentTypeSpec(
                str(t["key"]),
                str(t["label"]),
                re.compile(str(t["pattern"]), re.IGNORECASE | re.MULTILINE),
                str(t["checklist"]) if t.get("checklist") else None,
                bool(t.get("fallback", False)),
            )
            for t in data.get("document_types", [])
        ),
    )


class TemplateRegistry:
    def __init__(self, directory: Path | None = None) -> None:
        self._templates: dict[str, CaseTemplate] = {}
        for path in sorted((directory or _templates_dir()).glob("*.yaml")):
            template = _parse(yaml.safe_load(path.read_text(encoding="utf-8")))
            keys = template.fact_keys
            if len(set(keys)) != len(keys):
                raise ValueError(f"duplicate fact keys in {path.name}")
            for i, spec in enumerate(template.facts):
                earlier = {f.key for f in template.facts[:i]}
                if spec.ask_if is not None and spec.ask_if.fact not in earlier:
                    raise ValueError(
                        f"ask_if of {spec.key} must name an earlier point in {path.name}"
                    )
                for settling in spec.settled_by:
                    if template.document_type(settling) is None:
                        raise ValueError(
                            f"settled_by of {spec.key}: unknown document type {settling} "
                            f"in {path.name}"
                        )
            for doc_type in template.document_types:
                if doc_type.checklist and template.document(doc_type.checklist) is None:
                    raise ValueError(f"unknown checklist item {doc_type.checklist} in {path.name}")
            self._templates[template.id] = template

    def get(self, template_id: str) -> CaseTemplate | None:
        return self._templates.get(template_id)

    def all(self) -> list[CaseTemplate]:
        return [self._templates[k] for k in sorted(self._templates)]
