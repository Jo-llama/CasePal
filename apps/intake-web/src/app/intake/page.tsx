"use client";

import Link from "next/link";
import { useCallback, useEffect, useRef, useState } from "react";

import { errorMessage, t } from "@/i18n";
import { ApiError, intakeApi, streamIntake } from "@/lib/api";

type ChatMessage = { sender: "client" | "agent"; text: string; blocked: boolean };
type DocumentItem = { key: string; label: string; reason: string };
type History = { messages: ChatMessage[]; documents: DocumentItem[]; summary_ready: boolean };
type SessionInfo = { title: string | null };

const DRAFT_MS = 1500;

export default function IntakeChatPage() {
  const [session, setSession] = useState<SessionInfo | null>(null);
  const [messages, setMessages] = useState<ChatMessage[]>([]);
  const [documents, setDocuments] = useState<DocumentItem[]>([]);
  const [summaryReady, setSummaryReady] = useState(false);
  const [composer, setComposer] = useState("");
  const [busy, setBusy] = useState(false);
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
        const draft = await intakeApi<{ data: { composer?: string } }>("/draft");
        if (cancelled) return;
        setSession(info);
        setMessages(history.messages);
        setDocuments(history.documents);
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

  async function send(text: string) {
    const trimmed = text.trim();
    if (!trimmed || busy) return;
    setBusy(true);
    setError(null);
    setComposer("");
    saveDraft("");
    setMessages((m) => [...m, { sender: "client", text: trimmed, blocked: false }]);
    let agentIndex = -1;
    try {
      await streamIntake("/messages", { text: trimmed }, (event) => {
        if (event.type === "delta") {
          setMessages((m) => {
            const next = [...m];
            if (agentIndex === -1) {
              agentIndex = next.length;
              next.push({ sender: "agent", text: "", blocked: false });
            }
            next[agentIndex] = { ...next[agentIndex], text: next[agentIndex].text + event.text };
            return next;
          });
        } else if (event.type === "blocked") {
          setMessages((m) => {
            const next = [...m];
            next[next.length - 1] = { ...next[next.length - 1], blocked: true };
            return [...next, { sender: "agent", text: t(event.message_key), blocked: false }];
          });
        } else if (event.type === "document") {
          setDocuments((d) =>
            d.some((x) => x.key === event.key) ? d : [...d, { key: event.key, label: event.label, reason: event.reason }],
          );
        } else if (event.type === "done") {
          setSummaryReady(event.summary_ready);
        } else if (event.type === "error") {
          setError(t(event.message_key));
        }
      });
    } catch (e) {
      fail(e);
    } finally {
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
        {busy && <li className="note">{t("intake.thinking")}</li>}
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

      {documents.length > 0 && (
        <section className="documents">
          <h2>{t("intake.documents_heading")}</h2>
          <ul>
            {documents.map((d) => (
              <li key={d.key}>
                <strong>{d.label}</strong> – {d.reason}
              </li>
            ))}
          </ul>
          <p className="note">{t("intake.documents_upload_soon")}</p>
        </section>
      )}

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
