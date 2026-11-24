import { describe, expect, it } from "vitest";

import { errorMessage, t } from "../i18n";
import { isSixDigitCode, parseFragment } from "./token";

describe("parseFragment", () => {
  const token = "ETByi3NfzN8yTDGaEiEvKLjkyfz-gcvsPSdohrKowNM";

  it("accepts a base64url token of at least 256 bits", () => {
    expect(parseFragment(`#${token}`)).toBe(token);
    expect(parseFragment(token)).toBe(token);
  });

  it("rejects anything else", () => {
    expect(parseFragment("")).toBeNull();
    expect(parseFragment("#short")).toBeNull();
    expect(parseFragment(`#${token}<script>`)).toBeNull();
    expect(parseFragment(`#t=${token}`)).toBeNull();
  });
});

describe("codes and messages", () => {
  it("validates six-digit codes", () => {
    expect(isSixDigitCode("012345")).toBe(true);
    expect(isSixDigitCode("12345")).toBe(false);
    expect(isSixDigitCode("12345a")).toBe(false);
  });

  it("falls back to German and to a generic error", () => {
    expect(t("entry.request_code", "en")).toBe("Zugangscode anfordern");
    expect(errorMessage("link_invalid")).toContain("nicht (mehr) gültig");
    expect(errorMessage("something_else")).toBe(t("error.generic"));
  });
});
