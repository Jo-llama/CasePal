/**
 * Content Security Policy with a per-request nonce (ADR-0023). Scripts run only with the nonce
 * ('strict-dynamic' lets Next.js load its chunks); no 'unsafe-inline' for scripts in production.
 */

export type CspOptions = { dev: boolean; connect?: string[]; formAction?: string[] };

export function buildCsp(nonce: string, { dev, connect = [], formAction = [] }: CspOptions): string {
  const directives: [string, string[]][] = [
    ["default-src", ["'self'"]],
    ["script-src", ["'self'", `'nonce-${nonce}'`, "'strict-dynamic'", ...(dev ? ["'unsafe-eval'"] : [])]],
    ["style-src", ["'self'", dev ? "'unsafe-inline'" : `'nonce-${nonce}'`]],
    ["img-src", ["'self'", "data:", "blob:"]],
    ["font-src", ["'self'"]],
    ["connect-src", ["'self'", ...connect]],
    ["frame-src", ["'self'", "blob:"]],
    ["frame-ancestors", ["'none'"]],
    ["form-action", ["'self'", ...formAction]],
    ["base-uri", ["'none'"]],
    ["object-src", ["'none'"]],
  ];
  const policy = directives.map(([name, values]) => `${name} ${values.join(" ")}`).join("; ");
  return dev ? policy : `${policy}; upgrade-insecure-requests`;
}

export function newNonce(): string {
  const bytes = new Uint8Array(16);
  crypto.getRandomValues(bytes);
  return btoa(String.fromCharCode(...bytes));
}
