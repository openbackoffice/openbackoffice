/** Give a long unbroken token somewhere to break.
 *
 *  A mail body carries URLs, tracking ids and drawn rules ("════…") that hold no
 *  space. In a table layout one such token sets the width of its cell, the cell
 *  sets the width of the whole mail, and every centred block then sits in the
 *  middle of THAT width. Measured on the mail that started MOB-MAIL
 *  (2026-12-29): one 80-character rule made a 420px Booking.com mail 979px
 *  wide, its text began to the right of a 390px screen, and the mail looked
 *  empty.
 *
 *  Only tokens are cut, never words: `overflow-wrap: anywhere` on the whole
 *  body would also let the browser squeeze a narrow column down to one letter
 *  per line, because it counts every letter as a possible break. */

/** Longer than any ordinary word in the languages this inbox sees. */
const LONG_TOKEN = 26;
/** Distance between two permitted breaks inside such a token. */
const CHUNK = 10;

/** The pieces of `text` between which a break is allowed. One piece means the
 *  text needs no help. Joined together they are the input, unchanged. */
export function breakableChunks(text: string): string[] {
  if (!new RegExp(`\\S{${LONG_TOKEN},}`).test(text)) return [text];
  const out: string[] = [];
  let open = "";
  for (const part of text.split(/(\s+)/)) {
    if (part.length < LONG_TOKEN || /^\s/.test(part)) {
      open += part;
      continue;
    }
    // By code point, so an emoji is never cut in half.
    const points = Array.from(part);
    for (let i = 0; i < points.length; i += CHUNK) {
      open += points.slice(i, i + CHUNK).join("");
      out.push(open);
      open = "";
    }
  }
  if (open) out.push(open);
  return out;
}
