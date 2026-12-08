"""The pseudonymisation pipeline (brief §2, ADR-0003). Synchronous; fails closed.

1. Neutralise [ ] < > typed by the client (no forged tokens, no escaping the data block).
2. Generalise quasi-identifiers (head counts, dates of birth).
3. Dictionary match against the case vault (structured capture + earlier detections).
4. Run every detector. Any detector unavailable → FailClosed(detector_unavailable).
5. Drop kept spans (legal vocabulary, statutes, federal states, dates, quantities).
6. Register new entities in the vault, then match the dictionary again so further mentions in
   the same text (e.g. a first word of a company name) are caught too.
7. Merge overlapping spans (dictionary first, then longer, then higher score) and replace.
8. Second scan: dictionary + every detector on the result, with the tokens' counter digits
   masked so they cannot join a neighbouring number. A hit reaching into a token is judged by
   the part outside it. Any hit outside pseudonym tokens that is not kept →
   FailClosed(residual_pii), unless the case vault changed meanwhile (texts pseudonymised in
   parallel): then the whole text runs once more. Detector unavailable →
   FailClosed(detector_unavailable).
9. Seal the result with a receipt (VerifiedPseudonymisedText). ``redactions`` lists every replaced
   or generalised range in *input* offsets (NFC text), for redacting document images.
"""

from __future__ import annotations

import re
import time
import unicodedata
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import date
from typing import Protocol

from casepal_core.logging import get_logger
from casepal_core.pii import (
    IDENTIFIER_TYPES,
    TOKEN_PATTERN,
    Accepted,
    DictMatch,
    EntityType,
    FailClosed,
    Finding,
)
from casepal_core.sealed import ReceiptKey
from casepal_pseudo.config import GeneralisationConfig, KeepPolicy
from casepal_pseudo.detectors.base import DetectedSpan, Detector, DetectorUnavailable
from casepal_pseudo.generalise import generalise

_log = get_logger("pseudonymizer")

# Characters with structural meaning in prompts: "[" "]" form pseudonym tokens, "<" ">" the
# <daten> block. Client text can therefore neither forge a token nor close the data block.
_NEUTRALISE = str.maketrans({"[": "(", "]": ")", "<": "‹", ">": "›"})


class VaultPort(Protocol):
    def match(self, case_id: str, text: str) -> list[DictMatch]: ...

    def resolve_or_create(self, case_id: str, entity_type: EntityType, surface: str) -> str: ...


@dataclass(frozen=True, slots=True)
class _Span:
    start: int
    end: int
    token: str | None
    entity_type: EntityType | None
    priority: int  # 3 dictionary, 2 identifier pattern, 1 NER / other
    score: float


def _merge(spans: Sequence[_Span]) -> list[_Span]:
    ordered = sorted(spans, key=lambda s: (-s.priority, -(s.end - s.start), -s.score, s.start))
    chosen: list[_Span] = []
    for span in ordered:
        if all(span.end <= c.start or span.start >= c.end for c in chosen):
            chosen.append(span)
    return sorted(chosen, key=lambda s: s.start)


def _merge_ranges(ranges: Sequence[tuple[int, int]]) -> tuple[tuple[int, int], ...]:
    merged: list[tuple[int, int]] = []
    for start, end in sorted(r for r in ranges if r[1] > r[0]):
        if merged and start <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], end))
        else:
            merged.append((start, end))
    return tuple(merged)


def _token_ranges(text: str) -> list[tuple[int, int]]:
    return [(m.start(), m.end()) for m in TOKEN_PATTERN.finditer(text)]


def _mask_token_digits(text: str) -> str:
    """Same length, with the counter digits of each token replaced: they are CasePal's own and
    must not join a neighbouring date or number into something that reads as a phone number."""
    return TOKEN_PATTERN.sub(lambda m: re.sub(r"\d", "X", m.group()), text)


def _outside(text: str, start: int, end: int, tokens: Sequence[tuple[int, int]]) -> str:
    """``text[start:end]`` with every part that lies inside a token blanked out."""
    chars = list(text[start:end])
    for a, b in tokens:
        for i in range(max(a, start), min(b, end)):
            chars[i - start] = " "
    return "".join(chars)


