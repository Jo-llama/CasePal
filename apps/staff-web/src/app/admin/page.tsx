"use client";

import { useState } from "react";

import { type AuditEvent, AuditTable } from "@/components/AuditTable";
import { messageOf, useLoad } from "@/components/case/useLoad";
import { api } from "@/lib/api";
import { CASE_STATUS, label } from "@/lib/format";
import { isAdmin, useMe } from "@/lib/session";

type Overview = { cases_by_status: Record<string, number>; config: Record<string, unknown> };
type Chain = { ok: boolean; rows: number; first_broken_seq: number | null };

export default function AdminPage() {
  const { me, loading } = useMe();
  const admin = isAdmin(me);
  const overview = useLoad(async () => (admin ? api<Overview>("/admin/overview") : null), String(admin));
  const events = useLoad(async () => (admin ? (await api<{ events: AuditEvent[] }>("/admin/audit", { params: { limit: "300" } })).events : null), String(admin));
  const [chains, setChains] = useState<{ app: Chain; vault: Chain } | null>(null);
  const [error, setError] = useState<string | null>(null);

  if (loading) return <p className="note">Wird geladen …</p>;
  if (!admin) return <p className="alert">Nur für die Rolle Admin. Admins sehen Konfiguration und Protokoll, keine Akteninhalte.</p>;

  return (
    <>
      <h1>Administration</h1>
      {(error || overview.error || events.error) && <p className="alert error">{error ?? overview.error ?? events.error}</p>}
      <section className="card">
        <h2>Überblick</h2>
        <p>
          {Object.entries(overview.data?.cases_by_status ?? {}).map(([status, n]) => (
            <span key={status} className="badge">
              {label(CASE_STATUS, status)}: {n}
            </span>
          ))}
        </p>
        <table>
          <tbody>
            {Object.entries(overview.data?.config ?? {}).map(([key, value]) => (
              <tr key={key}>
                <th>{key}</th>
                <td className="mono">{JSON.stringify(value)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </section>
      <section className="card">
        <h2>Protokoll</h2>
        <p>
          <button
            type="button"
            onClick={async () => {
              setError(null);
              try {
                setChains(await api<{ app: Chain; vault: Chain }>("/admin/audit/verify"));
              } catch (e) {
                setError(messageOf(e));
              }
            }}
          >
            Prüfketten verifizieren
          </button>{" "}
          {chains &&
            (["app", "vault"] as const).map((k) => (
              <span key={k} className={`badge ${chains[k].ok ? "ok" : "error"}`}>
                {k}: {chains[k].ok ? `intakt (${chains[k].rows})` : `gebrochen ab #${chains[k].first_broken_seq}`}
              </span>
            ))}
        </p>
        {events.data && <AuditTable events={[...events.data].reverse()} showCase />}
      </section>
    </>
  );
}
