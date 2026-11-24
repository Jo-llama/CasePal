/** The link token travels in the URL fragment (`/i#<token>`), which browsers never send to a
 * server. It is read once, kept in memory only, and removed from the address bar and history. */
const TOKEN = /^[A-Za-z0-9_-]{43,128}$/;

export function parseFragment(hash: string): string | null {
  const value = hash.startsWith("#") ? hash.slice(1) : hash;
  return TOKEN.test(value) ? value : null;
}

export function isSixDigitCode(value: string): boolean {
  return /^\d{6}$/.test(value);
}
