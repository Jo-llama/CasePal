"use client";

import { useState } from "react";

import { api } from "@/lib/api";
import { dateTime } from "@/lib/format";

import type { CaseDetail } from "./types";
import { messageOf } from "./useLoad";

const ENTITY_TYPES: [string, string][] = [
  ["PERSON", "Person"],
  ["ORGANISATION", "Organisation"],
  ["EMAIL", "E-Mail"],
  ["PHONE", "Telefon"],
  ["ADDRESS", "Anschrift"],
  ["IBAN", "IBAN"],
  ["STEUER_ID", "Steuer-ID"],
  ["SV_NUMMER", "SV-Nummer"],
  ["PERSONALNUMMER", "Personalnummer"],
  ["KFZ_KENNZEICHEN", "Kfz-Kennzeichen"],
  ["DOMAIN", "Domain"],
  ["OTHER_ID", "sonstige Kennung"],
];
const ROLES: [string, string][] = [
  ["MANDANT", "Mandant/in"],
  ["ARBEITGEBER", "Arbeitgeber"],
  ["VORGESETZTER", "Vorgesetzte/r"],
  ["PERSONALABTEILUNG", "Personalabteilung"],
  ["BETRIEBSRAT", "Betriebsrat"],
  ["KOLLEGE", "Kollege/Kollegin"],
  ["ZEUGE", "Zeuge/Zeugin"],
  ["MARKE", "Marke"],
  ["", "–"],
];

