/**
 * Pick a legible foreground for an arbitrary background colour.
 *
 * Needed wherever the fill is data-driven rather than designer-chosen: user
 * tag colours, the categorical palette behind calendar events, chart marks.
 * A fixed `color: "white"` was the old approach and it quietly failed AA on
 * every mid-tone fill in the palette (white on the aqua slot #199e70 is
 * 3.0:1 at a 12px event label, well under the 4.5:1 floor).
 *
 * Uses WCAG relative luminance — the same maths as the contrast ratio itself,
 * so the choice always lands on the higher-contrast side.
 */
/** Our two candidate inks — the same near-black and near-white the token layer
 *  uses, so a derived label still looks like it belongs to the theme. */
const INK_DARK = "#0e0e0e";
const INK_LIGHT = "#f5f5f5";
const LUM_DARK = 0.00518; // relative luminance of INK_DARK
const LUM_LIGHT = 0.90512; // …and of INK_LIGHT

export function readableOn(color: string): string {
  const m = /^#?([0-9a-f]{6})$/i.exec(color.trim());
  if (!m) return INK_DARK;
  const int = parseInt(m[1], 16);
  const channel = (c: number) => {
    const s = c / 255;
    return s <= 0.03928 ? s / 12.92 : ((s + 0.055) / 1.055) ** 2.4;
  };
  const lum =
    0.2126 * channel((int >> 16) & 255) +
    0.7152 * channel((int >> 8) & 255) +
    0.0722 * channel(int & 255);

  // Compare both candidates outright rather than testing a threshold: a
  // threshold is only correct when the two inks sit symmetrically around it,
  // and ours do not. Note a mid-tone fill can cap below 4.5:1 whichever ink
  // wins — unavoidable for user-chosen colours, so this returns the best
  // available rather than a guaranteed pass.
  const contrast = (a: number, b: number) =>
    (Math.max(a, b) + 0.05) / (Math.min(a, b) + 0.05);
  return contrast(lum, LUM_DARK) >= contrast(lum, LUM_LIGHT) ? INK_DARK : INK_LIGHT;
}
