"""Developer CLI (public legal data only).

python -m casepal_legal ingest [--source gii|neuris|oldp|eurlex ...] [--limit N]
python -m casepal_legal search "Klagefrist Kündigungsschutzklage" [--top 5]
python -m casepal_legal norm KSchG 4
python -m casepal_legal decision "2 AZR 682/12"
python -m casepal_legal stats
python -m casepal_legal snapshot --catalogue config/legal/issues/kuendigung.yaml --out eval/…json

``search`` is keyword-only: CLI input is not sealed, so it is never embedded or sent to a model.
"""

from __future__ import annotations

import argparse
import asyncio
import json
from dataclasses import asdict
from pathlib import Path

from casepal_legal.catalogue import IssueCatalogue
from casepal_legal.factory import legal_runtime
from casepal_legal.index.base import Hit, SearchIndex
from casepal_legal.model import (
    IndexedChunk,
    SourceId,
    chunk_to_json,
    file_number_key,
    law_key,
    section_key,
)


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


async def _snapshot(index: SearchIndex, catalogue_path: Path, out: Path) -> None:
    """Every chunk of every norm named in the catalogue (public statute text, no embeddings):
    the offline index for the eval set."""
    catalogue = IssueCatalogue.load(catalogue_path)
    chunks: dict[str, IndexedChunk] = {}
    for issue in catalogue.issues:
        for ref in issue.norms:
            for chunk in await index.norm(law_key(ref.law) or "", section_key(ref.section) or ""):
                chunks[chunk.id] = chunk
    ordered = sorted(chunks.values(), key=lambda c: (c.doc_key, c.locator))
    payload = json.dumps([chunk_to_json(c) for c in ordered], ensure_ascii=False, indent=1)
    await asyncio.to_thread(_write, out, payload + "\n")
    print(f"{len(ordered)} chunks → {out}")


def _show(chunk: IndexedChunk, score: float | None = None) -> None:
    head = f"[{score:.4f}] " if score is not None else ""
    stand = f" (Stand {chunk.version_date})" if chunk.version_date else ""
    print(f"{head}{chunk.citation}{stand} — {chunk.heading or chunk.title}")
    print(f"    {chunk.url}")
    print("    " + chunk.text[:240].replace("\n", " ") + ("…" if len(chunk.text) > 240 else ""))
    if chunk.attribution:
        print(f"    {chunk.attribution}")


async def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="casepal_legal")
    sub = parser.add_subparsers(dest="command", required=True)
    ingest = sub.add_parser("ingest")
    ingest.add_argument("--source", action="append", choices=[s.value for s in SourceId])
    ingest.add_argument("--limit", type=int)
    search = sub.add_parser("search")
    search.add_argument("query")
    search.add_argument("--top", type=int, default=5)
    norm = sub.add_parser("norm")
    norm.add_argument("law")
    norm.add_argument("section")
    decision = sub.add_parser("decision")
    decision.add_argument("file_number")
    sub.add_parser("stats")
    snapshot = sub.add_parser("snapshot")
    snapshot.add_argument("--catalogue", required=True)
    snapshot.add_argument("--out", required=True)
    args = parser.parse_args(argv)

    async with legal_runtime() as runtime:
        if args.command == "ingest":
            sources = [SourceId(s) for s in args.source] if args.source else None
            for stats in await runtime.ingest(sources, limit=args.limit):
                print(json.dumps(asdict(stats), ensure_ascii=False))
        elif args.command == "search":
            hits: list[Hit] = await runtime.retriever.keyword(args.query, top_k=args.top)
            for hit in hits:
                _show(hit.chunk, hit.score)
        elif args.command == "norm":
            for chunk in await runtime.index.norm(
                law_key(args.law) or "", section_key(args.section) or ""
            ):
                _show(chunk)
        elif args.command == "decision":
            for chunk in await runtime.index.decisions(
                file_number_key=file_number_key(args.file_number)
            ):
                _show(chunk)
        elif args.command == "stats":
            print(json.dumps(await runtime.index.counts()))
        elif args.command == "snapshot":
            await _snapshot(runtime.index, Path(args.catalogue), Path(args.out))
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
