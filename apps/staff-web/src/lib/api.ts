/** Calls to the CasePal staff/admin API (same-origin rewrites), with the user's bearer. */

import { getToken } from "./auth";

export class ApiError extends Error {
  constructor(
    public readonly status: number,
    public readonly detail: string,
  ) {
    super(detail);
  }
}

export type View = "pseudonymised" | "real";

async function headers(json: boolean): Promise<Record<string, string>> {
  const token = await getToken();
  if (!token) throw new ApiError(401, "signed_out");
  return { Authorization: `Bearer ${token}`, ...(json ? { "Content-Type": "application/json" } : {}) };
}

export async function errorFrom(response: Response): Promise<ApiError> {
  let detail = `http_${response.status}`;
  try {
    const data = (await response.json()) as { detail?: unknown };
    if (typeof data.detail === "string") detail = data.detail;
  } catch {
    // keep the generic detail
  }
  return new ApiError(response.status, detail);
}

export function apiPath(path: string, params?: Record<string, string | undefined>): string {
  const query = new URLSearchParams();
  for (const [key, value] of Object.entries(params ?? {})) if (value !== undefined) query.set(key, value);
  const qs = query.toString();
  const base = path.startsWith("/admin") ? `/api${path}` : `/api/staff${path}`;
  return qs ? `${base}?${qs}` : base;
}

export async function api<T>(
  path: string,
  init: { method?: string; body?: unknown; params?: Record<string, string | undefined> } = {},
): Promise<T> {
  const response = await fetch(apiPath(path, init.params), {
    method: init.method ?? "GET",
    cache: "no-store",
    headers: await headers(init.body !== undefined),
    body: init.body === undefined ? undefined : JSON.stringify(init.body),
  });
  if (!response.ok) throw await errorFrom(response);
  return (await response.json()) as T;
}

/** Fetch with the bearer into an object URL for viewing in the page; the caller revokes it. */
export async function objectUrl(path: string): Promise<string> {
  const response = await fetch(apiPath(path), { cache: "no-store", headers: await headers(false) });
  if (!response.ok) throw await errorFrom(response);
  return URL.createObjectURL(await response.blob());
}

/** Download with the bearer: fetch → blob → temporary object URL (revoked right away). */
export async function download(
  path: string,
  filename: string,
  params?: Record<string, string | undefined>,
): Promise<void> {
  const response = await fetch(apiPath(path, params), { cache: "no-store", headers: await headers(false) });
  if (!response.ok) throw await errorFrom(response);
  const url = URL.createObjectURL(await response.blob());
  const link = document.createElement("a");
  link.href = url;
  link.download = filename;
  link.click();
  setTimeout(() => URL.revokeObjectURL(url), 0);
}
