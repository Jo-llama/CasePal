import { describe, expect, it } from "vitest";

import { apiPath } from "./api";
import { decodePayload, isExpired } from "./auth";
import { AUDIT_ACTION, date, errorText, label } from "./format";

function jwt(payload: object): string {
  const b64 = (o: object) => btoa(JSON.stringify(o)).replace(/=+$/, "").replace(/\+/g, "-").replace(/\//g, "_");
  return `${b64({ alg: "HS256" })}.${b64(payload)}.signature`;
}

describe("auth helpers", () => {
  it("reads exp without trusting the token", () => {
    const now = Date.UTC(2026, 10, 24);
    expect(isExpired(jwt({ exp: now / 1000 + 60 }), now)).toBe(false);
    expect(isExpired(jwt({ exp: now / 1000 - 1 }), now)).toBe(true);
    expect(isExpired(jwt({}), now)).toBe(true);
    expect(isExpired("not-a-jwt", now)).toBe(true);
    expect(decodePayload(jwt({ oid: "lawyer-1", roles: ["HandlingLawyer"] }))?.roles).toEqual(["HandlingLawyer"]);
  });
});

describe("api paths", () => {
  it("routes staff and admin calls through the same-origin rewrites", () => {
    expect(apiPath("/cases")).toBe("/api/staff/cases");
    expect(apiPath("/cases/c1/facts", { view: "real" })).toBe("/api/staff/cases/c1/facts?view=real");
    expect(apiPath("/admin/audit", { limit: "10", case_id: undefined })).toBe("/api/admin/audit?limit=10");
  });
});

describe("format", () => {
  it("labels and dates in German", () => {
    expect(label(AUDIT_ACTION, "report.viewed_real")).toBe("Bericht mit Klarnamen angesehen");
    expect(label(AUDIT_ACTION, "unknown.action")).toBe("unknown.action");
    expect(date("2026-12-01")).toBe("01.12.2026");
    expect(errorText("report_not_ready")).toContain("nicht fertig");
    expect(errorText("anything")).toBe("Es ist ein Fehler aufgetreten.");
  });
});
