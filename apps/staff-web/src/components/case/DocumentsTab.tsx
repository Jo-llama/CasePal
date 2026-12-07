"use client";

import { useState } from "react";

import { api, download } from "@/lib/api";

import { messageOf, useLoad } from "./useLoad";

type Doc = { id: string; checklist_key: string | null; type_label: string | null; status: string; reason: string | null; kind: string; pages: number | null; size_bytes: number };

const STATUS: Record<string, string> = {
  uploaded: "hochgeladen",
  processing: "in Verarbeitung",
  ready: "bereit",
  infected: "Schadsoftware – gelöscht",
  rejected: "abgelehnt",
  blocked_review: "zur Prüfung",
};

export function DocumentsTab({ caseId, lawyer }: { caseId: string; lawyer: boolean }) {
  const { data, error } = useLoad(async () => (await api<{ documents: Doc[] }>(`/cases/${caseId}/documents`)).documents, caseId);
  const [actionError, setActionError] = useState<string | null>(null);

  async function get(path: string, name: string) {
    setActionError(null);
    try {
      await download(path, name);
    } catch (e) {
      setActionError(messageOf(e));
    }
  }

  return (
    <section className="card">
      <h2>Unterlagen</h2>
      <p className="note">
        Geschwärzte Kopien für alle Bearbeitenden; Originale nur für die sachbearbeitende Anwältin
        bzw. den sachbearbeitenden Anwalt (Zugriff wird protokolliert).
      </p>
      {(error || actionError) && <p className="alert error">{error ?? actionError}</p>}
      <table>
        <thead>
          <tr>
            <th>Unterlage</th>
            <th>Status</th>
            <th>Seiten</th>
            <th />
          </tr>
        </thead>
        <tbody>
          {data?.map((d) => (
            <tr key={d.id}>
              <td>{d.type_label ?? d.checklist_key ?? "weitere Unterlage"}</td>
              <td>{STATUS[d.status] ?? d.status}</td>
              <td>{d.pages ?? "–"}</td>
              <td>
                {d.status === "ready" && (
                  <button type="button" className="secondary" onClick={() => get(`/cases/${caseId}/documents/${d.id}/redacted`, `${d.id}-geschwaerzt.pdf`)}>
                    Geschwärzt
                  </button>
                )}{" "}
                {lawyer && d.status !== "infected" && (
                  <button type="button" className="secondary" onClick={() => get(`/cases/${caseId}/documents/${d.id}/original`, `${d.id}-original.${d.kind}`)}>
                    Original
                  </button>
                )}
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </section>
  );
}
