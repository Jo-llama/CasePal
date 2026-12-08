/** Finding citations in report text, so each can open its source where it is cited. */

export type Piece = { text: string } | { ref: string };

const SOURCE_LABEL = /\[Q\d+\]/.source;

function escape(s: string): string {
  return s.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
}

/** Split ``text`` at every occurrence of a cited passage or a source label like [Q2]. */
export function splitCited(text: string, passages: string[]): Piece[] {
  const alternatives = [...new Set(passages.filter((p) => p.trim()))]
    .sort((a, b) => b.length - a.length)
    .map(escape);
  alternatives.push(SOURCE_LABEL);
  const pattern = new RegExp(alternatives.join("|"), "g");
  const out: Piece[] = [];
  let last = 0;
  for (const m of text.matchAll(pattern)) {
    const at = m.index ?? 0;
    if (at > last) out.push({ text: text.slice(last, at) });
    out.push({ ref: m[0] });
    last = at + m[0].length;
  }
  if (last < text.length || out.length === 0) out.push({ text: text.slice(last) });
  return out;
}

/** Split a source text around the quoted words: [before, quote, after]. */
export function highlight(excerpt: string, quote: string | null): [string, string, string] {
  if (!quote) return [excerpt, "", ""];
  const at = excerpt.toLocaleLowerCase("de").indexOf(quote.toLocaleLowerCase("de"));
  if (at < 0) return [excerpt, "", ""];
  return [excerpt.slice(0, at), excerpt.slice(at, at + quote.length), excerpt.slice(at + quote.length)];
}
