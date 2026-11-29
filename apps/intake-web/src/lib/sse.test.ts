import { describe, expect, it } from "vitest";

import { SseParser } from "./sse";

describe("SseParser", () => {
  it("handles events split across chunks", () => {
    const p = new SseParser();
    expect(p.feed('data: {"type":"delta","text":"Hal')).toEqual([]);
    expect(p.feed('lo"}\n\ndata: {"type":"done","summary_ready":false}\n\n')).toEqual([
      { type: "delta", text: "Hallo" },
      { type: "done", summary_ready: false },
    ]);
  });

  it("ignores malformed lines", () => {
    expect(new SseParser().feed("data: {nope\n\n: comment\n\n")).toEqual([]);
  });
});
