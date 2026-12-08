import type { NextConfig } from "next";

const apiUrl = process.env.CASEPAL_API_URL ?? "http://localhost:8000";

// Staff panel (ADR-0007): separate app and hostname, Entra ID only. Strict headers; a nonce-based

// Content-Security-Policy with a per-request nonce is set in src/proxy.ts (ADR-0023).
const nextConfig: NextConfig = {
  poweredByHeader: false,
  output: "standalone",
  experimental: {
    // The rewrite proxy drops a request after this long without bytes (default 30 s); some
    // staff calls wait on the model or on a reveal.
    proxyTimeout: 300_000,
  },
  async rewrites() {
    // Same origin: the bearer token is attached by the page, never stored in a cookie.
    return [
      { source: "/api/staff/:path*", destination: `${apiUrl}/staff/:path*` },
      { source: "/api/admin/:path*", destination: `${apiUrl}/admin/:path*` },
    ];
  },
  async headers() {
    return [
      {
        source: "/:path*",
        headers: [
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
