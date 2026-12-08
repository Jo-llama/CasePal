/** German labels and formatting for the staff panel. */

export const CASE_STATUS: Record<string, string> = {
  draft: "Entwurf",
  invited: "Eingeladen",
  intake: "Aufnahme läuft",
  submitted: "Eingereicht",
  analysing: "Analyse läuft",
  report_ready: "Bericht fertig",
  closed: "Geschlossen",
};

export const REPORT_STATUS: Record<string, string> = {
  queued: "wartet",
  running: "läuft",
  ready: "fertig",
  failed: "fehlgeschlagen",
};

export const EXPORT_STATUS: Record<string, string> = {
  ready: "freigegeben",
  fetched: "vom DMS abgerufen",
  acknowledged: "im DMS gespeichert",
  expired: "abgelaufen",
};

export const ROLE_LABEL: Record<string, string> = {
  handling_lawyer: "Sachbearbeitende Anwältin/Anwalt",
  assistant: "Assistenz",
};

export const BUNDESLAENDER: [string, string][] = [
  ["BW", "Baden-Württemberg"],
  ["BY", "Bayern"],
  ["BE", "Berlin"],
  ["BB", "Brandenburg"],
  ["HB", "Bremen"],
  ["HH", "Hamburg"],
  ["HE", "Hessen"],
  ["MV", "Mecklenburg-Vorpommern"],
  ["NI", "Niedersachsen"],
  ["NW", "Nordrhein-Westfalen"],
  ["RP", "Rheinland-Pfalz"],
  ["SL", "Saarland"],
  ["SN", "Sachsen"],
  ["ST", "Sachsen-Anhalt"],
  ["SH", "Schleswig-Holstein"],
  ["TH", "Thüringen"],
];

export const AUDIT_ACTION: Record<string, string> = {
  "case.created": "Akte angelegt",
  "case.closed": "Akte geschlossen",
  "case.reopened": "Akte wieder geöffnet",
  "case.purged": "Akte gelöscht (Aufbewahrung)",
  "case.bundesland_set": "Bundesland gesetzt",
  "participant.added": "Beteiligte/Kennung erfasst",
  "assignment.added": "Assistenz zugewiesen",
  "invitation.created": "Link erstellt",
  "invitation.revoked": "Link widerrufen",
  "report.requested": "Analyse gestartet",
  "report.viewed_real": "Bericht mit Klarnamen angesehen",
  "report.downloaded": "Bericht heruntergeladen",
  "facts.viewed_real": "Sachverhalt mit Klarnamen angesehen",
  "messages.viewed_real": "Gespräch mit Klarnamen angesehen",
  "documents.viewed_real": "Unterlagen mit Klarnamen angesehen",
  "document.original_downloaded": "Original geöffnet",
  "export.released": "Export freigegeben",
  "export.downloaded": "Export heruntergeladen",
  "export.fetched": "Export vom DMS abgerufen",
  "export.acknowledged": "Export im DMS bestätigt",
  "alert.acknowledged": "Hinweis bestätigt",
  "audit.verified": "Prüfkette verifiziert",
  "owner.bind": "Akte an Anwältin/Anwalt gebunden (Vault)",
  reveal: "Klarnamen aufgedeckt (Vault)",
  reveal_contact: "Kontakt für Code-Versand gelesen (Vault)",
  open_original: "Originalschlüssel geöffnet (Vault)",
  open_export: "Exportschlüssel geöffnet (Vault)",
  read_draft: "Entwurf gelesen (Vault)",
  shred_case: "Schlüssel vernichtet (Vault)",
};

export function dateTime(iso: string | null | undefined): string {
  if (!iso) return "–";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return "–";
  return d.toLocaleString("de-DE", { dateStyle: "medium", timeStyle: "short", timeZone: "Europe/Berlin" });
}

export function date(iso: string | null | undefined): string {
  if (!iso) return "–";
  const d = new Date(iso.length === 10 ? `${iso}T12:00:00Z` : iso);
  if (Number.isNaN(d.getTime())) return "–";
  return d.toLocaleDateString("de-DE", { dateStyle: "medium", timeZone: "Europe/Berlin" });
}

export function label(map: Record<string, string>, key: string | null | undefined): string {
  if (!key) return "–";
  return map[key] ?? key;
}

/** Maps API error details to German messages. */
export function errorText(detail: string): string {
  const known: Record<string, string> = {
    signed_out: "Bitte erneut anmelden.",
    http_403: "Keine Berechtigung.",
    http_404: "Nicht gefunden oder keine Berechtigung.",
    report_not_ready: "Der Bericht ist noch nicht fertig.",
    analysis_not_configured: "Die Analyse ist nicht eingerichtet.",
    not_closed: "Die Akte ist nicht geschlossen.",
    invalid_recipient_or_destination: "Empfänger oder Ziel ist keine erfasste Kennung.",
    vault_unavailable: "Der Vault ist nicht erreichbar.",
  };
  return known[detail] ?? "Es ist ein Fehler aufgetreten.";
}
