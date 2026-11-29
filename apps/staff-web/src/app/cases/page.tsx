"use client";

import Link from "next/link";
import { useRouter } from "next/navigation";
import { useState } from "react";

import { messageOf, useLoad } from "@/components/case/useLoad";
import { api } from "@/lib/api";
import { CASE_STATUS, ROLE_LABEL, label } from "@/lib/format";
import { isLawyer, useMe } from "@/lib/session";

type CaseRow = { id: string; reference: string; status: string; my_role: string };

export default function CasesPage() {
  const { me } = useMe();
  const router = useRouter();
  const list = useLoad(async () => (me ? (await api<{ cases: CaseRow[] }>("/cases")).cases : null), me?.oid ?? "");
  const cases = list.data;
  const [reference, setReference] = useState("");
  const [createError, setCreateError] = useState<string | null>(null);
  const error = createError ?? list.error;

  async function create() {
    setCreateError(null);
    try {
      const created = await api<{ id: string }>("/cases", { method: "POST", body: { reference } });
      router.push(`/cases/${created.id}`);
    } catch (e) {
      setCreateError(messageOf(e));
    }
  }

  return (
    <>
      <h1>Akten</h1>
      {error && <p className="alert error">{error}</p>}
      {isLawyer(me) && (
        <section className="card">
          <h2>Neue Akte</h2>
          <p className="note">
            Nur das Aktenzeichen der Kanzlei (keine Namen). Beteiligte und Kontaktdaten werden in der
            Akte erfasst und direkt im Vault gespeichert.
          </p>
          <div className="row">
            <div>
              <label htmlFor="reference">Aktenzeichen</label>
              <input
                id="reference"
                value={reference}
                pattern="[A-Za-z0-9/._-]{1,32}"
                placeholder="2026/0147"
                onChange={(e) => setReference(e.target.value)}
              />
            </div>
            <div className="shrink">
              <button type="button" disabled={!/^[A-Za-z0-9/._-]{1,32}$/.test(reference)} onClick={create}>
                Anlegen
              </button>
            </div>
          </div>
        </section>
      )}
      <section className="card">
        {cases === null ? (
          <p className="note">Wird geladen …</p>
        ) : cases.length === 0 ? (
          <p className="note">Keine Akten.</p>
        ) : (
          <table>
            <thead>
              <tr>
                <th>Aktenzeichen</th>
                <th>Status</th>
                <th>Meine Rolle</th>
              </tr>
            </thead>
            <tbody>
              {cases.map((c) => (
                <tr key={c.id}>
                  <td>
                    <Link href={`/cases/${c.id}`}>{c.reference}</Link>
                  </td>
                  <td>{label(CASE_STATUS, c.status)}</td>
                  <td>{label(ROLE_LABEL, c.my_role)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </section>
    </>
  );
}