export function PeopleTab({ detail, lawyer, onChange }: { detail: CaseDetail; lawyer: boolean; onChange: () => void }) {
  const id = detail.id;
  const [entityType, setEntityType] = useState("PERSON");
  const [role, setRole] = useState("MANDANT");
  const [value, setValue] = useState("");
  const [recipient, setRecipient] = useState("");
  const [destination, setDestination] = useState("");
  const [channel, setChannel] = useState("email");
  const [link, setLink] = useState<string | null>(null);
  const [assistant, setAssistant] = useState("");
  const [error, setError] = useState<string | null>(null);

  async function act(fn: () => Promise<unknown>) {
    setError(null);
    try {
      await fn();
      onChange();
    } catch (e) {
      setError(messageOf(e));
    }
  }

  const persons = detail.participants.filter((p) => p.entity_type === "PERSON");
  const contacts = detail.participants.filter((p) => p.entity_type === (channel === "sms" ? "PHONE" : "EMAIL"));

  return (
    <>
      {error && <p className="alert error">{error}</p>}
      <section className="card">
        <h2>Beteiligte und Kennungen</h2>
        <p className="note">
          Echte Werte gehen direkt in den Vault. Hier erscheinen nur Platzhalter; sie ersetzen die
          Werte überall, bevor ein Modell etwas sieht.
        </p>
        <table>
          <thead>
            <tr>
              <th>Platzhalter</th>
              <th>Art</th>
              <th>Rolle</th>
              <th>Herkunft</th>
            </tr>
          </thead>
          <tbody>
            {detail.participants.map((p) => (
              <tr key={p.token}>
                <td className="mono">{p.token}</td>
                <td>{p.entity_type}</td>
                <td>{p.role ?? "–"}</td>
                <td>{p.origin === "structured" ? "erfasst" : "erkannt"}</td>
              </tr>
            ))}
          </tbody>
        </table>
        {lawyer && (
          <div className="row">
            <div>
              <label htmlFor="etype">Art</label>
              <select id="etype" value={entityType} onChange={(e) => setEntityType(e.target.value)}>
                {ENTITY_TYPES.map(([k, v]) => (
                  <option key={k} value={k}>
                    {v}
                  </option>
                ))}
              </select>
            </div>
            <div>
              <label htmlFor="role">Rolle</label>
              <select id="role" value={role} onChange={(e) => setRole(e.target.value)}>
                {ROLES.map(([k, v]) => (
                  <option key={k} value={k}>
                    {v}
                  </option>
                ))}
              </select>
            </div>
            <div>
              <label htmlFor="value">Wert</label>
              <input id="value" value={value} autoComplete="off" onChange={(e) => setValue(e.target.value)} />
            </div>
            <div className="shrink">
              <button
                type="button"
                disabled={!value.trim()}
                onClick={() =>
                  act(async () => {
                    await api(`/cases/${id}/participants`, {
                      method: "POST",
                      body: { entity_type: entityType, role: role || null, value },
                    });
                    setValue("");
                  })
                }
              >
                Erfassen
              </button>
            </div>
          </div>
        )}
      </section>

      <section className="card">
        <h2>Links für die Mandantschaft</h2>
        <table>
          <thead>
            <tr>
              <th>Empfänger</th>
              <th>Code per</th>
              <th>Gültig bis</th>
              <th>Status</th>
              <th />
            </tr>
          </thead>
          <tbody>
            {detail.invitations.map((i) => (
              <tr key={i.id}>
                <td className="mono">{i.recipient}</td>
                <td>{i.channel === "sms" ? "SMS" : "E-Mail"}</td>
                <td>{dateTime(i.expires_at)}</td>
                <td>{i.submitted ? "eingereicht" : i.revoked ? "widerrufen" : "aktiv"}</td>
                <td>
                  {lawyer && !i.revoked && !i.submitted && (
                    <button type="button" className="secondary" onClick={() => act(() => api(`/cases/${id}/invitations/${i.id}/revoke`, { method: "POST" }))}>
                      Widerrufen
                    </button>
                  )}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
        {link && (
          <div className="alert">
            Link (wird nur jetzt angezeigt – bitte selbst an die Mandantschaft senden; der Code kommt
            über den zweiten Kanal):
            <p className="mono">{link}</p>
          </div>
        )}
        {lawyer && (
          <div className="row">
            <div>
              <label htmlFor="recipient">Empfänger</label>
              <select id="recipient" value={recipient} onChange={(e) => setRecipient(e.target.value)}>
                <option value="">–</option>
                {persons.map((p) => (
                  <option key={p.token} value={p.token}>
                    {p.token} {p.role ? `(${p.role})` : ""}
                  </option>
                ))}
              </select>
            </div>
            <div>
              <label htmlFor="channel">Code per</label>
              <select id="channel" value={channel} onChange={(e) => setChannel(e.target.value)}>
                <option value="email">E-Mail</option>
                <option value="sms">SMS</option>
              </select>
            </div>
            <div>
              <label htmlFor="destination">An</label>
              <select id="destination" value={destination} onChange={(e) => setDestination(e.target.value)}>
                <option value="">–</option>
                {contacts.map((p) => (
                  <option key={p.token} value={p.token}>
                    {p.token}
                  </option>
                ))}
              </select>
            </div>
            <div className="shrink">
              <button
                type="button"
                disabled={!recipient || !destination}
                onClick={() =>
                  act(async () => {
                    const created = await api<{ link: string }>(`/cases/${id}/invitations`, {
                      method: "POST",
                      body: { recipient, channel, destination },
                    });
                    setLink(created.link);
                  })
                }
              >
                Link erstellen
              </button>
            </div>
          </div>
        )}
      </section>

      {lawyer && (
        <section className="card">
          <h2>Assistenz zuweisen</h2>
          <p className="note">Assistenz sieht nur pseudonymisierte Daten dieser Akte.</p>
          <div className="row">
            <div>
              <label htmlFor="assistant">Objekt-ID (Entra) der Assistenz</label>
              <input id="assistant" value={assistant} onChange={(e) => setAssistant(e.target.value)} />
            </div>
            <div className="shrink">
              <button
                type="button"
                disabled={!/^[A-Za-z0-9-]{1,64}$/.test(assistant)}
                onClick={() => act(() => api(`/cases/${id}/assignments`, { method: "POST", body: { oid: assistant, role: "assistant" } }))}
              >
                Zuweisen
              </button>
            </div>
          </div>
        </section>
      )}
    </>
  );
}