class Pseudonymiser:
    def __init__(
        self,
        detectors: Sequence[Detector],
        vault: VaultPort,
        receipts: ReceiptKey,
        keep: KeepPolicy,
        generalisation: GeneralisationConfig,
        today: Callable[[], date] = date.today,
    ) -> None:
        if not detectors:
            raise ValueError("at least one detector is required")
        self._detectors = list(detectors)
        self._vault = vault
        self._receipts = receipts
        self._keep = keep
        self._generalisation = generalisation
        self._today = today

    @property
    def detector_names(self) -> list[str]:
        return [d.name for d in self._detectors]

    def _detect_all(self, text: str) -> list[DetectedSpan] | FailClosed:
        spans: list[DetectedSpan] = []
        for detector in self._detectors:
            try:
                spans.extend(detector.detect(text))
            except DetectorUnavailable as exc:
                return FailClosed("detector_unavailable", detector=exc.detector)
            except Exception:  # any detector bug is treated as unavailability
                return FailClosed("detector_unavailable", detector=detector.name)
        return spans

    def _relevant(self, text: str, spans: Sequence[DetectedSpan]) -> list[DetectedSpan]:
        out = []
        for s in spans:
            if s.entity_type is None or s.end <= s.start:
                continue
            if self._keep.keeps(text[s.start : s.end]):
                continue
            out.append(s)
        return out

    def pseudonymise(self, case_id: str, text: str) -> Accepted | FailClosed:
        started = time.monotonic()
        try:
            outcome = self._run(case_id, text)
        except Exception as exc:  # vault unreachable, bug — never let raw text through
            _log.error("pseudonymise.error", case_id=case_id, error_type=type(exc).__name__.lower())
            outcome = FailClosed("pipeline_error")
        if isinstance(outcome, FailClosed):
            _log.warning(
                "pseudonymise.fail_closed",
                case_id=case_id,
                reason=outcome.reason,
                detector=outcome.detector or "none",
                entity_types=sorted({f.entity_type.lower() for f in outcome.findings}),
                fail_closed=True,
                duration_ms=round((time.monotonic() - started) * 1000),
            )
        else:
            _log.info(
                "pseudonymise.accepted",
                case_id=case_id,
                pseudonyms=list(outcome.tokens),
                count=len(outcome.tokens),
                duration_ms=round((time.monotonic() - started) * 1000),
            )
        return outcome

    def _run(self, case_id: str, text: str, *, retry: bool = True) -> Accepted | FailClosed:
        # 1. normalise and neutralise forged tokens
        text = unicodedata.normalize("NFC", text).translate(_NEUTRALISE)
        # 2. generalise
        generalised = generalise(text, self._generalisation, self._today())
        work = generalised.text

        # 3./4. dictionary + detectors
        detected = self._detect_all(work)
        if isinstance(detected, FailClosed):
            return detected
        relevant = self._relevant(work, detected)

        # 6. register new entities, then dictionary match (now including them)
        dictionary_before = self._vault.match(case_id, work)
        covered = [(m.start, m.end) for m in dictionary_before]
        detected_tokens: dict[tuple[int, int], str] = {}
        for s in relevant:
            if any(s.start >= a and s.end <= b for a, b in covered):
                continue  # already a known value
            assert s.entity_type is not None  # noqa: S101 - filtered in _relevant
            detected_tokens[(s.start, s.end)] = self._vault.resolve_or_create(
                case_id, s.entity_type, work[s.start : s.end]
            )
        dictionary = self._vault.match(case_id, work)

        spans = [_Span(m.start, m.end, m.token, None, 3, 1.0) for m in dictionary]
        spans += [
            _Span(
                s.start,
                s.end,
                detected_tokens.get((s.start, s.end)),
                s.entity_type,
                2 if s.entity_type in IDENTIFIER_TYPES else 1,
                s.score,
            )
            for s in relevant
        ]

        # 7. merge and replace (right to left)
        tokens_used: list[str] = []
        redactions: list[tuple[int, int]] = list(generalised.tracked.edited)
        out = work
        for span in reversed(_merge(spans)):
            redactions.append(generalised.tracked.input_range(span.start, span.end))
            token = span.token
            if token is None:  # a detector span inside a known value that won the merge
                assert span.entity_type is not None  # noqa: S101
                token = self._vault.resolve_or_create(
                    case_id, span.entity_type, work[span.start : span.end]
                )
            tokens_used.append(token)
            out = out[: span.start] + token + out[span.end :]

        # 8. second scan
        residual = self._second_scan(case_id, out)
        if isinstance(residual, FailClosed):
            # Another text of the same case (documents dropped together) may have registered a
            # value after this run's dictionary match: run once more against the vault as it is
            # now. That run has its own second scan, so this never lets anything through.
            if retry and residual.reason == "residual_pii":
                known_now = {m.token for m in self._vault.match(case_id, work)}
                if known_now != {m.token for m in dictionary}:
                    _log.info("pseudonymise.retried", case_id=case_id, reason=residual.reason)
                    return self._run(case_id, text, retry=False)
            return residual

        # 9. seal
        sealed = self._receipts.seal_pseudonymised(out, case_id)
        return Accepted(
            text=sealed.text,
            scope=sealed.scope,
            receipt=sealed.receipt,
            tokens=tuple(sorted(set(tokens_used))),
            generalisations=generalised.applied,
            redactions=_merge_ranges(redactions),
        )

    def _second_scan(self, case_id: str, text: str) -> FailClosed | None:
        tokens = _token_ranges(text)

        def outside_tokens(start: int, end: int) -> bool:
            return not any(start >= a and end <= b for a, b in tokens)

        findings: list[Finding] = []
        for m in self._vault.match(case_id, text):
            if outside_tokens(m.start, m.end):
                findings.append(Finding("dictionary", m.start, m.end, "dictionary"))
        scan = _mask_token_digits(text)
        detected = self._detect_all(scan)
        if isinstance(detected, FailClosed):
            return detected
        for s in self._relevant(scan, detected):
            # A span reaching into a token is judged by what lies outside it ("8] 01.03.2019").
            if outside_tokens(s.start, s.end) and not self._keep.keeps(
                _outside(scan, s.start, s.end, tokens)
            ):
                assert s.entity_type is not None  # noqa: S101
                findings.append(Finding(s.entity_type.value, s.start, s.end, s.detector))
        if findings:
            return FailClosed("residual_pii", findings=tuple(findings))
        return None
