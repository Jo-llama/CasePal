import type { NextConfig } from "next";

const apiUrl = process.env.CASEPAL_API_URL ?? "http://localhost:8000";
const dev = process.env.NODE_ENV !== "production";

// Staff panel (ADR-0007): separate app and hostname, Entra ID only. Strict headers; a nonce-based
// script CSP replaces 'unsafe-inline' with the deployment hardening in M9.
const csp = [
  "default-src 'self'",
  `script-src 'self' 'unsafe-inline'${dev ? " 'unsafe-eval'" : ""}`,
  "style-src 'self' 'unsafe-inline'",
  "img-src 'self' data: blob:",
  "frame-src 'self' blob:",
  // MSAL talks to Entra ID from the browser (authorize redirect, token endpoint).
  "connect-src 'self' https://login.microsoftonline.com",
  "frame-ancestors 'none'",
  "form-action 'self' https://login.microsoftonline.com",
  "base-uri 'none'",
  "object-src 'none'",
].join("; ");

const nextConfig: NextConfig = {
  poweredByHeader: false,
  output: "standalone",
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
          { key: "Content-Security-Policy", value: csp },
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
