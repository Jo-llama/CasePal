"use client";

import { useState } from "react";

import { highlight, splitCited } from "@/lib/cite";

export type Citation = {
  kind: string;
  raw?: string;
  display: string;
  status: string;
  reason: string;
  url?: string | null;
  version_date: string | null;
  excerpt?: string | null;
  highlight?: string | null;
};
const REASON: Record<string, string> = {
  not_in_index: "nicht im Index",
  law_missing: "Gesetz nicht angegeben",
  paragraph_missing: "Absatz nicht vorhanden",
  not_in_sources: "nicht wortgleich in den Quellen",
};

export type Source = { label: string; citation?: string; url?: string; excerpt?: string };

/** The source text for one citation, with the quoted words marked. */
export function SourceExcerpt({ excerpt, quote, url }: { excerpt?: string | null; quote?: string | null; url?: string | null }) {
  if (!excerpt) return <p className="note">Kein Quellentext gespeichert.</p>;
  const [before, marked, after] = highlight(excerpt, quote ?? null);
  return (
    <blockquote className="source-excerpt">
      {before}
      {marked && <mark>{marked}</mark>}
      {after}
      {url && (
        <>
          {" "}
          <a href={url} target="_blank" rel="noopener noreferrer">
            Volltext
          </a>
        </>
      )}
    </blockquote>
  );
}

function sourceFor(ref: string, sources: Source[]): Source | undefined {
  return sources.find((s) => s.label.startsWith(ref));
}

/** Report text in which every citation and [Q…] label opens its source text right below. */
export function CitedText({ text, citations, sources }: { text: string; citations: Citation[]; sources: Source[] }) {
  const [open, setOpen] = useState<string | null>(null);
  const passages = citations.map((c) => c.raw ?? "").filter(Boolean);
  const pieces = splitCited(text, passages);
  const matching = open ? citations.filter((c) => c.raw === open) : [];
  const source = open ? sourceFor(open, sources) : undefined;
  return (
    <>
      {pieces.map((p, i) => {
        if ("text" in p) return <span key={i}>{p.text}</span>;
        const cited = citations.filter((c) => c.raw === p.ref);
        const unverified = cited.some((c) => c.status !== "verified");
        const known = cited.length > 0 || sourceFor(p.ref, sources) !== undefined;
        if (!known) return <span key={i}>{p.ref}</span>;
        return (
          <button
            key={i}
            type="button"
            className={`cite-ref ${unverified ? "unverified" : "verified"}`}
            aria-expanded={open === p.ref}
            onClick={() => setOpen(open === p.ref ? null : p.ref)}
          >
            {p.ref}
          </button>
        );
      })}
      {open && (
        <div className="cite-panel" role="region" aria-label={`Quelle zu ${open}`}>
          {source && (
            <div>
              <strong>{source.label}</strong>
              <SourceExcerpt excerpt={source.excerpt} url={source.url} />
            </div>
          )}
          {matching.map((c) => (
            <div key={`${c.kind}-${c.display}`}>
              <strong className={`citation ${c.status}`}>
                {c.status === "verified" ? "✓" : "✗"} {c.display}
              </strong>
              {c.version_date ? ` (Stand ${c.version_date})` : ""}
              {c.status === "verified" ? (
                <SourceExcerpt excerpt={c.excerpt} quote={c.highlight} url={c.url} />
              ) : (
                <span className="note"> – nicht verifiziert: {REASON[c.reason] ?? c.reason}</span>
              )}
            </div>
          ))}
        </div>
      )}
    </>
  );
}
