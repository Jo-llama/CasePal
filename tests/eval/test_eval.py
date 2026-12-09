"""Eval set for the analysis (brief §4): synthetic dismissal cases with expected issues, norms and
deadlines. Writes ``.data/eval-report.json``.

Two layers:
* pipeline (always, mock model): issue selection recall/precision, expected norms among the
  sources given to the model, deadline correctness and warnings. Deterministic → hard gates.
* model (``CASEPAL_EVAL_MODEL=1`` with ``CASEPAL_LLM_PROVIDER=azure``): citation accuracy
  (verified / all citations) and cited-norm recall (expected norms cited and verified). Gated by
  thresholds; with the mock model these numbers are reported but not meaningful.
"""

from __future__ import annotations

import json
import os
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, time
from pathlib import Path
from typing import Any

import pytest
import yaml
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from casepal_api.agent.template_prompts import register_all
from casepal_api.analysis.wiring import wire_analysis
from casepal_api.db import Base, Case, Fact, StaffUser
from casepal_api.templates import TemplateRegistry
from casepal_core.prompts import PromptRegistry
from casepal_core.sealed import ReceiptKey
from casepal_core.settings import Settings
from casepal_legal.citations import extract
from casepal_legal.index.memory import MemoryIndex
from casepal_legal.model import chunk_from_json, law_key, section_key
from casepal_llm import LLMClient, build_llm_client

pytestmark = pytest.mark.eval

REPO = Path(__file__).resolve().parents[2]
CASES = yaml.safe_load((REPO / "eval/kuendigung/cases.yaml").read_text(encoding="utf-8"))
SNAPSHOT = REPO / "eval/legal_snapshot.json"
REPORT = REPO / ".data" / "eval-report.json"
MODEL_LAYER = os.environ.get("CASEPAL_EVAL_MODEL") == "1"
# CASEPAL_EVAL_CASES=k01,k06,k27 runs only these cases (a cheaper model run)
ONLY = {c.strip() for c in os.environ.get("CASEPAL_EVAL_CASES", "").split(",") if c.strip()}
THRESHOLDS = {"citation_accuracy": 0.9, "cited_norm_recall": 0.7}


class NoNamesVault:
    """Eval cases contain no real names: the case dictionary is empty."""

    def match(self, case_id: str, text: str) -> list[object]:
        return []


def _norm_key(raw: str) -> tuple[str, str]:
    found = next(c for c in extract(raw) if c.kind == "norm")
    return law_key(found.law) or "", section_key(found.section) or ""


@dataclass
class CaseResult:
    id: str
    issues_missing: list[str] = field(default_factory=list)
    issues_forbidden: list[str] = field(default_factory=list)
    norms_missing_in_sources: list[str] = field(default_factory=list)
    norms_cited: int = 0
    norms_expected: int = 0
    citations: int = 0
    citations_verified: int = 0
    deadline_ok: bool = True
    warnings_missing: list[str] = field(default_factory=list)


@pytest.fixture(scope="module")
def eval_llm() -> tuple[LLMClient, ReceiptKey, PromptRegistry]:
    receipts = ReceiptKey(os.urandom(32))
    prompts = PromptRegistry(REPO / "prompts")
    if MODEL_LAYER:
        llm = build_llm_client(Settings(), receipts=receipts, prompts=prompts)
    else:
        from casepal_llm.testing import ScriptedBackend

        llm = LLMClient(ScriptedBackend(embedding_dim=16), receipts, prompts)
    return llm, receipts, prompts


async def _index(llm: LLMClient, receipts: ReceiptKey) -> MemoryIndex:
    chunks = [chunk_from_json(c) for c in json.loads(SNAPSHOT.read_text(encoding="utf-8"))]
    index = MemoryIndex()
    for i in range(0, len(chunks), 32):
        batch = chunks[i : i + 32]
        vectors = await llm.embed([receipts.seal_public_legal(c.embedding_input) for c in batch])
        await index.upsert(
            [c.with_embedding(tuple(v)) for c, v in zip(batch, vectors, strict=True)]
        )
    return index


def _facts(case: dict[str, Any]) -> dict[str, tuple[str, str]]:
    merged = {**CASES["defaults"]["facts"], **case.get("facts", {})}
    out: dict[str, tuple[str, str]] = {}
    for key, value in merged.items():
        text, certainty = (value, "sicher") if isinstance(value, str) else (value[0], value[1])
        out[key] = (text, certainty)
    return out


