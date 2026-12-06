"use client";

import Link from "next/link";
import { useCallback, useEffect, useRef, useState } from "react";

import { errorMessage, t } from "@/i18n";
import { ApiError, MAX_UPLOAD_BYTES, intakeApi, streamIntake, uploadDocument } from "@/lib/api";
import type { IntakeEvent } from "@/lib/sse";

type ChatMessage = { sender: "client" | "agent"; text: string; blocked: boolean };
type RequestedDocument = { key: string; label: string; reason: string };
type UploadedDocument = {
  id: string;
  checklist_key: string | null;
  label: string | null;
  status: string;
  checked: boolean;
};
type History = { messages: ChatMessage[]; documents: RequestedDocument[]; summary_ready: boolean };
type SessionInfo = { title: string | null };

const DRAFT_MS = 1500;
const POLL_MS = 2000;
const TERMINAL = new Set(["ready", "infected", "rejected", "blocked_review"]);

export default function IntakeChatPage() {
  const [session, setSession] = useState<SessionInfo | null>(null);
  const [messages, setMessages] = useState<ChatMessage[]>([]);
  const [requested, setRequested] = useState<RequestedDocument[]>([]);
  const [uploads, setUploads] = useState<UploadedDocument[]>([]);
  const [summaryReady, setSummaryReady] = useState(false);
  const [composer, setComposer] = useState("");
  const [busy, setBusy] = useState(false);
  const [note, setNote] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const draftTimer = useRef<ReturnType<typeof setTimeout> | null>(null);
  const endRef = useRef<HTMLDivElement | null>(null);

  const fail = useCallback((e: unknown) => {
    setError(errorMessage(e instanceof ApiError ? e.detail : "generic"));
    if (e instanceof ApiError && e.status === 401) setSession(null);
  }, []);

  useEffect(() => {
    let cancelled = false;
    (async () => {
      try {
        const info = await intakeApi<SessionInfo>("/session");
        const history = await intakeApi<History>("/messages");
        const docs = await intakeApi<{ documents: UploadedDocument[] }>("/documents");
        const draft = await intakeApi<{ data: { composer?: string } }>("/draft");
        if (cancelled) return;
        setSession(info);
        setMessages(history.messages);
        setRequested(history.documents);
        setUploads(docs.documents);
        setSummaryReady(history.summary_ready);
        setComposer(draft.data.composer ?? "");
      } catch (e) {
        if (!cancelled) fail(e);
      }
    })();
    return () => {
      cancelled = true;
    };
  }, [fail]);

  useEffect(() => {
    endRef.current?.scrollIntoView({ behavior: "smooth", block: "end" });
  }, [messages]);

  function saveDraft(value: string) {
    if (draftTimer.current) clearTimeout(draftTimer.current);
    draftTimer.current = setTimeout(() => {
      intakeApi("/draft", { method: "PUT", body: { data: { composer: value } } }).catch(fail);
    }, DRAFT_MS);
  }

  /** Streams an agent answer into the chat (chat turn or document cross-check). */
  async function runStream(path: string, body: unknown) {
    // Updaters must stay pure: React Strict Mode calls them twice in dev, so the "agent message
    // started" flag lives outside them and each updater only derives from its argument.
    let started = false;
    await streamIntake(path, body, (event: IntakeEvent) => {
      if (event.type === "delta") {
        if (!started) {
          started = true;
          setMessages((m) => [...m, { sender: "agent", text: event.text, blocked: false }]);
        } else {
          setMessages((m) => {
            const last = m.length - 1;
            return [...m.slice(0, last), { ...m[last], text: m[last].text + event.text }];
          });
        }
      } else if (event.type === "blocked") {
        setMessages((m) => {
          const next = [...m];
          next[next.length - 1] = { ...next[next.length - 1], blocked: true };
          return [...next, { sender: "agent", text: t(event.message_key), blocked: false }];
        });
      } else if (event.type === "document") {
        setRequested((d) =>
          d.some((x) => x.key === event.key) ? d : [...d, { key: event.key, label: event.label, reason: event.reason }],
        );
      } else if (event.type === "done") {
        setSummaryReady(event.summary_ready);
      } else if (event.type === "error") {
        setError(t(event.message_key));
      }
    });
  }

  async function send(text: string) {
    const trimmed = text.trim();
    if (!trimmed || busy) return;
    setBusy(true);
    setError(null);
    setComposer("");
    saveDraft("");
    setMessages((m) => [...m, { sender: "client", text: trimmed, blocked: false }]);
    try {
      await runStream("/messages", { text: trimmed });
    } catch (e) {
      fail(e);
    } finally {
      setBusy(false);
    }
  }

  async function upload(file: File, checklistKey: string | null) {
    setError(null);
    if (file.size > MAX_UPLOAD_BYTES) {
      setError(t("documents.too_large"));
      return;
    }
    setBusy(true);
    try {
      const uploaded = await uploadDocument<UploadedDocument>(file, checklistKey);
      setUploads((u) => [...u, uploaded]);
      const doc = await waitUntilProcessed(uploaded, setUploads);
      if (doc.status === "ready" && !doc.checked) {
        setNote(t("documents.checking"));
        await runStream(`/documents/${doc.id}/check`, {});
        setUploads((u) => u.map((d) => (d.id === doc.id ? { ...d, checked: true } : d)));
      }
    } catch (e) {
      fail(e);
    } finally {
      setNote(null);
      setBusy(false);
    }
  }

  async function logout() {
    try {
      await intakeApi("/logout", { method: "POST" });
    } finally {
      window.location.replace("/"); // full reload: nothing of this page survives in memory
    }
  }

  if (!session) return error ? <p role="alert">{error}</p> : null;

  const uploadsFor = (key: string | null) => uploads.filter((u) => u.checklist_key === key);

  return (
    <section>
      <h1>{t("intake.heading")}</h1>
      {session.title && <p className="subtitle">{session.title}</p>}
      <p className="note">{t("intake.intro")}</p>

      <ol className="chat" aria-live="polite">
        {messages.map((m, i) => (
          <li key={i} className={`bubble ${m.sender}`}>
            <span className="who">{m.sender === "client" ? t("intake.you") : t("intake.assistant")}</span>
            <span className="text">{m.text}</span>
            {m.blocked && <span className="note"> {t("intake.blocked_marker")}</span>}
          </li>
        ))}
        {busy && <li className="note">{note ?? t("intake.thinking")}</li>}
      </ol>
      <div ref={endRef} />

      {error && (
        <p role="alert" className="error">
          {error}
        </p>
      )}
      {summaryReady && <p className="notice">{t("intake.summary_ready")}</p>}

      <form
        onSubmit={(e) => {
          e.preventDefault();
          void send(composer);
        }}
      >
        <label htmlFor="composer">{t("intake.composer_label")}</label>
        <textarea
          id="composer"
          rows={4}
          value={composer}
          maxLength={8000}
          onChange={(e) => {
            setComposer(e.target.value);
            saveDraft(e.target.value);
          }}
        />
        <div className="actions">
          <button type="submit" disabled={busy || !composer.trim()}>
            {t("intake.send")}
          </button>
          <button type="button" className="secondary" disabled={busy} onClick={() => void send(t("intake.dont_know_text"))}>
            {t("intake.dont_know")}
          </button>
        </div>
      </form>

      <section className="documents">
        <h2>{t("intake.documents_heading")}</h2>
        <p className="note">{t("documents.hint")}</p>
        <ul>
          {requested.map((d) => (
            <li key={d.key}>
              <strong>{d.label}</strong> – {d.reason}
              <UploadStatus uploads={uploadsFor(d.key)} />
              <FilePicker label={t("documents.upload")} disabled={busy} onFile={(f) => void upload(f, d.key)} />
            </li>
          ))}
          <li>
            <UploadStatus uploads={uploadsFor(null)} />
            <FilePicker label={t("documents.upload_other")} disabled={busy} onFile={(f) => void upload(f, null)} />
          </li>
        </ul>
      </section>

      <div className="actions">
        <Link className="button" href="/intake/summary">
          {t("intake.to_summary")}
        </Link>
        <button type="button" className="secondary" onClick={logout}>
          {t("intake.logout")}
        </button>
      </div>
    </section>
  );
}

