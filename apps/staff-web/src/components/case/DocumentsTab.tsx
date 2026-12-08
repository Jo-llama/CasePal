"use client";

import { useEffect, useState } from "react";

import { api, download, objectUrl, type View } from "@/lib/api";
import { dateTime } from "@/lib/format";

import { RealToggle } from "./RealToggle";
import { messageOf, useLoad } from "./useLoad";

type DocFact = { label: string; value: string; certainty: string; page: number | null };
type Doc = {
  id: string;
  checklist_key: string | null;
  checklist_label: string | null;
  type_label: string | null;
  status: string;
  reason: string | null;
  kind: string;
  pages: number | null;
  size_bytes: number;
  received_at: string;
  facts: DocFact[];
};
type Item = { key: string; label: string; documents: string[] };
type Overview = { checklist: Item[]; documents: Doc[] };
type Viewing = { doc: Doc; original: boolean; url: string };

const STATUS: Record<string, [string, string]> = {
  uploaded: ["hochgeladen", ""],
  processing: ["in Verarbeitung", ""],
  ready: ["bereit", "ok"],
  infected: ["Schadsoftware – gelöscht", "error"],
  rejected: ["abgelehnt", "error"],
  blocked_review: ["zur Prüfung", "warn"],
};

function nameOf(d: Doc): string {
  return d.type_label ?? d.checklist_label ?? "Weitere Unterlage";
}

function size(bytes: number): string {
  return bytes < 1024 * 1024 ? `${Math.max(1, Math.round(bytes / 1024))} KB` : `${(bytes / 1024 / 1024).toFixed(1)} MB`;
}

function path(caseId: string, d: Doc, original: boolean): string {
  return `/cases/${caseId}/documents/${d.id}/${original ? "original" : "redacted"}`;
}

export function DocumentsTab({ caseId, lawyer }: { caseId: string; lawyer: boolean }) {
  const [view, setView] = useState<View>("pseudonymised");
  const { data, error } = useLoad(
    async () => api<Overview>(`/cases/${caseId}/documents`, { params: { view } }),
    `${caseId}|${view}`,
  );
  const [viewing, setViewing] = useState<Viewing | null>(null);
  const [actionError, setActionError] = useState<string | null>(null);

  // the object URL lives as long as it is shown
  useEffect(() => () => {
    if (viewing) URL.revokeObjectURL(viewing.url);
  }, [viewing]);

  async function open(d: Doc, original: boolean) {
    setActionError(null);
    try {
      setViewing({ doc: d, original, url: await objectUrl(path(caseId, d, original)) });
    } catch (e) {
      setActionError(messageOf(e));
    }
  }

  async function save(d: Doc, original: boolean) {
    setActionError(null);
    try {
      await download(path(caseId, d, original), `${nameOf(d)}-${original ? `original.${d.kind}` : "geschwaerzt.pdf"}`);
    } catch (e) {
      setActionError(messageOf(e));
    }
  }

  const docs = data?.documents ?? [];
  const byId = new Map(docs.map((d) => [d.id, d]));
  const unfiled = docs.filter((d) => !data?.checklist.some((c) => c.key === d.checklist_key));
  const missing = data?.checklist.filter((c) => c.documents.length === 0).length ?? 0;

  return (
    <>
      <RealToggle lawyer={lawyer} view={view} onChange={setView} />
      {(error || actionError) && <p className="alert error">{error ?? actionError}</p>}

      <section className="card">
        <h2>Checkliste</h2>
        {data && (
          <p className="note">
            {docs.length} {docs.length === 1 ? "Unterlage" : "Unterlagen"} eingegangen
            {missing > 0 ? ` · ${missing} ${missing === 1 ? "Punkt fehlt" : "Punkte fehlen"} noch` : " · vollständig"}
          </p>
        )}
        <ul className="checklist">
          {data?.checklist.map((c) => (
            <li key={c.key}>
              <span className={`badge ${c.documents.length ? "ok" : "warn"}`}>
                {c.documents.length ? `✓ ${c.documents.length}` : "fehlt"}
              </span>
              <span>
                {c.label}
                {c.documents.length > 0 && (
                  <span className="note">
                    {" – "}
                    {c.documents
                      .flatMap((id) => {
                        const d = byId.get(id);
                        return d ? [nameOf(d)] : [];
                      })
                      .join(", ")}
                  </span>
                )}
              </span>
            </li>
          ))}
          {unfiled.length > 0 && (
            <li>
              <span className="badge">+ {unfiled.length}</span>
              <span>Keinem Punkt zugeordnet</span>
            </li>
          )}
        </ul>
      </section>

      <section className="card">
        <h2>Unterlagen</h2>
        <p className="note">
          Geschwärzte Kopien für alle Bearbeitenden; Originale nur für die sachbearbeitende Anwältin bzw. den
          sachbearbeitenden Anwalt (Zugriff wird protokolliert).
        </p>
        {data && docs.length === 0 && <p className="note">Noch keine Unterlagen eingegangen.</p>}
        <div className="doc-list">
          {docs.map((d) => {
            const [statusText, statusClass] = STATUS[d.status] ?? [d.status, ""];
            return (
              <article key={d.id} className={`doc${viewing?.doc.id === d.id ? " active" : ""}`}>
                <header>
                  <h3>{nameOf(d)}</h3>
                  <span className={`badge ${statusClass}`}>{statusText}</span>
                </header>
                <p className="note">
                  {d.checklist_label ?? "keinem Punkt zugeordnet"} · eingegangen {dateTime(d.received_at)}
                  {d.pages ? ` · ${d.pages} ${d.pages === 1 ? "Seite" : "Seiten"}` : ""} · {d.kind.toUpperCase()},{" "}
                  {size(d.size_bytes)}
                </p>
                {d.facts.length > 0 ? (
                  <dl className="doc-facts">
                    {d.facts.map((f, i) => (
                      <div key={i}>
                        <dt>{f.label}</dt>
                        <dd>
                          {f.value}
                          <span className="note">
                            {f.page ? ` · S. ${f.page}` : ""}
                            {f.certainty !== "sicher" ? ` · ${f.certainty}` : ""}
                          </span>
                        </dd>
                      </div>
                    ))}
                  </dl>
                ) : (
                  d.status === "ready" && <p className="note">Noch keine Angaben aus dieser Unterlage erfasst.</p>
                )}
                <div className="actions">
                  {d.status === "ready" && (
                    <>
                      <button type="button" onClick={() => open(d, false)}>
                        Ansehen
                      </button>
                      <button type="button" className="secondary" onClick={() => save(d, false)}>
                        Geschwärzt herunterladen
                      </button>
                    </>
                  )}
                  {lawyer && d.status !== "infected" && (
                    <button type="button" className="secondary" onClick={() => open(d, true)}>
                      Original ansehen
                    </button>
                  )}
                </div>
              </article>
            );
          })}
        </div>
      </section>

      {viewing && (
        <section className="card viewer">
          <header>
            <h2>
              {nameOf(viewing.doc)} – {viewing.original ? "Original" : "geschwärzte Kopie"}
            </h2>
            <div className="actions">
              {viewing.original && (
                <button type="button" className="secondary" onClick={() => save(viewing.doc, true)}>
                  Herunterladen
                </button>
              )}
              <button type="button" className="secondary" onClick={() => setViewing(null)}>
                Schließen
              </button>
            </div>
          </header>
          <iframe src={viewing.url} title={nameOf(viewing.doc)} />
        </section>
      )}
    </>
  );
}
