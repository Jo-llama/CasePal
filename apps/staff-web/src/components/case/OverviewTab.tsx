"use client";

import { useState } from "react";

import { api } from "@/lib/api";
import { AUDIT_ACTION, BUNDESLAENDER, date, dateTime, label } from "@/lib/format";

import type { Alert, CaseDetail, Deadline } from "./types";
import { messageOf, useLoad } from "./useLoad";

export function OverviewTab({ detail, lawyer, onChange }: { detail: CaseDetail; lawyer: boolean; onChange: () => void }) {
  const id = detail.id;
  const { data, error, setError, reload } = useLoad(
    async () => ({
      deadlines: (await api<{ deadlines: Deadline[] }>(`/cases/${id}/deadlines`)).deadlines,
      alerts: (await api<{ alerts: Alert[] }>(`/cases/${id}/alerts`)).alerts,
    }),
    id,
  );
  const [purgeDays, setPurgeDays] = useState("");

  async function act(fn: () => Promise<unknown>) {
    try {
      await fn();
      reload();
      onChange();
    } catch (e) {
      setError(messageOf(e));
    }
  }

  const open = data?.alerts.filter((a) => !a.acknowledged_at) ?? [];
  return (
    <>
      {error && <p className="alert error">{error}</p>}
      {open.map((a) => (
        <div key={a.id} className="alert">
          {a.kind === "deadline_expired" ? "Klagefrist möglicherweise abgelaufen" : "Klagefrist läuft bald ab"}:{" "}
          {date(a.due_date)} (zu bestätigen)
          {lawyer && (
            <>
              {" "}
              <button type="button" className="secondary" onClick={() => act(() => api(`/cases/${id}/alerts/${a.id}/ack`, { method: "POST" }))}>
                Zur Kenntnis genommen
              </button>
            </>
          )}
        </div>
      ))}

      <section className="card">
        <h2>Fristen</h2>
        {data?.deadlines.length === 0 && <p className="note">Kein Zugangsdatum erfasst.</p>}
        {data?.deadlines.map((d) => (
          <div key={d.title}>
            <p>
              <strong>{d.title}</strong>: {d.end_text}{" "}
              {d.urgent && <span className="badge warn">dringend</span>}
              {d.expired && <span className="badge error">abgelaufen?</span>}
            </p>
            <p className="note">
              {d.basis}. {d.note}
            </p>
            <ul className="note">
              {d.steps.map((s) => (
                <li key={s}>{s}</li>
              ))}
              {d.warnings.map((w) => (
                <li key={w}>
                  <strong>Achtung:</strong> {w}
                </li>
              ))}
            </ul>
          </div>
        ))}
        {lawyer && (
          <div className="row">
            <div>
              <label htmlFor="bundesland">Bundesland des Arbeitsgerichts (Feiertage, § 193 BGB)</label>
              <select
                id="bundesland"
                value={detail.bundesland ?? ""}
                onChange={(e) =>
                  act(() => api(`/cases/${id}/bundesland`, { method: "PUT", body: { bundesland: e.target.value || null } }))
                }
              >
                <option value="">unbekannt (nur bundesweite Feiertage)</option>
                {BUNDESLAENDER.map(([code, name]) => (
                  <option key={code} value={code}>
                    {name}
                  </option>
                ))}
              </select>
            </div>
          </div>
        )}
      </section>

      <section className="card">
        <h2>Aufbewahrung</h2>
        <p>
          Angelegt {dateTime(detail.created_at)}.{" "}
          {detail.closed_at
            ? `Geschlossen ${dateTime(detail.closed_at)} – Löschung ab ${date(detail.purge_after)}.`
            : "Offen."}
        </p>
        <p className="note">
          CasePal ist nicht das führende System: Bericht vor dem Schließen an das DMS exportieren. Nach
          der Aufbewahrungsfrist werden alle Falldaten gelöscht (Schlüssel vernichtet); nur das
          Protokoll bleibt ({label(AUDIT_ACTION, "case.purged")}).
        </p>
        {lawyer && !detail.closed_at && (
          <div className="row">
            <div>
              <label htmlFor="purge">Löschung nach (Tagen, leer = Standard)</label>
              <input id="purge" inputMode="numeric" value={purgeDays} onChange={(e) => setPurgeDays(e.target.value)} />
            </div>
            <div className="shrink">
              <button
                type="button"
                className="danger"
                onClick={() =>
                  act(() =>
                    api(`/cases/${id}/close`, {
                      method: "POST",
                      body: { purge_in_days: purgeDays.trim() === "" ? null : Number(purgeDays) },
                    }),
                  )
                }
              >
                Akte schließen
              </button>
            </div>
          </div>
        )}
        {lawyer && detail.closed_at && (
          <button type="button" className="secondary" onClick={() => act(() => api(`/cases/${id}/reopen`, { method: "POST" }))}>
            Wieder öffnen
          </button>
        )}
      </section>
    </>
  );
}
