"use client";

import { useRouter } from "next/navigation";
import { type FormEvent, useEffect, useRef, useState } from "react";

import { errorMessage, t } from "@/i18n";
import { ApiError, intakeApi } from "@/lib/api";
import { isSixDigitCode, parseFragment } from "@/lib/token";

type Step = "loading" | "no_token" | "request" | "code";

export default function EntryPage() {
  const router = useRouter();
  const [token, setToken] = useState<string | null>(null);
  const [step, setStep] = useState<Step>("loading");
  const [challenge, setChallenge] = useState<{ id: string; channel: string } | null>(null);
  const [code, setCode] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  const fragmentRead = useRef(false);

  useEffect(() => {
    // Read the token from the fragment once, then remove it from the address bar and history.
    // The ref guard keeps a second effect run (React Strict Mode in dev) from reading the
    // already-cleared fragment and discarding the token.
    if (fragmentRead.current) return;
    fragmentRead.current = true;
    const parsed = parseFragment(window.location.hash);
    window.history.replaceState(null, "", "/i");
    setToken(parsed);
    setStep(parsed ? "request" : "no_token");
  }, []);

  async function requestCode() {
    if (!token) return;
    setBusy(true);
    setError(null);
    try {
      const res = await intakeApi<{ challenge_id: string; channel: string }>("/start", {
        method: "POST",
        body: { token },
      });
      setChallenge({ id: res.challenge_id, channel: res.channel });
      setCode("");
      setStep("code");
    } catch (e) {
      setError(errorMessage(e instanceof ApiError ? e.detail : "generic"));
    } finally {
      setBusy(false);
    }
  }

  async function verify(event: FormEvent) {
    event.preventDefault();
    if (!challenge || !isSixDigitCode(code)) {
      setError(errorMessage("code_invalid"));
      return;
    }
    setBusy(true);
    setError(null);
    try {
      await intakeApi("/verify", { method: "POST", body: { challenge_id: challenge.id, code } });
      setToken(null);
      router.replace("/intake");
    } catch (e) {
      setError(errorMessage(e instanceof ApiError ? e.detail : "generic"));
    } finally {
      setBusy(false);
    }
  }

  if (step === "loading") return null;
  if (step === "no_token") return <p role="alert">{t("entry.no_token")}</p>;

  return (
    <section>
      <h1>{t("entry.heading")}</h1>
      <p>{t("entry.intro")}</p>
      {error && (
        <p role="alert" className="error">
          {error}
        </p>
      )}
      {step === "request" && (
        <button type="button" onClick={requestCode} disabled={busy}>
          {t("entry.request_code")}
        </button>
      )}
      {step === "code" && challenge && (
        <form onSubmit={verify}>
          <p>{t(`entry.code_sent.${challenge.channel}`)}</p>
          <label htmlFor="code">{t("entry.code_label")}</label>
          <input
            id="code"
            name="code"
            inputMode="numeric"
            autoComplete="one-time-code"
            pattern="\d{6}"
            maxLength={6}
            value={code}
            onChange={(e) => setCode(e.target.value.replace(/\D/g, ""))}
            required
          />
          <div className="actions">
            <button type="submit" disabled={busy}>
              {t("entry.verify")}
            </button>
            <button type="button" className="secondary" onClick={requestCode} disabled={busy}>
              {t("entry.resend")}
            </button>
          </div>
        </form>
      )}
    </section>
  );
}