async function waitUntilProcessed(
  start: UploadedDocument,
  onList: (docs: UploadedDocument[]) => void,
): Promise<UploadedDocument> {
  let current = start;
  while (!TERMINAL.has(current.status)) {
    await new Promise((r) => setTimeout(r, POLL_MS));
    const all = await intakeApi<{ documents: UploadedDocument[] }>("/documents");
    onList(all.documents);
    current = all.documents.find((d) => d.id === start.id) ?? current;
  }
  return current;
}

function UploadStatus({ uploads }: { uploads: UploadedDocument[] }) {
  if (uploads.length === 0) return null;
  return (
    <ul className="uploads">
      {uploads.map((u) => (
        <li key={u.id} className="note">
          {t(`documents.status.${u.status}`)}
        </li>
      ))}
    </ul>
  );
}

function FilePicker({ label, disabled, onFile }: { label: string; disabled: boolean; onFile: (f: File) => void }) {
  return (
    <label className={`button secondary file ${disabled ? "disabled" : ""}`}>
      {label}
      <input
        type="file"
        accept="application/pdf,image/jpeg,image/png"
        disabled={disabled}
        hidden
        onChange={(e) => {
          const file = e.target.files?.[0];
          e.target.value = "";
          if (file) onFile(file);
        }}
      />
    </label>
  );
}
