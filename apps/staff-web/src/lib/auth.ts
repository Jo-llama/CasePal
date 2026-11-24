/**
 * Staff sign-in (ADR-0022).
 *
 * entra: Microsoft Entra ID via MSAL (authorization code + PKCE). The access token for the CasePal
 *        API is kept by MSAL in sessionStorage (per tab, gone when the tab closes) and attached
 *        to each API call. MFA is enforced by Conditional Access.
 * dev:   local only — paste a dev token from `uv run python -m casepal_api.devtoken`.
 */

import type { PublicClientApplication } from "@azure/msal-browser";

export type AuthMode = "entra" | "dev";

export const AUTH_MODE: AuthMode = process.env.NEXT_PUBLIC_STAFF_AUTH === "entra" ? "entra" : "dev";
const CLIENT_ID = process.env.NEXT_PUBLIC_ENTRA_CLIENT_ID ?? "";
const TENANT_ID = process.env.NEXT_PUBLIC_ENTRA_TENANT_ID ?? "";
const API_SCOPE = process.env.NEXT_PUBLIC_ENTRA_API_SCOPE ?? ""; // e.g. api://casepal/casepal.access

const DEV_KEY = "casepal.dev-token";

let msal: Promise<PublicClientApplication> | null = null;

async function client(): Promise<PublicClientApplication> {
  if (!msal) {
    msal = (async () => {
      const { PublicClientApplication } = await import("@azure/msal-browser");
      const app = new PublicClientApplication({
        auth: {
          clientId: CLIENT_ID,
          authority: `https://login.microsoftonline.com/${TENANT_ID}`,
          redirectUri: `${window.location.origin}/login`,
        },
        cache: { cacheLocation: "sessionStorage" },
      });
      await app.initialize();
      const result = await app.handleRedirectPromise();
      if (result?.account) app.setActiveAccount(result.account);
      return app;
    })();
  }
  return msal;
}

/** Bearer for the API, or null when signed out. */
export async function getToken(): Promise<string | null> {
  if (AUTH_MODE === "dev") {
    const token = sessionStorage.getItem(DEV_KEY);
    return token && !isExpired(token) ? token : null;
  }
  const app = await client();
  const account = app.getActiveAccount() ?? app.getAllAccounts()[0];
  if (!account) return null;
  try {
    const result = await app.acquireTokenSilent({ account, scopes: [API_SCOPE] });
    return result.accessToken;
  } catch {
    return null;
  }
}

export async function signIn(devToken?: string): Promise<void> {
  if (AUTH_MODE === "dev") {
    if (!devToken || isExpired(devToken)) throw new Error("invalid_token");
    sessionStorage.setItem(DEV_KEY, devToken.trim());
    return;
  }
  const app = await client();
  await app.loginRedirect({ scopes: [API_SCOPE] });
}

/** Completes the Entra redirect on /login; true when an account is now active. */
export async function completeRedirect(): Promise<boolean> {
  if (AUTH_MODE === "dev") return (await getToken()) !== null;
  const app = await client();
  return (app.getActiveAccount() ?? app.getAllAccounts()[0]) != null;
}

export async function signOut(): Promise<void> {
  if (AUTH_MODE === "dev") {
    sessionStorage.removeItem(DEV_KEY);
    return;
  }
  const app = await client();
  await app.logoutRedirect({ postLogoutRedirectUri: `${window.location.origin}/login` });
}

/** Reads `exp` from a JWT without verifying it (the API verifies; this only avoids stale UI). */
export function isExpired(token: string, now: number = Date.now()): boolean {
  const payload = decodePayload(token);
  return typeof payload?.exp !== "number" || payload.exp * 1000 <= now;
}

export function decodePayload(token: string): { exp?: number; oid?: string; roles?: string[] } | null {
  const parts = token.split(".");
  if (parts.length !== 3) return null;
  try {
    const json = atob(parts[1].replace(/-/g, "+").replace(/_/g, "/"));
    return JSON.parse(json) as { exp?: number; oid?: string; roles?: string[] };
  } catch {
    return null;
  }
}