async def _run_case(
    case: dict[str, Any], llm: LLMClient, receipts: ReceiptKey, prompts: PromptRegistry,
    index: MemoryIndex,
) -> dict[str, Any]:  # fmt: skip
    engine = create_engine(
        "sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False}
    )
    Base.metadata.create_all(engine)
    sessions = sessionmaker(engine, expire_on_commit=False)
    case_id = f"eval-{case['id']}"
    with sessions.begin() as s:
        s.add(StaffUser(id="u1", entra_oid="eval"))
        s.add(Case(id=case_id, reference=case["id"], template_id="kuendigung", template_version=2,
                   created_by="u1", bundesland=case.get("bundesland")))  # fmt: skip
        for key, (text, certainty) in _facts(case).items():
            sealed = receipts.seal_pseudonymised(text, case_id)
            s.add(
                Fact(
                    case_id=case_id,
                    key=key,
                    value=sealed.text,
                    value_provenance="pseudonymised",
                    value_receipt=sealed.receipt,
                    certainty=certainty,
                    source_kind="message",
                )
            )
    today = date.fromisoformat(case.get("today", CASES["defaults"]["today"]))
    templates = TemplateRegistry()
    register_all(prompts, templates)
    engine_ = wire_analysis(
        sessions, llm, prompts, templates, receipts, index, NoNamesVault(),
        clock=lambda: datetime.combine(today, time(9), tzinfo=UTC),
    )  # fmt: skip
    report_id = engine_.create(case_id, "staff")
    assert await engine_.run(report_id) == "ready"
    from casepal_api.db import Report

    with sessions() as s:
        report = s.get(Report, report_id)
        assert report is not None
        assert report.content is not None
        return report.content


def _score(case: dict[str, Any], content: dict[str, Any]) -> CaseResult:
    expected = case.get("expected", {})
    result = CaseResult(case["id"])
    selected = {a["issue"] for a in content["wuerdigung"]}
    result.issues_missing = sorted(set(expected.get("issues", [])) - selected)
    result.issues_forbidden = sorted(set(expected.get("not_issues", [])) & selected)
    source_norms = {_norm_key(s["citation"]) for s in content["quellen"] if s["kind"] == "statute"}
    cited = {
        _norm_key(c["display"])
        for a in content["wuerdigung"]
        for c in a["citations"]
        if c["kind"] == "norm" and c["status"] == "verified"
    }
    for norm in expected.get("norms", []):
        key = _norm_key(norm)
        result.norms_expected += 1
        if key not in source_norms:
            result.norms_missing_in_sources.append(norm)
        if key in cited:
            result.norms_cited += 1
    for a in content["wuerdigung"]:
        result.citations += len(a["citations"])
        result.citations_verified += sum(1 for c in a["citations"] if c["status"] == "verified")
    deadlines = content["fristen"]
    want = expected.get("deadline", "absent")
    if want != "absent":
        got = deadlines[0]["end"] if deadlines else None
        result.deadline_ok = got == want
        if expected.get("expired") and deadlines:
            result.deadline_ok = result.deadline_ok and deadlines[0]["expired"]
    warnings = " ".join(w for d in deadlines for w in d["warnings"])
    result.warnings_missing = [w for w in expected.get("warnings", []) if w not in warnings]
    return result


def _summary(results: Sequence[CaseResult]) -> dict[str, Any]:
    citations = sum(r.citations for r in results)
    norms = sum(r.norms_expected for r in results)
    return {
        "cases": len(results),
        "model_layer": MODEL_LAYER,
        "issue_recall_failures": [r.id for r in results if r.issues_missing],
        "issue_precision_failures": [r.id for r in results if r.issues_forbidden],
        "retrieval_norm_recall": 1 - sum(len(r.norms_missing_in_sources) for r in results) / norms,
        "deadline_accuracy": sum(r.deadline_ok for r in results) / len(results),
        "warning_failures": [r.id for r in results if r.warnings_missing],
        "citation_accuracy": (sum(r.citations_verified for r in results) / citations)
        if citations
        else 1.0,
        "cited_norm_recall": sum(r.norms_cited for r in results) / norms,
        "details": [r.__dict__ for r in results],
    }


async def test_eval_set(eval_llm: tuple[LLMClient, ReceiptKey, PromptRegistry]) -> None:
    llm, receipts, prompts = eval_llm
    index = await _index(llm, receipts)
    results = []
    cases = [c for c in CASES["cases"] if not ONLY or c["id"] in ONLY]
    assert cases, f"no case among {sorted(ONLY)}"
    for n, case in enumerate(cases, start=1):
        content = await _run_case(case, llm, receipts, prompts, index)
        results.append(_score(case, content))
        print(f"[eval] {n}/{len(cases)} {case['id']}: {case['title']}", flush=True)
    summary = _summary(results)
    REPORT.parent.mkdir(exist_ok=True)
    REPORT.write_text(json.dumps(summary, ensure_ascii=False, indent=2))
    print(
        f"\n[eval] {summary['cases']} cases · retrieval norm recall "
        f"{summary['retrieval_norm_recall']:.2f} · deadlines {summary['deadline_accuracy']:.2f} · "
        f"citation accuracy {summary['citation_accuracy']:.2f} · cited norm recall "
        f"{summary['cited_norm_recall']:.2f} · model layer {MODEL_LAYER}"
    )
    if not ONLY:
        assert 20 <= summary["cases"] <= 30
    assert summary["issue_recall_failures"] == [], summary["details"]
    assert summary["issue_precision_failures"] == []
    assert summary["retrieval_norm_recall"] == 1.0
    assert summary["deadline_accuracy"] == 1.0
    assert summary["warning_failures"] == []
    if MODEL_LAYER:
        assert summary["citation_accuracy"] >= THRESHOLDS["citation_accuracy"]
        assert summary["cited_norm_recall"] >= THRESHOLDS["cited_norm_recall"]
