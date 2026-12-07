"use client";

import Link from "next/link";
import { useCallback, useEffect, useState } from "react";

import { errorMessage, t } from "@/i18n";
import { ApiError, intakeApi } from "@/lib/api";

type FactView = {
  id: string;
  value: string;
  certainty: string;
  corrected: boolean;
  from_document: boolean;
};
type Item = { key: string; label: string; required: boolean; facts: FactView[] };
type Summary = {
  items: Item[];
  other: { id: string; value: string; certainty: string }[];
  questions_for_lawyer: { id: string; value: string }[];
  fact_ids: string[];
};

export default function SummaryPage() {
  const [summary, setSummary] = useState<Summary | null>(null);
  const [editing, setEditing] = useState<string | null>(null);
  const [draft, setDraft] = useState("");
  const [confirmed, setConfirmed] = useState(false);
  const [busy, setBusy] = useState(false);
  const [notice, setNotice] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [done, setDone] = useState(false);

  const load = useCallback(async () => {
    try {
      setSummary(await intakeApi<Summary>("/summary"));
    } catch (e) {
      setError(errorMessage(e instanceof ApiError ? e.detail : "generic"));
    }
  }, []);

  useEffect(() => {
    // eslint-disable-next-line react-hooks/set-state-in-effect -- initial load
    void load();
  }, [load]);

  async function correct(key: string, unknown: boolean) {
    setBusy(true);
    setNotice(null);
    try {
      const res = await intakeApi<{ status: string }>(`/summary/facts/${key}`, {
        method: "PUT",
        body: { value: unknown ? "-" : draft, unknown },
      });
      if (res.status === "under_review") setNotice(t("summary.under_review"));
      setEditing(null);
      setConfirmed(false);
      await load();
    } catch (e) {
      setError(errorMessage(e instanceof ApiError ? e.detail : "generic"));
    } finally {
      setBusy(false);
    }
  }

  async function submit() {
    if (!summary || !confirmed) return;
    setBusy(true);
    try {
      await intakeApi("/confirm", { method: "POST", body: { fact_ids: summary.fact_ids, confirmed: true } });
      setDone(true);
    } catch (e) {
      if (e instanceof ApiError && e.detail === "summary_changed") {
        setNotice(t("summary.changed"));
        setConfirmed(false);
        await load();
      } else {
        setError(errorMessage(e instanceof ApiError ? e.detail : "generic"));
      }
    } finally {
      setBusy(false);
    }
  }

  if (done) {
    return (
      <section>
        <h1>{t("done.heading")}</h1>
        <p>{t("done.text")}</p>
      </section>
    );
  }
  if (!summary) return error ? <p role="alert">{error}</p> : null;

  return (
    <section>
      <h1>{t("summary.heading")}</h1>
      <p className="note">{t("summary.intro")}</p>
      {notice && <p className="notice">{notice}</p>}
      {error && (
        <p role="alert" className="error">
          {error}
        </p>
      )}
      <dl className="summary">
        {summary.items.map((item) => (
          <div key={item.key} className="summary-item">
            <dt>{item.label}</dt>
            <dd>
              {item.facts.length === 0 && <span className="note">{t("summary.not_answered")}</span>}
              {item.facts.map((f) => (
                <p key={f.id}>
                  {f.value}
                  {f.certainty !== "sicher" && <span className="badge"> {t(`summary.certainty.${f.certainty}`)}</span>}
                  {f.corrected && <span className="badge"> {t("summary.corrected")}</span>}
                  {f.from_document && <span className="badge"> {t("summary.from_document")}</span>}
                </p>
              ))}
              {editing === item.key ? (
                <div>
                  <textarea
                    aria-label={item.label}
                    rows={3}
                    value={draft}
                    maxLength={2000}
                    onChange={(e) => setDraft(e.target.value)}
                  />
                  <div className="actions">
                    <button type="button" disabled={busy || !draft.trim()} onClick={() => void correct(item.key, false)}>
                      {t("summary.save")}
                    </button>
                    <button type="button" className="secondary" disabled={busy} onClick={() => void correct(item.key, true)}>
                      {t("summary.dont_know")}
                    </button>
                    <button type="button" className="secondary" onClick={() => setEditing(null)}>
                      {t("summary.cancel")}
                    </button>
                  </div>
                </div>
              ) : (
                <button
                  type="button"
                  className="link"
                  onClick={() => {
                    setEditing(item.key);
                    setDraft(item.facts[0]?.value ?? "");
                  }}
                >
                  {t("summary.edit")}
                </button>
              )}
            </dd>
          </div>
        ))}
      </dl>

      {summary.other.length > 0 && (
        <>
          <h2>{t("summary.other_heading")}</h2>
          <ul>
            {summary.other.map((o) => (
              <li key={o.id}>{o.value}</li>
            ))}
          </ul>
        </>
      )}

      {summary.questions_for_lawyer.length > 0 && (
        <>
          <h2>{t("summary.questions_heading")}</h2>
          <p className="note">{t("summary.questions_note")}</p>
          <ul>
            {summary.questions_for_lawyer.map((q) => (
              <li key={q.id}>{q.value}</li>
            ))}
          </ul>
        </>
      )}

      <label className="checkbox">
        <input type="checkbox" checked={confirmed} onChange={(e) => setConfirmed(e.target.checked)} />
        {t("summary.confirm_label")}
      </label>
      <div className="actions">
        <button type="button" disabled={!confirmed || busy} onClick={() => void submit()}>
          {t("summary.submit")}
        </button>
        <Link className="button secondary" href="/intake">
          {t("summary.back")}
        </Link>
      </div>
    </section>
  );
}
