/** Where the earlier mails begin in a plain-text mail.
 *
 *  A reply carries the whole conversation under it. On a phone that is five
 *  screens nobody scrolls to read, and the one new sentence is on top of them, so
 *  the rest is folded away behind one line (2026-12-30). Nothing is ever cut:
 *  what cannot be told apart for certain stays where it is. */

const MARKERS = [
  /^-{2,}\s*(original message|ursprüngliche nachricht|oorspronklike boodskap)\s*-{2,}/i,
  /^on\s.{4,200}\swrote:\s*$/i,
  /^am\s.{4,200}\sschrieb\s?.{0,160}:\s*$/i,
];
const FROM = /^\*?(from|von|van):\*?\s/i;
const SENT = /^\*?(sent|date|gesendet|datum|gestuur):\*?\s/i;

/** A forward is the quote, whatever is written above it. */
export function isForward(subject: string | null | undefined): boolean {
  return /^\s*(fwd?|wg|tr|rv)\s*:/i.test(subject ?? "");
}

export function splitQuotedText(text: string): { own: string; quoted: string } {
  const lines = text.split(/\r?\n/);
  const at = lines.findIndex((line, i) => startsQuote(lines, line.trim(), i));
  if (at <= 0) return { own: text, quoted: "" };
  const own = lines.slice(0, at).join("\n").trimEnd();
  const rest = lines.slice(at);
  // Answers written between the quoted lines: folding would hide the answers.
  const after = rest.slice(1).findIndex((l) => l.startsWith(">"));
  if (after >= 0 && rest.slice(after + 1).some((l) => l.trim() !== "" && !l.startsWith(">"))) {
    return { own: text, quoted: "" };
  }
  return own.trim() ? { own, quoted: rest.join("\n") } : { own: text, quoted: "" };
}

function startsQuote(lines: string[], line: string, i: number): boolean {
  if (line.startsWith(">")) return true;
  // "On … wrote:" is longer than a line, so many clients wrap it.
  const wrapped = `${line} ${(lines[i + 1] ?? "").trim()}`;
  if (MARKERS.some((m) => m.test(line) || m.test(wrapped))) return true;
  return FROM.test(line) && lines.slice(i + 1, i + 5).some((l) => SENT.test(l.trim()));
}

/** Text with its links, for a mail that has no HTML of its own. */
export function textParts(text: string): { text: string; href?: string }[] {
  const parts: { text: string; href?: string }[] = [];
  let from = 0;
  for (const m of text.matchAll(/https?:\/\/[^\s<>"']+|[\w.+-]+@[\w-]+(?:\.[\w-]+)+/g)) {
    // A full stop or a bracket after an address belongs to the sentence.
    const hit = m[0].replace(/[).,;:!?\]]+$/, "");
    if (m.index > from) parts.push({ text: text.slice(from, m.index) });
    parts.push({ text: hit, href: hit.startsWith("http") ? hit : `mailto:${hit}` });
    from = m.index + hit.length;
  }
  if (from < text.length) parts.push({ text: text.slice(from) });
  return parts;
}
