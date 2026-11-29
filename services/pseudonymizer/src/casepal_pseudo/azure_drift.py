"""Nightly drift check: real Azure AI Language PII vs. the CI recording (ADR-0003).

    python -m casepal_pseudo.azure_drift --endpoint https://<lang>.cognitiveservices.azure.com
    python -m casepal_pseudo.azure_drift --endpoint ... --update   # rewrite the recording

Only the synthetic corpus is ever sent. Exit code 1 on drift.
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import UTC, datetime
from pathlib import Path

from casepal_pseudo.detectors.azure_language import AzureLanguageDetector

REPO = Path(__file__).resolve().parents[4]
CORPUS = REPO / "tests" / "leak" / "corpus" / "messages.json"
RECORDING = Path(__file__).resolve().parents[2] / "recordings" / "azure_pii_corpus.json"


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--endpoint", required=True)
    parser.add_argument("--update", action="store_true")
    args = parser.parse_args()

    detector = AzureLanguageDetector(args.endpoint)
    corpus = json.loads(CORPUS.read_text(encoding="utf-8"))
    documents = []
    for item in corpus["messages"]:
        entities = sorted({(e["category"], e["text"]) for e in detector.raw_entities(item["text"])})
        documents.append(
            {"id": item["id"], "entities": [{"category": c, "text": t} for c, t in entities]}
        )

    recorded = json.loads(RECORDING.read_text(encoding="utf-8"))
    old = {
        d["id"]: {(e["category"], e["text"]) for e in d["entities"]} for d in recorded["documents"]
    }
    drift = 0
    for doc in documents:
        new = {(e["category"], e["text"]) for e in doc["entities"]}
        before = old.get(doc["id"], set())
        for c, t in sorted(new - before):
            print(f"{doc['id']}: + {c}: {t}")  # synthetic data only
            drift += 1
        for c, t in sorted(before - new):
            print(f"{doc['id']}: - {c}: {t}")
            drift += 1

    if args.update:
        RECORDING.write_text(
            json.dumps(
                {
                    "source": f"azure_language recorded {datetime.now(UTC).date().isoformat()}",
                    "documents": documents,
                },
                ensure_ascii=False,
                indent=2,
            )
            + "\n",
            encoding="utf-8",
        )
        print("recording updated")
        return 0
    print(f"drift: {drift} difference(s)")
    return 1 if drift else 0


if __name__ == "__main__":
    sys.exit(main())
