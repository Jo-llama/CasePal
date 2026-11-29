"""Sealed text types — the only kinds of content that may cross the LLM boundary (ADR-0002).

A sealed text carries an HMAC receipt over (provenance, scope, sha256(text)). ``scope`` is the case
ID for case content and ``"public"`` for public legal sources. The LLM wrapper re-verifies every
receipt, so constructing one of these objects by hand (without the key) does not get text past
the boundary.

Who may seal what (enforced by ``tests/architecture``):

* ``seal_pseudonymised`` — only the pseudonymiser, after a clean second scan.
* ``seal_model_output`` — only ``casepal_llm`` (text the model returned).
* ``seal_public_legal`` — only legal-source ingestion (public statutes and decisions).

``repr``/``str`` never print the text, so an accidental f-string or log call cannot leak it.
"""

from __future__ import annotations

import hashlib
import hmac
from dataclasses import dataclass, field
from enum import StrEnum
from typing import ClassVar

PUBLIC_SCOPE = "public"


class Provenance(StrEnum):
    PSEUDONYMISED = "pseudonymised"
    MODEL_OUTPUT = "model_output"
    PUBLIC_LEGAL = "public_legal"


def _mac(key: bytes, provenance: Provenance, scope: str, text: str) -> str:
    message = b"\x00".join(
        [
            b"casepal-receipt-v1",
            provenance.value.encode(),
            scope.encode(),
            hashlib.sha256(text.encode("utf-8")).digest(),
        ]
    )
    return hmac.new(key, message, hashlib.sha256).hexdigest()


@dataclass(frozen=True, slots=True)
class SealedText:
    PROVENANCE: ClassVar[Provenance]

    text: str = field(repr=False)
    scope: str
    receipt: str = field(repr=False)

    def __repr__(self) -> str:
        return f"{type(self).__name__}(scope={self.scope!r}, chars={len(self.text)})"

    def __str__(self) -> str:
        return repr(self)


@dataclass(frozen=True, slots=True, repr=False)
class VerifiedPseudonymisedText(SealedText):
    """Case content that passed pseudonymisation and the second scan."""

    PROVENANCE: ClassVar[Provenance] = Provenance.PSEUDONYMISED


@dataclass(frozen=True, slots=True, repr=False)
class ModelOutput(SealedText):
    """Text produced by the model for this case (contains pseudonyms only)."""

    PROVENANCE: ClassVar[Provenance] = Provenance.MODEL_OUTPUT


@dataclass(frozen=True, slots=True, repr=False)
class PublicLegalText(SealedText):
    """Public legal source text (statutes, published decisions). Contains no case data."""

    PROVENANCE: ClassVar[Provenance] = Provenance.PUBLIC_LEGAL


_BY_PROVENANCE: dict[str, type[SealedText]] = {
    Provenance.PSEUDONYMISED.value: VerifiedPseudonymisedText,
    Provenance.MODEL_OUTPUT.value: ModelOutput,
    Provenance.PUBLIC_LEGAL.value: PublicLegalText,
}


def restore(provenance: str, text: str, scope: str, receipt: str) -> SealedText:
    """Rebuild a sealed text from storage (text + receipt are persisted together).

    This does not create trust: the LLM wrapper re-verifies the receipt, so a row changed in the
    database is rejected at the boundary.
    """
    cls = _BY_PROVENANCE.get(provenance)
    if cls is None:
        raise ValueError("unknown provenance")
    return cls(text, scope, receipt)


class ReceiptKey:
    """Issues and verifies receipts. Hold one instance per process; never log it."""

    __slots__ = ("_key",)

    def __init__(self, key: bytes) -> None:
        if len(key) < 32:
            raise ValueError("receipt key must be at least 32 bytes")
        self._key = key

    def __repr__(self) -> str:
        return "ReceiptKey(***)"

    def seal_pseudonymised(self, text: str, case_id: str) -> VerifiedPseudonymisedText:
        _require_case_scope(case_id)
        return VerifiedPseudonymisedText(
            text, case_id, _mac(self._key, Provenance.PSEUDONYMISED, case_id, text)
        )

    def seal_model_output(self, text: str, case_id: str) -> ModelOutput:
        _require_case_scope(case_id)
        return ModelOutput(text, case_id, _mac(self._key, Provenance.MODEL_OUTPUT, case_id, text))

    def seal_public_legal(self, text: str) -> PublicLegalText:
        return PublicLegalText(
            text, PUBLIC_SCOPE, _mac(self._key, Provenance.PUBLIC_LEGAL, PUBLIC_SCOPE, text)
        )

    def verify(self, sealed: SealedText) -> bool:
        if type(sealed) not in (VerifiedPseudonymisedText, ModelOutput, PublicLegalText):
            return False
        expected = _mac(self._key, sealed.PROVENANCE, sealed.scope, sealed.text)
        return hmac.compare_digest(expected, sealed.receipt)


def _require_case_scope(case_id: str) -> None:
    if not case_id or case_id == PUBLIC_SCOPE:
        raise ValueError("case content must be sealed with a real case ID")
