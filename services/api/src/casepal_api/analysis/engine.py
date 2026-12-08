"""The analysis pipeline (brief §4, ADR-0021).

1. Facts: the current recorded facts (pseudonymised, with receipts); confirmed or not.
2. Issues: selected in code from the catalogue (always / triggers / tenure) — the model does not
   choose the legal framework.
3. Sources per issue: the catalogue norms looked up directly (exact §, all Absätze, Stand), plus
   decisions and further norms from the index via a public query. Every chunk is checked against
   the case dictionary before it is sealed (``Retriever.case_sources``).
4. One model call per issue: Gutachten via the ``gutachten`` tool.
5. Citation check in code: every §, Aktenzeichen, ECLI and quote; unverified stays visible.
6. Deadlines, risks and gaps in code; Tatbestand in code; transcript from storage.

The stored report is pseudonymised. Real values only at display time for the handling lawyer.
"""

from __future__ import annotations

import asyncio
import hashlib
import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime
from typing import Any, Protocol

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from casepal_api.agent.template_prompts import CERTAINTIES
from casepal_api.analysis import tatbestand
from casepal_api.analysis.confidence import cap_confidence, open_facts
from casepal_api.analysis.deadlines import compute as compute_deadlines
from casepal_api.analysis.prompts import issue_prompt_name
from casepal_api.db import (
    Case,
    Document,
    DocumentRequest,
    Fact,
    Message,
    Report,
    ReviewItem,
    SummaryConfirmation,
)
from casepal_api.templates import CaseTemplate, TemplateRegistry
from casepal_core.logging import get_logger
from casepal_core.prompts import PromptRegistry, TrustedPrompt
from casepal_core.sealed import restore
from casepal_legal.catalogue import Issue, IssueCatalogue, Selected
from casepal_legal.citations import CheckedCitation, CitationVerifier, shorten, strip_decisions
from casepal_legal.deadlines import Deadline
from casepal_legal.fassung import NEAR_MONTHS, Fassung, classify
from casepal_legal.index.base import SearchFilters
from casepal_legal.model import IndexedChunk, law_key, section_key
from casepal_legal.retrieve import CaseSources, Retriever, SealedSource
from casepal_llm import ChatMessage, ChatRequest, LLMClient, Part, Role, ToolSpec

_log = get_logger("analysis")

REPORT_VERSION = 1
GUTACHTEN = "gutachten"
FIELDS = ("obersatz", "voraussetzungen", "subsumtion", "ergebnis", "konfidenz", "offene_fragen")
CONFIDENCE = ("hoch", "mittel", "niedrig")
DECISION_KINDS = frozenset({"file_number", "ecli"})
DECISIONS_PER_ISSUE = 3
EXTRA_NORMS_PER_ISSUE = 2
MAX_SOURCES = 16
DECIDED_FROM = date(2010, 1, 1)

NOT_COVERED = (
    "Landesrecht (z. B. Landesgesetze, landesrechtliche Sonderregeln) ist nicht erfasst.",
    "Kommentarliteratur und Aufsätze sind nicht erfasst.",
    "EU-Recht (EUR-Lex) ist im MVP nicht angebunden.",
    "Tarifverträge, Betriebsvereinbarungen und der Arbeitsvertrag selbst wurden nicht "
    "rechtlich ausgewertet, soweit sie nicht als Unterlage vorliegen.",
    "Rechtsprechung: Bundesarbeitsgericht seit 2010 (NeuRIS, Testphase) und eine Auswahl "
    "instanzgerichtlicher Entscheidungen (Open Legal Data); keine Vollständigkeit.",
)
NOTICES = (
    "Arbeitsmaterial für die zuständige Anwältin bzw. den zuständigen Anwalt. Keine "
    "Rechtsberatung der Mandantin bzw. des Mandanten.",
    "Fristen sind maschinell berechnet und von der Anwältin bzw. vom Anwalt zu bestätigen.",
    "Zitate mit Status „nicht verifiziert“ konnten im Index nicht gefunden werden.",
)


class AnalysisVault(Protocol):
    def match(self, case_id: str, text: str) -> Sequence[object]: ...


