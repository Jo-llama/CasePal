from __future__ import annotations

from collections.abc import Callable, Sequence

import pytest

from casepal_core.sealed import ReceiptKey
from casepal_pseudo.config import load_generalisation, load_keep_policy
from casepal_pseudo.detectors.base import Detector
from casepal_pseudo.detectors.presidio_de import PresidioDetector
from casepal_pseudo.pipeline import Pseudonymiser
from casepal_vault.store import VaultStore

PseudonymiserFactory = Callable[[Sequence[Detector]], Pseudonymiser]


@pytest.fixture(scope="session")
def presidio() -> PresidioDetector:
    return PresidioDetector()  # loads de_core_news_lg once per test session


@pytest.fixture
def make_pseudonymiser(vault_store: VaultStore, receipts: ReceiptKey) -> PseudonymiserFactory:
    def make(detectors: Sequence[Detector]) -> Pseudonymiser:
        return Pseudonymiser(
            detectors, vault_store, receipts, load_keep_policy(), load_generalisation()
        )

    return make
