"use client";

import { AUDIT_ACTION, dateTime, label } from "@/lib/format";

export type AuditEvent = {
  seq: number;
  at: string;
  source: string;
  action: string;
  outcome: string;
  actor_kind: string;
  actor_id: string;
  case_id: string | null;
  target_type: string | null;
  target_id: string | null;
  details: Record<string, unknown>;
};

const OUTCOME: Record<string, string> = { allowed: "erlaubt", denied: "abgelehnt", done: "erledigt", failed: "fehlgeschlagen" };

export function AuditTable({ events, showCase = false }: { events: AuditEvent[]; showCase?: boolean }) {
  return (
    <table>
      <thead>
        <tr>
          <th>Zeit</th>
          <th>Aktion</th>
          <th>Ergebnis</th>
          <th>Wer</th>
          {showCase && <th>Akte</th>}
          <th>Details</th>
        </tr>
      </thead>
      <tbody>
        {events.map((e) => (
          <tr key={`${e.source}-${e.seq}`}>
            <td className="note">{dateTime(e.at)}</td>
            <td>{label(AUDIT_ACTION, e.action)}</td>
            <td>
              <span className={`badge ${e.outcome === "denied" ? "error" : "ok"}`}>{OUTCOME[e.outcome] ?? e.outcome}</span>
            </td>
            <td className="mono">
              {e.actor_kind}: {e.actor_id}
            </td>
            {showCase && <td className="mono">{e.case_id?.slice(0, 8) ?? "–"}</td>}
            <td className="mono">
              {e.target_type ? `${e.target_type} ${e.target_id?.slice(0, 8)} ` : ""}
              {Object.keys(e.details).length ? JSON.stringify(e.details) : ""}
            </td>
          </tr>
        ))}
      </tbody>
    </table>
  );
}
