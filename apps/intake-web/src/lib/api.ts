/** Same-origin calls to the intake API (proxied by next.config rewrites). */

export class ApiError extends Error {
  constructor(
    public readonly status: number,
    public readonly detail: string,
  ) {
    super(detail);
  }
}

export async function intakeApi<T>(
  path: string,
  init: { method?: string; body?: unknown } = {},
): Promise<T> {
  const response = await fetch(`/api/intake${path}`, {
    method: init.method ?? "GET",
    credentials: "same-origin",
    cache: "no-store",
    headers: {
      "Content-Type": "application/json",
      // Custom header: forces a CORS preflight, so other sites cannot post with our cookie.
      "X-CasePal-Intake": "1",
    },
    body: init.body === undefined ? undefined : JSON.stringify(init.body),
  });
  if (!response.ok) {
    let detail = "error";
    try {
      const data = (await response.json()) as { detail?: unknown };
      if (typeof data.detail === "string") detail = data.detail;
    } catch {
      // keep the generic detail
    }
    throw new ApiError(response.status, detail);
  }
  return (await response.json()) as T;
}
