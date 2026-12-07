/** Same-origin calls to the intake API (proxied by next.config rewrites). */

import { type IntakeEvent, SseParser } from "./sse";

export class ApiError extends Error {
  constructor(
    public readonly status: number,
    public readonly detail: string,
  ) {
    super(detail);
  }
}

// Custom header: forces a CORS preflight, so other sites cannot post with our cookie.
const HEADERS = { "Content-Type": "application/json", "X-CasePal-Intake": "1" };

async function errorFrom(response: Response): Promise<ApiError> {
  let detail = "error";
  try {
    const data = (await response.json()) as { detail?: unknown };
    if (typeof data.detail === "string") detail = data.detail;
  } catch {
    // keep the generic detail
  }
  return new ApiError(response.status, detail);
}

export async function intakeApi<T>(
  path: string,
  init: { method?: string; body?: unknown } = {},
): Promise<T> {
  const response = await fetch(`/api/intake${path}`, {
    method: init.method ?? "GET",
    credentials: "same-origin",
    cache: "no-store",
    headers: HEADERS,
    body: init.body === undefined ? undefined : JSON.stringify(init.body),
  });
  if (!response.ok) throw await errorFrom(response);
  return (await response.json()) as T;
}

export const MAX_UPLOAD_BYTES = 20 * 1024 * 1024;

export async function uploadDocument<T>(file: File, checklistKey: string | null): Promise<T> {
  const form = new FormData();
  // Never send the file name: it may carry a name ("Kuendigung_Mustermann.pdf"). The server
  // reads the type from the content, and the document is named by what it contains.
  form.append("file", file, "upload");
  if (checklistKey) form.append("checklist_key", checklistKey);
  const response = await fetch("/api/intake/documents", {
    method: "POST",
    credentials: "same-origin",
    cache: "no-store",
    headers: { "X-CasePal-Intake": "1" }, // the browser sets the multipart Content-Type
    body: form,
  });
  if (!response.ok) throw await errorFrom(response);
  return (await response.json()) as T;
}

/** POST a chat message and receive the agent's answer as a stream of events. */
export async function streamIntake(
  path: string,
  body: unknown,
  onEvent: (event: IntakeEvent) => void,
): Promise<void> {
  const response = await fetch(`/api/intake${path}`, {
    method: "POST",
    credentials: "same-origin",
    cache: "no-store",
    headers: HEADERS,
    body: JSON.stringify(body),
  });
  if (!response.ok || !response.body) throw await errorFrom(response);
  const reader = response.body.getReader();
  const decoder = new TextDecoder();
  const parser = new SseParser();
  for (;;) {
    const { value, done } = await reader.read();
    if (done) break;
    for (const event of parser.feed(decoder.decode(value, { stream: true }))) onEvent(event);
  }
}
