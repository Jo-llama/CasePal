"use client";

import { useState } from "react";

import { api, download, type View } from "@/lib/api";
import { EXPORT_STATUS, REPORT_STATUS, dateTime, label } from "@/lib/format";

import { type Citation, CitedText, type Source, SourceExcerpt } from "./CitedText";
import { RealToggle } from "./RealToggle";
import { messageOf, useLoad } from "./useLoad";

type ReportRow = { id: string; status: string; trigger: string; created_at: string; finished_at: string | null };
type Assessment = {
  issue: string;
  title: string;
  status: string;
  obersatz: string;
  voraussetzungen: string;
  subsumtion: string;
  ergebnis: string;
  konfidenz: string;
  konfidenz_modell?: string;
  konfidenz_gruende?: string[];
  offene_fragen: string;
  citations: Citation[];
  unverified: number;
  entscheidungen_ungeprueft?: { display: string; raw: string }[];
  sources?: Source[];
};
type Report = {
  summary: { fristen: { title: string; end_text: string; urgent: boolean; expired: boolean }[] };
  wuerdigung: Assessment[];
  luecken: { kind: string; text: string }[];
  risiken: { text: string; basis: string }[];
  nicht_abgedeckt: string[];
  quellen: {
    citation: string;
    title: string;
    url: string;
    version_date: string | null;
    attribution: string | null;
    fassung?: string | null; // set when the version may differ on the Stichtag
    valid_to?: string | null; // set when a superseded version (in force on the Stichtag) was used
  }[];
  stichtag?: { label: string; date: string | null } | null; // absent in older reports
};
type ExportRow = { id: string; report_id: string; status: string; created_at: string; expires_at: string };

