"use client";

import { useEffect, useState } from "react";

import { AUTH_MODE, completeRedirect, signIn } from "@/lib/auth";

export default function LoginPage() {
  const [token, setToken] = useState("");
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    completeRedirect()
      .then((ok) => {
        if (ok) window.location.replace("/cases");
      })
      .catch(() => setError("Anmeldung fehlgeschlagen."));
  }, []);

  if (AUTH_MODE === "entra") {
    return (
      <section className="card">
        <h1>Anmeldung</h1>
        <p>Anmeldung mit dem Kanzleikonto (Microsoft Entra ID, mit MFA).</p>
        {error && <p className="alert error">{error}</p>}
        <button type="button" onClick={() => void signIn()}>
          Mit Microsoft anmelden
        </button>
      </section>
    );
  }

  return (
    <section className="card">
      <h1>Anmeldung (lokale Entwicklung)</h1>
      <p className="note">
        Nur lokal: ein Entwickler-Token einfügen, z. B. <span className="mono">uv run python -m casepal_api.devtoken --oid lawyer-1 --role HandlingLawyer</span>.
        In Azure meldet sich das Personal mit Microsoft Entra ID an.
      </p>
      {error && <p className="alert error">{error}</p>}
      <form
        onSubmit={async (e) => {
          e.preventDefault();
          try {
            await signIn(token);
            window.location.replace("/cases");
          } catch {
            setError("Das Token ist ungültig oder abgelaufen.");
          }
        }}
      >
        <label htmlFor="token">Entwickler-Token</label>
        <textarea id="token" rows={4} value={token} onChange={(e) => setToken(e.target.value)} />
        <p>
          <button type="submit" disabled={!token.trim()}>
            Anmelden
          </button>
        </p>
      </form>
    </section>
  );
}
