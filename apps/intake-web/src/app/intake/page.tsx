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
  type_label: string | null;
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
  const [uploading, setUploading] = useState(0);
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

  /** Uploads every file first (the server processes them in parallel), then lets the assistant
   * read them all and answer once. Without a checklist item the server files each document by
   * what it contains. */
  async function upload(files: File[], checklistKey: string | null) {
    setError(null);
    const fitting = files.filter((f) => f.size <= MAX_UPLOAD_BYTES);
    if (fitting.length < files.length) setError(t("documents.too_large"));
    if (fitting.length === 0) return;
    setBusy(true);
    setUploading(fitting.length);
    try {
      const uploaded: UploadedDocument[] = [];
      for (const file of fitting) {
        try {
          const doc = await uploadDocument<UploadedDocument>(file, checklistKey);
          uploaded.push(doc);
          setUploads((u) => [...u, doc]);
        } catch (e) {
          fail(e); // one unreadable file does not stop the others
        } finally {
          setUploading((n) => n - 1);
        }
      }
      const ids: string[] = [];
      for (const start of uploaded) {
        const doc = await waitUntilProcessed(start, setUploads); // the server works in parallel
        if (doc.status === "ready" && !doc.checked) ids.push(doc.id);
      }
      if (ids.length > 0) {
        // one answer for the whole drop; before the client has written anything, the assistant
        // says what it read and asks what happened
        setNote(t("documents.checking"));
        await runStream("/documents/check", { document_ids: ids });
        setUploads((u) => u.map((d) => (ids.includes(d.id) ? { ...d, checked: true } : d)));
      }
    } catch (e) {
      fail(e);
    } finally {
      setUploading(0);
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
        <ul className="requested">
          {requested.map((d) => {
            const received = uploadsFor(d.key).some((u) => u.status === "ready" || u.status === "blocked_review");
            return (
              <li key={d.key} className={received ? "received" : undefined}>
                <strong>{d.label}</strong>
                {received && <span className="badge"> ✓ {t("documents.received")}</span>}
                <span className="note"> – {d.reason}</span>
                <FilePicker label={t("documents.upload")} disabled={busy} onFiles={(f) => void upload(f, d.key)} />
              </li>
            );
          })}
        </ul>

        <DropZone disabled={busy} onFiles={(f) => void upload(f, null)} />

        {(uploads.length > 0 || uploading > 0) && (
          <>
            <h3>{t("documents.yours")}</h3>
            <ul className="uploads">
              {uploads.map((u) => (
                <li key={u.id}>
                  <strong>{documentName(u)}</strong>
                  <span className="note"> – {t(`documents.status.${u.status}`)}</span>
                </li>
              ))}
              {uploading > 0 && <li className="note">{t("documents.uploading")}</li>}
            </ul>
          </>
        )}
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

/** A generic name from the document's content ("Abmahnung"), never its file name. */
function documentName(doc: UploadedDocument): string {
  if (doc.type_label) return doc.type_label;
  if (doc.status === "uploaded" || doc.status === "processing") return t("documents.recognising");
  return doc.label ?? t("documents.unnamed");
}

const ACCEPT = "application/pdf,image/jpeg,image/png";

function FilePicker({ label, disabled, onFiles }: { label: string; disabled: boolean; onFiles: (f: File[]) => void }) {
  return (
    <label className={`button secondary file ${disabled ? "disabled" : ""}`}>
      {label}
      <input
        type="file"
        accept={ACCEPT}
        multiple
        disabled={disabled}
        hidden
        onChange={(e) => {
          const files = Array.from(e.target.files ?? []);
          e.target.value = "";
          if (files.length > 0) onFiles(files);
        }}
      />
    </label>
  );
}

function DropZone({ disabled, onFiles }: { disabled: boolean; onFiles: (f: File[]) => void }) {
  const [over, setOver] = useState(false);

  // A file dropped just beside the zone must not make the browser open it instead.
  useEffect(() => {
    const keep = (e: DragEvent) => e.preventDefault();
    window.addEventListener("dragover", keep);
    window.addEventListener("drop", keep);
    return () => {
      window.removeEventListener("dragover", keep);
      window.removeEventListener("drop", keep);
    };
  }, []);

  return (
    <div
      className={`dropzone ${over ? "over" : ""} ${disabled ? "disabled" : ""}`}
      onDragEnter={(e) => {
        e.preventDefault();
        if (!disabled) setOver(true);
      }}
      onDragOver={(e) => {
        e.preventDefault();
        e.dataTransfer.dropEffect = disabled ? "none" : "copy";
      }}
      onDragLeave={(e) => {
        if (!e.currentTarget.contains(e.relatedTarget as Node | null)) setOver(false);
      }}
      onDrop={(e) => {
        e.preventDefault();
        setOver(false);
        const files = Array.from(e.dataTransfer.files);
        if (!disabled && files.length > 0) onFiles(files);
      }}
    >
      <p>
        <strong>{t("documents.drop")}</strong> {t("documents.or")}{" "}
        <FilePicker label={t("documents.choose")} disabled={disabled} onFiles={onFiles} />
      </p>
      <p className="note">{t("documents.drop_hint")}</p>
      <p className="note">{t("documents.hint")}</p>
    </div>
  );
}
