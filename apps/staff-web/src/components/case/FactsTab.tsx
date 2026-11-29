"use client";

import { useState } from "react";

import { api, type View } from "@/lib/api";
import { dateTime } from "@/lib/format";

import { RealToggle } from "./RealToggle";
import { useLoad } from "./useLoad";

type Fact = { id: string; key: string; label: string; value: string; certainty: string; status: string; source: string; page: number | null };
type Msg = { seq: number; sender: string; status: string; text: string | null; created_at: string };

const SOURCE: Record<string, string> = {
  message: "Gespräch",
  document: "Unterlage",
  client_correction: "Korrektur",
};

export function FactsTab({ caseId, lawyer }: { caseId: string; lawyer: boolean }) {
  const [view, setView] = useState<View>("pseudonymised");
  const { data, error } = useLoad(
    async () => ({
      facts: (await api<{ facts: Fact[] }>(`/cases/${caseId}/facts`, { params: { view } })).facts,
      messages: (await api<{ messages: Msg[] }>(`/cases/${caseId}/messages`, { params: { view } })).messages,
    }),
    `${caseId}|${view}`,
  );

  return (
    <>
      <RealToggle lawyer={lawyer} view={view} onChange={setView} />
      {error && <p className="alert error">{error}</p>}
      <section className="card">
        <h2>Erfasste Angaben</h2>
        <table>
          <thead>
            <tr>
              <th>Punkt</th>
              <th>Angabe</th>
              <th>Sicherheit</th>
              <th>Quelle</th>
            </tr>
          </thead>
          <tbody>
            {data?.facts.map((f) => (
              <tr key={f.id}>
                <td>{f.label}</td>
                <td>{f.value}</td>
                <td>
                  <span className={`badge ${f.certainty === "sicher" ? "ok" : "warn"}`}>{f.certainty}</span>
                  {f.status === "confirmed" && <span className="note"> · bestätigt</span>}
                </td>
                <td className="note">
                  {SOURCE[f.source] ?? f.source}
                  {f.page ? `, S. ${f.page}` : ""}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </section>
      <section className="card">
        <h2>Gesprächsverlauf</h2>
        <ol className="chat">
          {data?.messages.map((m) => (
            <li key={m.seq}>
              <strong>{m.sender === "client" ? "Mandantschaft" : "Assistent"}</strong>{" "}
              <span className="note">{dateTime(m.created_at)}</span>
              <div>{m.text ?? <em className="note">zur Prüfung zurückgehalten</em>}</div>
            </li>
          ))}
        </ol>
      </section>
    </>
  );
}