def gutachten_tool(prompts: PromptRegistry) -> ToolSpec:
    properties: dict[str, Any] = {f: {"type": "string"} for f in FIELDS}
    properties["konfidenz"] = {"type": "string", "enum": list(CONFIDENCE)}
    return ToolSpec(
        name=GUTACHTEN,
        description=prompts.get("tool_gutachten"),
        parameters={
            "type": "object",
            "properties": properties,
            "required": list(FIELDS),
            "additionalProperties": False,
        },
    )


@dataclass
class _IssueSources:
    sealed: CaseSources
    norms_missing: list[str]


class AnalysisEngine:
    def __init__(
        self,
        sessions: sessionmaker[Session],
        llm: LLMClient,
        prompts: PromptRegistry,
        templates: TemplateRegistry,
        catalogues: Mapping[str, IssueCatalogue],
        retriever: Retriever,
        vault: AnalysisVault,
        *,
        model_name: str = "mock",
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self._sessions = sessions
        self._llm = llm
        self._prompts = prompts
        self._templates = templates
        self._catalogues = catalogues
        self._retriever = retriever
        self._verifier = CitationVerifier(retriever.index)
        self._vault = vault
        self._model_name = model_name
        self._clock = clock or (lambda: datetime.now(UTC))

    # ---- lifecycle ------------------------------------------------------------------------

    def create(self, case_id: str, trigger: str, requested_by: str | None = None) -> str:
        with self._sessions.begin() as s:
            report = Report(case_id=case_id, trigger=trigger, requested_by=requested_by)
            s.add(report)
            s.flush()
            report_id = report.id
        _log.info("report.queued", case_id=case_id, report_id=report_id, source=trigger)
        return report_id

    async def run(self, report_id: str) -> str:
        with self._sessions.begin() as s:
            report = s.get(Report, report_id)
            if report is None or report.status not in ("queued", "failed"):
                return report.status if report else "missing"
            report.status = "running"
            case_id = report.case_id
            case = s.get(Case, case_id)
            if case is not None:
                case.status = "analysing"
        started = self._clock()
        try:
            content = await self._build(case_id)
        except Exception as exc:  # the report shows "failed"; details only as type in the log
            _log.exception("report.failed", case_id=case_id, report_id=report_id)
            with self._sessions.begin() as s:
                report = s.get(Report, report_id)
                if report is not None:
                    report.status = "failed"
                    report.reason = type(exc).__name__.lower()[:32]
                    report.finished_at = self._clock()
            return "failed"
        with self._sessions.begin() as s:
            report = s.get(Report, report_id)
            if report is None:  # deleted while running (case purged)
                return "missing"
            report.status, report.content, report.finished_at = "ready", content, self._clock()
            case = s.get(Case, case_id)
            if case is not None:
                case.status = "report_ready"
        _log.info(
            "report.ready",
            case_id=case_id,
            report_id=report_id,
            duration_ms=round((self._clock() - started).total_seconds() * 1000),
        )
        return "ready"

    # ---- building ---------------------------------------------------------------------------

    def _p(self, name: str) -> TrustedPrompt:
        return self._prompts.get(name)

    def _load(
        self, case_id: str
    ) -> tuple[Case, CaseTemplate, list[Fact], list[Fact], set[str], dict[str, Any]]:
        with self._sessions() as s:
            case = s.get(Case, case_id)
            if case is None:
                raise LookupError("case not found")
            template = self._templates.get(case.template_id)
            if template is None:
                raise LookupError("template not found")
            facts = list(
                s.scalars(
                    select(Fact)
                    .where(Fact.case_id == case_id, Fact.superseded_by.is_(None))
                    .order_by(Fact.created_at)
                )
            )
            superseded = list(
                s.scalars(
                    select(Fact).where(Fact.case_id == case_id, Fact.superseded_by.is_not(None))
                )
            )
            confirmation = s.scalar(
                select(SummaryConfirmation)
                .where(SummaryConfirmation.case_id == case_id)
                .order_by(SummaryConfirmation.confirmed_at.desc())
            )
            confirmed = set(confirmation.fact_ids) if confirmation else set()
            extra = self._case_extras(s, case_id)
        return case, template, facts, superseded, confirmed, extra

    @staticmethod
    def _case_extras(s: Session, case_id: str) -> dict[str, Any]:
        messages = list(
            s.scalars(select(Message).where(Message.case_id == case_id).order_by(Message.seq))
        )
        requests = list(
            s.scalars(select(DocumentRequest).where(DocumentRequest.case_id == case_id))
        )
        documents = list(s.scalars(select(Document).where(Document.case_id == case_id)))
        open_reviews = list(
            s.scalars(
                select(ReviewItem).where(ReviewItem.case_id == case_id, ReviewItem.status == "open")
            )
        )
        return {
            "transcript": [
                {
                    "seq": m.seq,
                    "sender": m.sender,
                    "status": m.status,
                    "text": m.text if m.status == "accepted" else None,
                    "created_at": m.created_at.isoformat(),
                }
                for m in messages
            ],
            "requested": [r.checklist_key for r in requests],
            "documents": [
                {
                    "id": d.id,
                    "checklist_key": d.checklist_key,
                    "status": d.status,
                    "pages": d.page_count,
                }
                for d in documents
            ],
            "open_reviews": len(open_reviews),
        }

    async def _build(self, case_id: str) -> dict[str, Any]:
        case, template, facts, superseded, confirmed, extra = self._load(case_id)
        catalogue = self._catalogues.get(template.id)
        if catalogue is None:
            raise LookupError("no issue catalogue for template")
        by_key: dict[str, list[str]] = {}
        for f in facts:
            by_key.setdefault(f.key, []).append(f.value)
        selected = catalogue.select(by_key)
        # Statutes are taken in the version in force on the Stichtag where the index keeps one
        # (ADR-0024); without a Stichtag, or before the stored history, the current version.
        stichtag = catalogue.stichtag(by_key)

        assessments: list[dict[str, Any]] = []
        all_sources: dict[str, IndexedChunk] = {}
        excluded_total = 0
        for item in selected:
            sources = await self._sources(case_id, item.issue, stichtag)
            excluded_total += len(sources.sealed.excluded)
            for src in sources.sealed.sources:
                all_sources[src.chunk.id] = src.chunk
            assessments.append(
                await self._assess(case_id, template, catalogue, item, facts, sources, stichtag)
            )

        today = self._clock().date()
        deadlines = compute_deadlines(case, facts, today, [s.issue.key for s in selected])
        quellen = self._source_list(all_sources.values())
        fassung_gaps = (
            _check_fassung(quellen, stichtag, catalogue.stichtag_label)
            if catalogue.stichtag_fact
            else []
        )
        return {
            "version": REPORT_VERSION,
            "meta": self._meta(case, template, catalogue, facts, confirmed),
            "summary": self._summary(assessments, deadlines),
            "tatbestand": tatbestand.build(template, facts, superseded, confirmed),
            "wuerdigung": assessments,
            "fristen": [d.as_dict() for d in deadlines],
            "risiken": self._risks(selected, deadlines, by_key),
            "luecken": self._gaps(template, facts, confirmed, extra, assessments, excluded_total)
            + fassung_gaps,
            "stichtag": (
                {
                    "label": catalogue.stichtag_label,
                    "date": stichtag.isoformat() if stichtag else None,
                }
                if catalogue.stichtag_fact
                else None
            ),
            "quellen": quellen,
            "nicht_abgedeckt": list(NOT_COVERED),
            "hinweise": list(NOTICES),
            "dokumente": extra["documents"],
            "transkript": extra["transcript"],
        }

    def _meta(
        self,
        case: Case,
        template: CaseTemplate,
        catalogue: IssueCatalogue,
        facts: Sequence[Fact],
        confirmed: set[str],
    ) -> dict[str, Any]:
        prompt_names = ("analysis_system", "analysis_task", "tool_gutachten")
        catalogue_hash = hashlib.sha256(
            "|".join(f"{i.key}:{i.question}:{i.query}" for i in catalogue.issues).encode()
        ).hexdigest()[:16]
        return {
            "case_reference": case.reference,
            "template": f"{template.id} v{template.version}",
            "generated_at": self._clock().isoformat(),
            "model": self._model_name,
            "prompts": {n: self._p(n).sha256[:16] for n in prompt_names},
            "catalogue": catalogue_hash,
            "facts_total": len(facts),
            "facts_confirmed": sum(1 for f in facts if f.id in confirmed),
            "confirmed_by_client": bool(confirmed),
            "bundesland": case.bundesland,
        }

    async def _contains_case_entity(self, case_id: str, text: str) -> bool:
        return bool(await asyncio.to_thread(self._vault.match, case_id, text))

    async def _sources(self, case_id: str, issue: Issue, stichtag: date | None) -> _IssueSources:
        index = self._retriever.index
        chunks: dict[str, IndexedChunk] = {}
        missing: list[str] = []
        for ref in issue.norms:
            found = await index.norm(
                law_key(ref.law) or "", section_key(ref.section) or "", on=stichtag
            )
            if ref.paragraph:
                found = [c for c in found if c.paragraph in (None, ref.paragraph)]
            if not found:
                missing.append(ref.raw)
            for c in found:
                chunks.setdefault(c.id, c)
        catalogue_query = self._catalogue_query(issue)
        decisions = await self._retriever.search(
            catalogue_query,
            filters=SearchFilters(
                kinds=("decision",), decided_from=DECIDED_FROM, in_force_on=stichtag
            ),
            top_k=DECISIONS_PER_ISSUE,
        )
        statutes = await self._retriever.search(
            catalogue_query,
            filters=SearchFilters(kinds=("statute",), in_force_on=stichtag),
            top_k=6,
        )
        extra = [h.chunk for h in statutes if h.chunk.id not in chunks][:EXTRA_NORMS_PER_ISSUE]
        ordered = [*chunks.values(), *extra, *(h.chunk for h in decisions)][:MAX_SOURCES]
        sealed = await self._retriever.case_sources(case_id, ordered, self._contains_case_entity)
        return _IssueSources(sealed, missing)

    def _catalogue_query(self, issue: Issue) -> Any:
        for catalogue in self._catalogues.values():
            if catalogue.get(issue.key) is issue:
                return catalogue.query_for(issue)
        raise LookupError("issue not in catalogue")

    def _facts_parts(
        self, template: CaseTemplate, facts: Sequence[Fact], case_id: str
    ) -> list[Part]:
        parts: list[Part] = [self._p("analysis_facts_header"), self._p("data_block_open")]
        sep, nl = self._p("separator"), self._p("newline")
        for f in facts:
            if f.certainty not in CERTAINTIES:
                continue
            value = restore(f.value_provenance, f.value, case_id, f.value_receipt)
            parts += [
                self._p(f"fact_key/{template.id}/{f.key}"),
                sep,
                self._p(f"certainty/{f.certainty}"),
                sep,
                self._p(f"fact_source/{f.source_kind}"),
                sep,
                value,  # type: ignore[list-item]  # re-verified by the wrapper
                nl,
            ]
        parts.append(self._p("data_block_close"))
        return parts

    async def _assess(
        self,
        case_id: str,
        template: CaseTemplate,
        catalogue: IssueCatalogue,
        item: Selected,
        facts: Sequence[Fact],
        sources: _IssueSources,
        stichtag: date | None,
    ) -> dict[str, Any]:
        issue = item.issue
        sealed: list[SealedSource] = sources.sealed.sources
        user: list[Part] = self._facts_parts(template, facts, case_id)
        user.append(self._p("analysis_sources_header"))
        if sealed:
            user += [s.text for s in sealed]  # type: ignore[misc]
        else:
            user.append(self._p("analysis_no_sources"))
        user.append(self._p("analysis_task"))
        request = ChatRequest(
            case_id=case_id,
            purpose="analysis_issue",
            messages=(
                ChatMessage(
                    Role.SYSTEM,
                    (
                        self._p("analysis_system"),
                        self._p(issue_prompt_name(catalogue.template, issue)),
                    ),
                ),
                ChatMessage(Role.USER, tuple(user)),
            ),
            tools=(gutachten_tool(self._prompts),),
            max_output_tokens=2500,
            temperature=0.1,
        )
        result = await self._llm.complete(request)
        texts: dict[str, str] = {}
        status = "no_structured_output"
        call = next((c for c in result.tool_calls if c.name == GUTACHTEN), None)
        if call is not None:
            try:
                args = self._llm.tool_arguments(call, case_id)
            except ValueError:
                args = {}
            if set(args) == set(FIELDS) and args["konfidenz"].text in CONFIDENCE:
                texts = {k: v.text.strip() for k, v in args.items()}
                status = "ok"
        if status != "ok":
            texts = {f: "" for f in FIELDS}
            texts["subsumtion"] = result.content.text.strip()
            texts["konfidenz"] = "niedrig"
        provided = [s.chunk for s in sealed]
        body = "\n".join(texts[f] for f in FIELDS if f != "konfidenz")
        checked = await self._verifier.check(body, provided, on=stichtag)
        # A decision not in the index came from the model's memory, not from the sources it was
        # given: it leaves the text and is listed apart, unchecked (ADR-0011).
        unchecked = [
            c for c in checked if c.citation.kind in DECISION_KINDS and c.reason == "not_in_index"
        ]
        apart: list[dict[str, str]] = []
        if unchecked:
            values = [c.citation.value or "" for c in unchecked]
            removed: list[str] = []
            for f in FIELDS:
                if f != "konfidenz":
                    texts[f], gone = strip_decisions(texts[f], values)
                    removed += [r for r in gone if r not in removed]
            for c in unchecked:
                value = " ".join((c.citation.value or "").split())
                raw = next((r for r in removed if value in " ".join(r.split())), value)
                apart.append({"display": c.display, "raw": raw})
            body = "\n".join(texts[f] for f in FIELDS if f != "konfidenz")
            checked = await self._verifier.check(body, provided, on=stichtag)
        unverified = sum(1 for c in checked if c.status != "verified")
        certainties: dict[str, list[str]] = {}
        for fact in facts:
            certainties.setdefault(fact.key, []).append(fact.certainty)
        labels = {
            key: spec.report_label
            for key in issue.needed_facts
            if (spec := template.fact(key)) is not None
        }
        model_confidence = texts["konfidenz"]
        texts["konfidenz"], confidence_reasons = cap_confidence(
            model_confidence,
            unverified=unverified,
            removed=len(apart),
            open_facts=open_facts(issue.needed_facts, certainties, labels),
        )
        _log.info(
            "analysis.issue",
            case_id=case_id,
            status=status,
            reason=issue.key,
            count=len(checked),
            failed=unverified,
        )
        return {
            "issue": issue.key,
            "title": issue.title,
            "question": issue.question,
            "selected_because": item.reason,
            "norms": [n.raw for n in issue.norms],
            "norms_missing_in_index": sources.norms_missing,
            "status": status,
            **{f: texts[f] for f in FIELDS},
            "citations": [await self._citation(case_id, c) for c in checked],
            "konfidenz_modell": model_confidence,
            "konfidenz_gruende": confidence_reasons,
            "unverified": unverified,
            "entscheidungen_ungeprueft": apart,
            "sources": [
                {
                    "label": s.label,
                    "chunk_id": s.chunk.id,
                    "citation": s.chunk.citation,
                    "url": s.chunk.url,
                    "excerpt": shorten(s.chunk.text),
                }
                for s in sealed
            ],
            "sources_excluded": len(sources.sealed.excluded),
        }

    async def _citation(self, case_id: str, checked: CheckedCitation) -> dict[str, Any]:
        """The citation with its source text, unless that text was not cleared for this case.

        Sources given to the model passed the case-dictionary check (ADR-0021); a text the
        verifier found elsewhere in the index is checked here before it is stored.
        """
        out = checked.as_dict()
        excerpt = checked.excerpt
        if excerpt and not checked.provided and await self._contains_case_entity(case_id, excerpt):
            out["excerpt"] = None
        return out

    # ---- deterministic sections -------------------------------------------------------------

    @staticmethod
    def _summary(
        assessments: Sequence[dict[str, Any]], deadlines: Sequence[Deadline]
    ) -> dict[str, Any]:
        return {
            "fristen": [
                {
                    "title": d.title,
                    "end_text": d.as_dict()["end_text"],
                    "urgent": d.urgent,
                    "expired": d.expired,
                }
                for d in deadlines
            ],
            "punkte": [
                {
                    "issue": a["issue"],
                    "title": a["title"],
                    "ergebnis": a["ergebnis"],
                    "konfidenz": a["konfidenz"],
                    "unverified": a["unverified"],
                }
                for a in assessments
            ],
        }

    @staticmethod
    def _risks(
        selected: Sequence[Selected],
        deadlines: Sequence[Deadline],
        facts: Mapping[str, Sequence[str]],
    ) -> list[dict[str, str]]:
        risks: list[dict[str, str]] = []
        keys = {s.issue.key for s in selected}
        for d in deadlines:
            if d.expired:
                risks.append(
                    {
                        "text": "Klagefrist möglicherweise abgelaufen: nachträgliche Zulassung "
                        "prüfen (Antrag innerhalb von zwei Wochen nach Behebung des Hindernisses).",
                        "basis": "§ 5 KSchG",
                    }
                )
            elif d.urgent:
                risks.append(
                    {
                        "text": f"Klagefrist läuft in {d.remaining_days} Tag(en) ab "
                        f"({d.as_dict()['end_text']}).",
                        "basis": d.basis,
                    }
                )
        if "vollmacht" in keys:
            risks.append(
                {
                    "text": "Eine Zurückweisung mangels Vollmachtsurkunde muss unverzüglich "
                    "erfolgen (in der Regel innerhalb etwa einer Woche).",
                    "basis": "§ 174 BGB",
                }
            )
        if "abfindung" in keys:
            risks.append(
                {
                    "text": "Angebot (Abfindung/Aufhebungsvertrag): Annahmefristen und mögliche "
                    "sozialrechtliche Folgen (Sperrzeit, SGB III – nicht im Index) prüfen.",
                    "basis": "§ 1a KSchG",
                }
            )
        registered = " ".join(facts.get("arbeitssuchend_gemeldet", ())).casefold()
        if not registered or registered.startswith(("nein", "noch nicht", "nicht")):
            risks.append(
                {
                    "text": "Meldung als arbeitsuchend nicht bestätigt: Meldepflicht innerhalb "
                    "von drei Tagen nach Kenntnis des Beendigungszeitpunkts (SGB III – nicht im "
                    "Index); Hinweis an die Mandantschaft durch die Kanzlei.",
                    "basis": "§ 38 Abs. 1 SGB III",
                }
            )
        return risks

    @staticmethod
    def _gaps(
        template: CaseTemplate,
        facts: Sequence[Fact],
        confirmed: set[str],
        extra: Mapping[str, Any],
        assessments: Sequence[dict[str, Any]],
        excluded: int,
    ) -> list[dict[str, str]]:
        gaps: list[dict[str, str]] = []
        values: dict[str, list[str]] = {}
        for f in facts:
            if f.certainty != "unbekannt":
                values.setdefault(f.key, []).append(f.value)
        for key in template.open_points({f.key for f in facts}, values):
            spec = template.fact(key)
            label = spec.report_label if spec else key
            gaps.append({"kind": "fact_missing", "text": f"Nicht erfasst: {label}"})
        for f in facts:
            if f.certainty in ("vermutet", "unbekannt") and f.key != tatbestand.QUESTION_KEY:
                fact_spec = template.fact(f.key)
                label = fact_spec.report_label if fact_spec else f.key
                gaps.append({"kind": "fact_uncertain", "text": f"{f.certainty}: {label}"})
        if not confirmed:
            gaps.append(
                {
                    "kind": "not_confirmed",
                    "text": "Die Zusammenfassung ist von der Mandantschaft nicht bestätigt.",
                }
            )
        ready = {d["checklist_key"] for d in extra["documents"] if d["status"] == "ready"}
        for key in extra["requested"]:
            if key not in ready:
                doc_spec = template.document(key)
                gaps.append(
                    {
                        "kind": "document_missing",
                        "text": f"Angefordert, nicht (verwertbar) vorliegend: "
                        f"{doc_spec.label if doc_spec else key}",
                    }
                )
        if extra["open_reviews"]:
            gaps.append(
                {
                    "kind": "under_review",
                    "text": f"{extra['open_reviews']} Nachricht(en)/Unterlage(n) zur manuellen "
                    "Prüfung zurückgehalten – nicht in der Analyse berücksichtigt.",
                }
            )
        for a in assessments:
            if a["status"] != "ok":
                gaps.append(
                    {
                        "kind": "assessment_missing",
                        "text": f"Keine strukturierte Prüfung: {a['title']}",
                    }
                )
            if a["unverified"]:
                gaps.append(
                    {
                        "kind": "unverified_citations",
                        "text": f"{a['unverified']} nicht verifizierte Zitate: {a['title']}",
                    }
                )
            if a.get("entscheidungen_ungeprueft"):
                gaps.append(
                    {
                        "kind": "unchecked_decisions",
                        "text": f"{len(a['entscheidungen_ungeprueft'])} vom Modell zusätzlich "
                        f"genannte Entscheidung(en) ohne Beleg, aus dem Text entfernt: "
                        f"{a['title']}",
                    }
                )
            for norm in a["norms_missing_in_index"]:
                gaps.append({"kind": "norm_missing", "text": f"Nicht im Index: {norm}"})
        if excluded:
            gaps.append(
                {
                    "kind": "sources_excluded",
                    "text": f"{excluded} Quelle(n) ausgeschlossen, weil sie Namen aus diesem Fall "
                    "enthalten.",
                }
            )
        return gaps

    @staticmethod
    def _source_list(chunks: Sequence[IndexedChunk] | Any) -> list[dict[str, Any]]:
        """One entry per § (statutes) and per decision, however many chunks were used."""
        groups: dict[tuple[str, str], list[IndexedChunk]] = {}
        for c in chunks:
            key = (c.doc_key, c.section or "") if c.kind == "statute" else (c.doc_key, "")
            groups.setdefault(key, []).append(c)
        out = []
        for (_, section), members in groups.items():
            first = sorted(members, key=lambda c: c.locator)[0]
            statute = first.kind == "statute"
            out.append(
                {
                    "chunk_ids": sorted(c.id for c in members),
                    "kind": first.kind,
                    "citation": f"{section} {first.law}" if statute else first.citation,
                    "law": first.law if statute else None,
                    "title": first.heading if statute else first.title,
                    "url": first.url,
                    "version_date": first.version_date.isoformat() if first.version_date else None,
                    # set when a superseded version was used (in force on the Stichtag)
                    "valid_to": first.valid_to.isoformat() if first.valid_to else None,
                    "decision_date": (
                        first.decision_date.isoformat() if first.decision_date else None
                    ),
                    "licence": first.licence,
                    "attribution": first.attribution,
                }
            )
        return sorted(out, key=_source_order)


def _de(day: date) -> str:
    return day.strftime("%d.%m.%Y")


def _check_fassung(
    quellen: list[dict[str, Any]], stichtag: date | None, label: str
) -> list[dict[str, str]]:
    """Mark statute sources whose indexed version may not be the one in force on the Stichtag.

    In code, not by the model (ADR-0021): the index holds only the current version of each law,
    and GII's Stand is the date of the latest amending law for the whole law. Sets ``fassung``
    on every source and returns one gap per affected law.
    """
    for entry in quellen:
        entry["fassung"] = None
    statutes = [e for e in quellen if e["kind"] == "statute"]
    if not statutes:
        return []
    if stichtag is None:
        return [
            {
                "kind": "stichtag_unbekannt",
                "text": f"Stichtag ({label}) nicht erfasst: Fassung der zitierten Gesetze nicht "
                "geprüft. Der Index enthält nur die aktuelle Fassung.",
            }
        ]
    gaps: dict[str, dict[str, str]] = {}
    for entry in statutes:
        stand = date.fromisoformat(entry["version_date"]) if entry["version_date"] else None
        found = classify(stand, stichtag)
        entry["fassung"] = found.value if found else None
        law = str(entry["law"])
        if found is None or law in gaps:
            continue
        when = f"{label} am {_de(stichtag)}"
        if stand is None:
            text = f"{law}: Stand unbekannt – Fassung zum Stichtag ({when}) prüfen."
        elif found is Fassung.NACH_STICHTAG:
            text = (
                f"{law}: Stand {_de(stand)} (letztes Änderungsgesetz) liegt nach dem Stichtag "
                f"({when}). Die zitierten Vorschriften können sich seitdem geändert haben – "
                "Fassung zum Stichtag prüfen."
            )
        else:
            text = (
                f"{law}: letztes Änderungsgesetz vom {_de(stand)}, weniger als {NEAR_MONTHS} "
                f"Monate vor dem Stichtag ({when}). Inkrafttreten der Änderung prüfen – Fassung "
                "zum Stichtag prüfen."
            )
        gaps[law] = {"kind": f"fassung_{found.value}", "text": text}
    return list(gaps.values())


def _source_order(entry: Mapping[str, Any]) -> tuple[bool, str, int, str]:
    """Statutes first, by law and § number (§ 4 before § 23); then decisions by citation."""
    if entry["kind"] != "statute":
        return (True, "", 0, str(entry["citation"]))
    match = re.match(r"§\s*(\d+)([a-z]*)\s+(.+)$", str(entry["citation"]))
    if match is None:
        return (False, str(entry["citation"]), 0, "")
    return (False, match.group(3), int(match.group(1)), match.group(2))