export function ReportsTab({ caseId, lawyer }: { caseId: string; lawyer: boolean }) {
  const [view, setView] = useState<View>("pseudonymised");
  const [selected, setSelected] = useState<string | null>(null);
  const [actionError, setActionError] = useState<string | null>(null);
  const list = useLoad(async () => {
    const reports = (await api<{ reports: ReportRow[] }>(`/cases/${caseId}/reports`)).reports;
    const exports = lawyer ? (await api<{ exports: ExportRow[] }>(`/cases/${caseId}/exports`)).exports : [];
    return { reports, exports };
  }, `${caseId}|${lawyer}`);
  const current = selected ?? list.data?.reports.find((r) => r.status === "ready")?.id ?? null;
  const report = useLoad(
    async () =>
      current ? (await api<{ report: Report }>(`/cases/${caseId}/reports/${current}`, { params: { view } })).report : null,
    `${caseId}|${current}|${view}`,
  );

  async function act(fn: () => Promise<unknown>) {
    setActionError(null);
    try {
      await fn();
      list.reload();
    } catch (e) {
      setActionError(messageOf(e));
    }
  }

  const r = report.data;
  return (
    <>
      {(list.error || report.error || actionError) && (
        <p className="alert error">{list.error ?? report.error ?? actionError}</p>
      )}
      <section className="card">
        <h2>Berichte</h2>
        <table>
          <thead>
            <tr>
              <th>Erstellt</th>
              <th>Anlass</th>
              <th>Status</th>
              <th />
            </tr>
          </thead>
          <tbody>
            {list.data?.reports.map((row) => (
              <tr key={row.id}>
                <td>{dateTime(row.created_at)}</td>
                <td>{row.trigger === "confirmation" ? "Bestätigung der Mandantschaft" : "manuell"}</td>
                <td>{label(REPORT_STATUS, row.status)}</td>
                <td>
                  {row.status === "ready" && (
                    <button type="button" className="secondary" onClick={() => setSelected(row.id)}>
                      {row.id === current ? "angezeigt" : "Anzeigen"}
                    </button>
                  )}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
        {lawyer && (
          <p>
            <button type="button" onClick={() => act(() => api(`/cases/${caseId}/reports`, { method: "POST" }))}>
              Analyse (neu) starten
            </button>
          </p>
        )}
      </section>

      {r && current && (
        <section className="card">
          <div className="row">
            <h2>Bericht</h2>
            <div className="shrink">
              <RealToggle lawyer={lawyer} view={view} onChange={setView} />
            </div>
            <div className="shrink">
              <button type="button" className="secondary" onClick={() => act(() => download(`/cases/${caseId}/reports/${current}/export.pdf`, `bericht-${view}.pdf`, { view }))}>
                PDF
              </button>{" "}
              <button type="button" className="secondary" onClick={() => act(() => download(`/cases/${caseId}/reports/${current}/export.docx`, `bericht-${view}.docx`, { view }))}>
                DOCX
              </button>
            </div>
          </div>
          {r.summary.fristen.map((f) => (
            <p key={f.title} className={f.urgent || f.expired ? "alert" : ""}>
              <strong>{f.title}</strong>: {f.end_text} (zu bestätigen)
            </p>
          ))}
          {r.wuerdigung.map((a) => (
            <details key={a.issue}>
              <summary>
                <strong>{a.title}</strong> – Konfidenz {a.konfidenz}
                {a.konfidenz_modell && a.konfidenz_modell !== a.konfidenz && (
                  <span className="note">
                    {" "}
                    (Modell: {a.konfidenz_modell} – {(a.konfidenz_gruende ?? []).join("; ")})
                  </span>
                )}
                {a.unverified > 0 && <span className="badge error"> {a.unverified} nicht verifiziert</span>}
              </summary>
              <div className="prose">
                {(
                  [
                    ["Obersatz", a.obersatz],
                    ["Voraussetzungen", a.voraussetzungen],
                    ["Subsumtion", a.subsumtion],
                    ["Ergebnis", a.ergebnis],
                    ["Offene Fragen", a.offene_fragen],
                  ] as const
                )
                  .filter(([, text]) => text)
                  .map(([title, text]) => (
                    <div key={title} className="para">
                      <strong>{title}:</strong> <CitedText text={text} citations={a.citations} sources={a.sources ?? []} />
                    </div>
                  ))}
                <ul className="note">
                  {a.citations.map((c) => (
                    <li key={`${c.kind}-${c.display}`} className={`citation ${c.status}`}>
                      {c.status === "verified" && c.excerpt ? (
                        <details>
                          <summary>
                            ✓ {c.display}
                            {c.version_date ? ` (Stand ${c.version_date})` : ""}
                          </summary>
                          <SourceExcerpt excerpt={c.excerpt} quote={c.highlight} url={c.url} />
                        </details>
                      ) : (
                        <>
                          {c.status === "verified" ? "✓" : "✗"} {c.display}
                          {c.version_date ? ` (Stand ${c.version_date})` : ""}
                        </>
                      )}
                    </li>
                  ))}
                </ul>
                {a.entscheidungen_ungeprueft && a.entscheidungen_ungeprueft.length > 0 && (
                  <div className="note">
                    <p>
                      Vom Modell zusätzlich genannt, nicht im Index und daher aus dem Text entfernt (ungeprüft – vor
                      Verwendung selbst nachprüfen):
                    </p>
                    <ul>
                      {a.entscheidungen_ungeprueft.map((e) => (
                        <li key={e.display} className="citation unchecked">
                          ? {e.raw}
                        </li>
                      ))}
                    </ul>
                  </div>
                )}
              </div>
            </details>
          ))}
          <h3>Risiken</h3>
          <ul>
            {r.risiken.map((x) => (
              <li key={x.text}>
                {x.text} <span className="note">({x.basis})</span>
              </li>
            ))}
          </ul>
          <h3>Lücken</h3>
          <ul>
            {r.luecken.map((g) => (
              <li key={g.text}>{g.text}</li>
            ))}
            {r.nicht_abgedeckt.map((n) => (
              <li key={n} className="note">
                {n}
              </li>
            ))}
          </ul>
          <h3>Quellen</h3>
          {r.stichtag ? (
            <p className="note">
              Gesetze in der aktuellen Fassung. Stichtag ({r.stichtag.label}): {r.stichtag.date ?? "nicht erfasst"}.
            </p>
          ) : null}
          <ul className="note">
            {r.quellen.map((q) => (
              <li key={q.citation}>
                <a href={q.url} target="_blank" rel="noreferrer noopener">
                  {q.citation}
                </a>{" "}
                – {q.title}
                {q.version_date ? ` (Stand ${q.version_date})` : ""}
                {q.valid_to ? ` – Fassung bis ${q.valid_to}` : ""}
                {q.fassung ? <strong> – Fassung zum Stichtag prüfen</strong> : null}
                {q.attribution ? ` · ${q.attribution}` : ""}
              </li>
            ))}
          </ul>
        </section>
      )}

      {lawyer && (
        <section className="card">
          <h2>Übergabe an das DMS</h2>
          <p className="note">
            CasePal ist nicht das führende System. Die Freigabe erzeugt ein verschlüsseltes Paket
            (Bericht mit Klarnamen als JSON, PDF, DOCX), das die DMS-Schnittstelle abholt. Nach
            Bestätigung durch das DMS oder Ablauf der Frist wird es gelöscht.
          </p>
          {current && (
            <button type="button" onClick={() => act(() => api(`/cases/${caseId}/exports`, { method: "POST", body: { report_id: current } }))}>
              Angezeigten Bericht freigeben
            </button>
          )}
          <table>
            <thead>
              <tr>
                <th>Freigegeben</th>
                <th>Status</th>
                <th>Läuft ab</th>
                <th />
              </tr>
            </thead>
            <tbody>
              {list.data?.exports.map((e) => (
                <tr key={e.id}>
                  <td>{dateTime(e.created_at)}</td>
                  <td>{label(EXPORT_STATUS, e.status)}</td>
                  <td>{dateTime(e.expires_at)}</td>
                  <td>
                    {(e.status === "ready" || e.status === "fetched") && (
                      <button type="button" className="secondary" onClick={() => act(() => download(`/cases/${caseId}/exports/${e.id}/download`, `export-${e.id.slice(0, 8)}.zip`))}>
                        ZIP
                      </button>
                    )}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </section>
      )}
    </>
  );
}
