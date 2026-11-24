"use client";

import { type AuditEvent, AuditTable } from "@/components/AuditTable";
import { api } from "@/lib/api";

import { useLoad } from "./useLoad";

export function AuditTab({ caseId }: { caseId: string }) {
  const { data, error } = useLoad(async () => (await api<{ events: AuditEvent[] }>(`/cases/${caseId}/audit`)).events, caseId);
  return (
    <section className="card">
      <h2>Protokoll dieser Akte</h2>
      <p className="note">
        Append-only und hash-verkettet (Anwendung und Vault). Enthält nur IDs und Platzhalter.
      </p>
      {error && <p className="alert error">{error}</p>}
      {data && <AuditTable events={[...data].reverse()} />}
    </section>
  );
}
