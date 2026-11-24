"use client";

import { useCallback, useEffect, useRef, useState } from "react";

import { errorMessage, t } from "@/i18n";
import { ApiError, intakeApi } from "@/lib/api";

type SessionInfo = { title: string | null; idle_expires_at: string };
type SaveState = "idle" | "saving" | "saved" | "failed";

const AUTOSAVE_MS = 1500;

export default function IntakePage() {
  const [session, setSession] = useState<SessionInfo | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [description, setDescription] = useState("");
  const [saveState, setSaveState] = useState<SaveState>("idle");
  const timer = useRef<ReturnType<typeof setTimeout> | null>(null);

  const fail = useCallback((e: unknown) => {
    setError(errorMessage(e instanceof ApiError ? e.detail : "generic"));
    if (e instanceof ApiError && e.status === 401) setSession(null);
  }, []);

  useEffect(() => {
    let cancelled = false;
    (async () => {
      try {
        const info = await intakeApi<SessionInfo>("/session");
        const draft = await intakeApi<{ data: { beschreibung?: string } }>("/draft");
        if (cancelled) return;
        setSession(info);
        setDescription(draft.data.beschreibung ?? "");
      } catch (e) {
        if (!cancelled) fail(e);
      }
    })();
    return () => {
      cancelled = true;
    };
  }, [fail]);

  function onChange(value: string) {
    setDescription(value);
    setSaveState("saving");
    if (timer.current) clearTimeout(timer.current);
    timer.current = setTimeout(async () => {
      try {
        await intakeApi("/draft", { method: "PUT", body: { data: { beschreibung: value } } });
        setSaveState("saved");
      } catch (e) {
        setSaveState("failed");
        fail(e);
      }
    }, AUTOSAVE_MS);
  }

  async function logout() {
    try {
      await intakeApi("/logout", { method: "POST" });
    } finally {
      // Full reload: nothing of this page (state, preserved routes) survives in memory.
      window.location.replace("/");
    }
  }

  if (!session) {
    return error ? <p role="alert">{error}</p> : null;
  }

  return (
    <section>
      <h1>{t("intake.heading")}</h1>
      {session.title && <p className="subtitle">{session.title}</p>}
      <p className="note">{t("intake.session_note")}</p>
      {error && (
        <p role="alert" className="error">
          {error}
        </p>
      )}
      <label htmlFor="beschreibung">{t("intake.description_label")}</label>
      <textarea
        id="beschreibung"
        rows={10}
        value={description}
        onChange={(e) => onChange(e.target.value)}
      />
      <p className="status" aria-live="polite">
        {saveState === "saving" && t("intake.saving")}
        {saveState === "saved" && t("intake.saved")}
        {saveState === "failed" && t("intake.save_failed")}
      </p>
      <p className="note">{t("intake.next_steps")}</p>
      <button type="button" className="secondary" onClick={logout}>
        {t("intake.logout")}
      </button>
    </section>
  );
}
