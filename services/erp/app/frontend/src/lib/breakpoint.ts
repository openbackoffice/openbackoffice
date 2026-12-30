/* What counts as a phone. ONE answer for the Tailwind config, for
 * `useIsMobile` and for the hand-written CSS: if they disagree, the phone layout
 * starts on one side of the line and its behaviour on the other.
 * `breakpoint.test.ts` holds them together.
 *
 * A phone on its side is still a phone (MOB-MAIL, 2026-12-29). It is 844 to
 * 956px wide, so by width alone it was a desktop: sidebar, page header and
 * toolbars in 390px of height, and not one mail left in the mail list. The
 * height decides, together with the finger: a browser window that somebody has
 * made flat on a PC keeps the desktop layout, and so does a tablet.
 *
 * Plain strings and no imports, because the Tailwind config loads this file. */

/** Below `md`. The .98 leaves no gap for a fractional width between the two. */
export const PHONE_QUERY = "(max-width: 767.98px), (max-height: 479.98px) and (pointer: coarse)";

/** `md` and up: the exact opposite, spelled out because `not` inside a media
 *  query is too new for the browsers this has to run in. */
export const DESKTOP_QUERY = [
  "(min-width: 768px) and (min-height: 480px)",
  "(min-width: 768px) and (pointer: fine)",
  "(min-width: 768px) and (pointer: none)",
].join(", ");
