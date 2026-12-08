import type { NextConfig } from "next";

const apiUrl = process.env.CASEPAL_API_URL ?? "http://localhost:8000";

// Content-Security-Policy with a per-request nonce is set in src/proxy.ts (ADR-0023).
const nextConfig: NextConfig = {
  // No cacheComponents / partial prerendering: a prerendered shell could not carry the
  // per-request CSP nonce. Every page is rendered per request (ADR-0023).
  poweredByHeader: false,
  output: "standalone",
  experimental: {
    // The rewrite proxy drops a request after this long without bytes (default 30 s). The
    // answer stream is quiet while the assistant reads documents or the model is slow.
    proxyTimeout: 300_000,
  },
  async rewrites() {
    // Same-origin API: the session cookie never leaves this origin and needs no CORS.
    return [{ source: "/api/intake/:path*", destination: `${apiUrl}/intake/:path*` }];
  },
  async headers() {
    return [
      {
        source: "/:path*",
        headers: [
          // The link token lives in the URL fragment; never leak any URL to third parties.
          { key: "Referrer-Policy", value: "no-referrer" },
          { key: "X-Content-Type-Options", value: "nosniff" },
          { key: "X-Frame-Options", value: "DENY" },
          { key: "Permissions-Policy", value: "camera=(), microphone=(), geolocation=()" },
          { key: "Cache-Control", value: "no-store" },
          { key: "X-Robots-Tag", value: "noindex, nofollow" },
        ],
      },
    ];
  },
};

export default nextConfig;
