from __future__ import annotations

import secrets

import pytest

from casepal_core.sealed import (
    ModelOutput,
    PublicLegalText,
    ReceiptKey,
    VerifiedPseudonymisedText,
)


def test_sealed_text_verifies(receipts: ReceiptKey) -> None:
    sealed = receipts.seal_pseudonymised("[PERSON_1] erhielt die Kündigung.", "case-1")
    assert receipts.verify(sealed)


def test_forged_receipt_is_rejected(receipts: ReceiptKey) -> None:
    forged = VerifiedPseudonymisedText("Rohtext", "case-1", "00" * 32)
    assert not receipts.verify(forged)


def test_receipt_from_other_key_is_rejected(receipts: ReceiptKey) -> None:
    other = ReceiptKey(secrets.token_bytes(32))
    assert not receipts.verify(other.seal_pseudonymised("text", "case-1"))


def test_tampered_text_or_scope_is_rejected(receipts: ReceiptKey) -> None:
    sealed = receipts.seal_pseudonymised("[PERSON_1]", "case-1")
    assert not receipts.verify(VerifiedPseudonymisedText("Max", sealed.scope, sealed.receipt))
    assert not receipts.verify(VerifiedPseudonymisedText(sealed.text, "case-2", sealed.receipt))


def test_provenance_cannot_be_swapped(receipts: ReceiptKey) -> None:
    out = receipts.seal_model_output("[PERSON_1]", "case-1")
    assert not receipts.verify(VerifiedPseudonymisedText(out.text, out.scope, out.receipt))
    legal = receipts.seal_public_legal("§ 4 KSchG")
    assert not receipts.verify(ModelOutput(legal.text, "case-1", legal.receipt))


def test_repr_and_str_never_show_text(receipts: ReceiptKey) -> None:
    sealed = receipts.seal_pseudonymised("geheimer Inhalt", "case-1")
    assert "geheim" not in repr(sealed)
    assert "geheim" not in str(sealed)
    assert "geheim" not in f"{sealed}"
    assert repr(receipts) == "ReceiptKey(***)"


def test_case_content_needs_case_scope(receipts: ReceiptKey) -> None:
    with pytest.raises(ValueError, match="case ID"):
        receipts.seal_pseudonymised("x", "public")
    with pytest.raises(ValueError, match="case ID"):
        receipts.seal_model_output("x", "")
    assert isinstance(receipts.seal_public_legal("§ 1 KSchG"), PublicLegalText)


def test_short_key_is_refused() -> None:
    with pytest.raises(ValueError, match="32 bytes"):
        ReceiptKey(b"short")
