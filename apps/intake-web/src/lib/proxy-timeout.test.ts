import { describe, expect, it } from "vitest";

import nextConfig from "../../next.config";

describe("API proxy", () => {
  // Rehearsal: the rewrite proxy cut the answer stream after 30 s without bytes (Next.js
  // default) while the assistant read documents silently or the model was slow.
  it("keeps a quiet answer stream open for minutes", () => {
    expect(nextConfig.experimental?.proxyTimeout).toBeGreaterThanOrEqual(120_000);
  });
});
