import { describe, expect, it } from "vitest";

import { highlight, splitCited } from "./cite";

describe("citations in the report text", () => {
  it("splits the text at each cited passage and source label", () => {
    const text = "Nach § 4 S. 1 KSchG (vgl. [Q2]; BAG 6 AZR 459/18) gilt § 4 S. 1 KSchG.";
    expect(splitCited(text, ["§ 4 S. 1 KSchG", "BAG 6 AZR 459/18"])).toEqual([
      { text: "Nach " },
      { ref: "§ 4 S. 1 KSchG" },
      { text: " (vgl. " },
      { ref: "[Q2]" },
      { text: "; " },
      { ref: "BAG 6 AZR 459/18" },
      { text: ") gilt " },
      { ref: "§ 4 S. 1 KSchG" },
      { text: "." },
    ]);
  });

  it("prefers the longer passage and leaves plain text alone", () => {
    expect(splitCited("§ 1 Abs. 2 KSchG", ["§ 1", "§ 1 Abs. 2 KSchG"])).toEqual([{ ref: "§ 1 Abs. 2 KSchG" }]);
    expect(splitCited("kein Zitat", [])).toEqual([{ text: "kein Zitat" }]);
    expect(splitCited("a (b) c", ["(b)"])).toEqual([{ text: "a " }, { ref: "(b)" }, { text: " c" }]);
  });

  it("marks the quoted words in the source text", () => {
    expect(highlight("vor innerhalb von drei Wochen nach", "innerhalb von drei Wochen")).toEqual([
      "vor ",
      "innerhalb von drei Wochen",
      " nach",
    ]);
    expect(highlight("anderer Text", "fehlt")).toEqual(["anderer Text", "", ""]);
    expect(highlight("Text", null)).toEqual(["Text", "", ""]);
  });
});
