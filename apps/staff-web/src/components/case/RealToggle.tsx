"use client";

import type { View } from "@/lib/api";

/** Real names on demand, lawyer only. Every reveal is checked and logged by the vault. */
export function RealToggle({ lawyer, view, onChange }: { lawyer: boolean; view: View; onChange: (v: View) => void }) {
  if (!lawyer) return null;
  return (
    <>
      <label className="toggle">
        <input
          type="checkbox"
          checked={view === "real"}
          onChange={(e) => onChange(e.target.checked ? "real" : "pseudonymised")}
        />
        Klarnamen anzeigen
      </label>
      {view === "real" && (
        <p className="reveal-banner">Klarnamen sichtbar – jeder Zugriff wird im Protokoll festgehalten.</p>
      )}
    </>
  );
}
