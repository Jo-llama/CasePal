"use client";

import Link from "next/link";
import { useParams } from "next/navigation";
import { useState } from "react";

import { AuditTab } from "@/components/case/AuditTab";
import { DocumentsTab } from "@/components/case/DocumentsTab";
import { FactsTab } from "@/components/case/FactsTab";
import { OverviewTab } from "@/components/case/OverviewTab";
import { PeopleTab } from "@/components/case/PeopleTab";
import { ReportsTab } from "@/components/case/ReportsTab";
import type { CaseDetail } from "@/components/case/types";
import { useLoad } from "@/components/case/useLoad";
import { api } from "@/lib/api";
import { CASE_STATUS, label } from "@/lib/format";
import { useMe } from "@/lib/session";

const TABS = [
  ["overview", "Übersicht"],
  ["people", "Beteiligte & Links"],
  ["facts", "Sachverhalt"],
  ["documents", "Unterlagen"],
  ["reports", "Bericht & Export"],
  ["audit", "Protokoll"],
] as const;
type Tab = (typeof TABS)[number][0];

export default function CasePage() {
  const { id } = useParams<{ id: string }>();
  const { me } = useMe();
  const loaded = useLoad(async () => (me ? api<CaseDetail>(`/cases/${id}`) : null), `${id}|${me?.oid ?? ""}`);
  const detail = loaded.data;
  const error = loaded.error;
  const reload = loaded.reload;
  const [tab, setTab] = useState<Tab>("overview");

  if (error) return <p className="alert error">{error}</p>;
  if (!detail || !me) return <p className="note">Wird geladen …</p>;
  const lawyer = detail.my_role === "handling_lawyer" && me.roles.includes("HandlingLawyer");
  const visible = TABS.filter(([key]) => key !== "audit" || lawyer);

  return (
    <>
      <p className="note">
        <Link href="/cases">← Akten</Link>
      </p>
      <h1>
        Akte {detail.reference} <span className="badge">{label(CASE_STATUS, detail.status)}</span>
      </h1>
      {!lawyer && (
        <p className="note">
          Assistenzansicht: nur pseudonymisierte Daten. Klarnamen und Originale sieht nur die
          sachbearbeitende Anwältin bzw. der sachbearbeitende Anwalt.
        </p>
      )}
      <div className="tabs" role="tablist">
        {visible.map(([key, text]) => (
          <button
            key={key}
            type="button"
            role="tab"
            aria-selected={tab === key}
            className={tab === key ? "active" : ""}
            onClick={() => setTab(key)}
          >
            {text}
          </button>
        ))}
      </div>
      {tab === "overview" && <OverviewTab detail={detail} lawyer={lawyer} onChange={reload} />}
      {tab === "people" && <PeopleTab detail={detail} lawyer={lawyer} onChange={reload} />}
      {tab === "facts" && <FactsTab caseId={id} lawyer={lawyer} />}
      {tab === "documents" && <DocumentsTab caseId={id} lawyer={lawyer} />}
      {tab === "reports" && <ReportsTab caseId={id} lawyer={lawyer} />}
      {tab === "audit" && lawyer && <AuditTab caseId={id} />}
    </>
  );
}
